"""Load bills, convert the CMS fake claims, and make demo data."""
import csv
import io
import random
import zipfile
from pathlib import Path

from .engine import COLUMNS, clean_line
from .rules import quarter_bounds, quarter_of

DEMO_QUARTERS = ["2026Q3", "2026Q4", "2027Q1"]


def read_bills(source):
    """Read a CSV that has the standard column names."""
    f = open(source, encoding="utf-8-sig", newline="") if isinstance(source, (str, Path)) else source
    try:
        reader = csv.DictReader(f)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or []) and c != "amount"]
        if missing:
            raise ValueError("Missing columns: " + ", ".join(missing))
        return [clean_line([r.get(c, "") for c in COLUMNS]) for r in reader]
    finally:
        f.close()


def write_bills(lines, path):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(lines)


# ---------- CMS DE-SynPUF Carrier Claims ----------
def move_date(day, quarters):
    """Move a 2008-2010 date into a loaded quarter, keeping its place in the quarter."""
    old = quarter_of(day)
    new = quarters[(int(old[:4]) * 4 + int(old[5])) % len(quarters)]
    month_in_q = (day // 100 % 100 - 1) % 3
    start, _ = quarter_bounds(new)
    month = start // 100 % 100 + month_in_q
    last = 28 if month == 2 else 30 if month in (4, 6, 9, 11) else 31
    return start // 10000 * 10000 + month * 100 + min(day % 100, last)


def convert_synpuf(path, quarters, max_lines=1_000_000, seed=7):
    """Turn Carrier Claims into our columns. Returns (lines, notes for the README).

    The CMS file has no units or modifiers, so we ADD them (synthetic):
    units: 1 for 95% of lines, else 2-6. modifier: '59' on 3% of lines.
    """
    rng = random.Random(seed)
    lines, moved = [], 0
    path = Path(path)
    z = zipfile.ZipFile(path) if path.suffix.lower() == ".zip" else None
    raw = z.open(next(n for n in z.namelist() if n.lower().endswith(".csv"))) if z else open(path, "rb")
    with raw:
        for r in csv.DictReader(io.TextIOWrapper(raw, encoding="latin-1", newline="")):
            if not (r.get("CLM_FROM_DT") or "").isdigit():
                continue
            day = int(r["CLM_FROM_DT"])
            # Patients from different original quarters stay separate after the date
            # move, so two unrelated visits can never land on the same day.
            patient = f"{r['DESYNPUF_ID']}#{quarter_of(day)}"
            new_day = move_date(day, quarters)
            for i in range(1, 14):
                code = (r.get(f"HCPCS_CD_{i}") or "").strip().upper()
                if len(code) != 5:
                    continue
                units = 1 if rng.random() < 0.95 else rng.randint(2, 6)
                mod = "59" if rng.random() < 0.03 else ""
                lines.append((r["CLM_ID"], i, patient, r.get(f"PRF_PHYSN_NPI_{i}") or "UNKNOWN",
                              new_day, code, units, mod, float(r.get(f"LINE_NCH_PMT_AMT_{i}") or 0)))
                moved += 1
                if moved >= max_lines:
                    break
            if moved >= max_lines:
                break
    if z:
        z.close()
    if not lines:
        raise ValueError("No claim lines found. Is this a DE-SynPUF Carrier Claims file?")
    notes = {"lines": moved, "dates": f"2008-2010 moved to {', '.join(quarters)}",
             "units": "synthetic", "modifier": "synthetic"}
    return lines, notes


# ---------- Demo data (made-up codes, CMS file layout) ----------
def make_demo_rules(folder, codes=2000, pairs=100_000, seed=1):
    """Write made-up PTP and MUE files that use the same layout as CMS files."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    names = [f"X{1000 + i}" for i in range(codes)]
    base = {}
    while len(base) < pairs:
        a, b = rng.sample(names, 2)
        if (b, a) not in base:
            base[(a, b)] = ["20200101", "*", rng.choice("01")]
    limits = {c: [rng.choice([1, 1, 1, 2, 3, 4]), rng.choice("1233")] for c in names}
    keys = list(base)
    for n, q in enumerate(DEMO_QUARTERS):
        start, _ = quarter_bounds(q)
        if n:
            prev_end = quarter_bounds(DEMO_QUARTERS[n - 1])[1]
            for k in rng.sample(keys, pairs // 50):         # 2% of pairs end each quarter
                if base[k][1] == "*":
                    base[k][1] = str(prev_end)
            for c in rng.sample(names, codes // 20):        # 5% of limits change
                limits[c][0] = rng.choice([1, 2, 3, 4, 5])
        with open(folder / f"ptp_{q}.txt", "w", newline="") as f:
            f.write("DEMO FILE - MADE-UP CODES - NOT CMS DATA\n")
            f.write("Column 1\tColumn 2\t*=pre 1996\tEffective\tDeletion\tModifier\tRationale\n")
            for (a, b), (e, d, m) in base.items():
                f.write(f"{a}\t{b}\t\t{e}\t{d}\t{m}\tDemo\n")
        with open(folder / f"mue_{q}.csv", "w", newline="") as f:
            f.write("DEMO FILE - MADE-UP CODES - NOT CMS DATA\n")
            f.write("HCPCS/CPT Code,MUE Values,MUE Adjudication Indicator,MUE Rationale\n")
            for c, (u, m) in limits.items():
                f.write(f"{c},{u},{m} Demo,Demo\n")
    return folder


def make_demo_bills(n, quarters=DEMO_QUARTERS, codes=2000, seed=2):
    """Make n random bill lines: about 3 lines per visit, sometimes on two claims."""
    rng = random.Random(seed)
    spans = [quarter_bounds(q)[0] for q in quarters]
    lines, claim = [], 0
    while len(lines) < n:
        claim += 1
        start = rng.choice(spans)
        day = start + rng.randint(0, 2) * 100 + rng.randint(0, 27)
        who, doc = f"P{rng.randint(1, n)}", f"DR{rng.randint(1, 5000)}"
        for i in range(1, rng.randint(1, 5) + 1):
            units = 1 if rng.random() < 0.95 else rng.randint(2, 6)
            r = rng.random()
            mod = "" if r < 0.95 else rng.choice(["59", "LT", "RT", "25", "XS"])
            lines.append((f"CL{claim}", i, who, doc, day, f"X{1000 + rng.randrange(codes)}",
                          units, mod, float(rng.randint(20, 900))))
    return lines[:n]
