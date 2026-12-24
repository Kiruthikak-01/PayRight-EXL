"""One command for everything.

  python run.py demo       live test: 1 million lines + new rules loaded mid-run
  python run.py accuracy   precision and recall on the hand-written test bills
  python run.py real       the same live test on real CMS files (see README)
"""
import argparse
import platform
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "tests"))

from payright.data import DEMO_QUARTERS, convert_synpuf, make_demo_bills, make_demo_rules
from payright.engine import check_stream
from payright.rules import RuleStore, quarter_of


def accuracy():
    from cases import CASES, lines_of, store
    tp = fp = fn = 0
    for case in CASES:
        got = {(f.claim_id, f.line_no, f.rule) for f in check_stream(lines_of(case), store()).findings}
        tp, fp, fn = tp + len(got & case[2]), fp + len(got - case[2]), fn + len(case[2] - got)
        print(("PASS  " if got == case[2] else "FAIL  ") + case[0])
    print(f"\n{len(CASES)} test bills, {tp + fn} expected flags")
    print(f"Precision {tp / (tp + fp or 1):.1%}   Recall {tp / (tp + fn or 1):.1%}")
    return tp, fp, fn


def live_test(bills, files):
    """Start with every quarter except the newest, then load it while running."""
    store, quarters = RuleStore(), list(files)
    for q in quarters[:-1]:
        t = time.perf_counter()
        table = store.load_quarter(q, *files[q])
        print(f"Loaded {table.version}: {len(table.ptp):,} pairs, {len(table.mue):,} limits "
              f"in {time.perf_counter() - t:.1f}s")
    new, log = quarters[-1], {}
    began = time.perf_counter()

    def on_batch(res):
        now = time.perf_counter() - began
        if "start" not in log and res.lines_in >= len(bills) * 0.1:
            log["start"] = now
            print(f"  {now:5.1f}s  {res.lines_in:>9,} lines read | loading {new} in the background")
            log["thread"] = store.load_in_background(new, *files[new])
        if "done" not in log and new in store.snapshot.tables:
            log["done"] = now
            print(f"  {now:5.1f}s  {res.lines_in:>9,} lines read | {new} is live, checking never stopped")

    print(f"\nChecking {len(bills):,} lines...")
    res = check_stream(bills, store, on_batch=on_batch)
    if "thread" in log and log["thread"].is_alive():
        print("  The new rules finished after the bills; re-checking waiting lines.")
        log["thread"].join()
    if res.waiting:
        extra = check_stream(res.waiting, store)
        res.seconds += extra.seconds
        res.lines_checked += extra.lines_checked
        res.findings += extra.findings
        res.waiting = extra.waiting
    billed_in = {b[0]: quarter_of(b[4]) for b in bills}
    wrong = sum(not f.table_version.startswith(billed_in[f.claim_id]) for f in res.findings)
    print(f"\nTime            {res.seconds:.1f} seconds (target: under 60 for 1 million)")
    print(f"Speed           {len(bills) / res.seconds:,.0f} lines per second")
    print(f"Lines in        {res.lines_in:,}")
    print(f"Lines checked   {res.lines_checked:,}")
    print(f"Lines waiting   {len(res.waiting):,}")
    print(f"Lines dropped   {res.dropped:,}")
    print(f"Wrong quarter   {wrong:,}")
    print(f"Flags raised    {len(res.findings):,}")
    print(f"Computer        {platform.processor() or platform.machine()}, Python {platform.python_version()}")
    return res


def demo_files():
    folder = ROOT / "data" / "demo"
    if not (folder / f"mue_{DEMO_QUARTERS[-1]}.csv").exists():
        print("Making demo rules (made-up codes)...")
        make_demo_rules(folder)
    return {q: ([folder / f"ptp_{q}.txt"], [folder / f"mue_{q}.csv"]) for q in DEMO_QUARTERS}


def real_files():
    """data/raw/2026Q4/ptp*  data/raw/2026Q4/mue*  data/raw/carrier*"""
    raw = ROOT / "data" / "raw"
    files = {}
    for d in sorted(p for p in raw.glob("20??Q?") if p.is_dir()):
        ptp = sorted(p for p in d.iterdir() if any(w in p.name.lower() for w in ("ptp", "cci")))
        mue = sorted(p for p in d.iterdir() if "mue" in p.name.lower())
        if not ptp or not mue:
            sys.exit(f"{d}: needs at least one file with 'ptp' and one with 'mue' in its name")
        files[d.name] = (ptp, mue)
    claims = sorted(p for p in raw.iterdir() if "carrier" in p.name.lower()) if raw.exists() else []
    if not files or not claims:
        sys.exit("Real files not found. See 'Use the real CMS data' in README.md")
    return files, claims[0]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["demo", "accuracy", "real"])
    ap.add_argument("--lines", type=int, default=1_000_000)
    args = ap.parse_args()
    if args.what == "accuracy":
        tp, fp, fn = accuracy()
        sys.exit(bool(fp or fn))
    if args.what == "demo":
        files = demo_files()
        print(f"Making {args.lines:,} demo bill lines...")
        live_test(make_demo_bills(args.lines), files)
    else:
        files, claims = real_files()
        print(f"Reading {claims.name}...")
        bills, notes = convert_synpuf(claims, list(files), args.lines)
        print("Changes made to the claims:", notes)
        live_test(bills, files)
