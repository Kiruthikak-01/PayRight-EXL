"""The checker. Fixed rules only: the same bill always gets the same answer.

A bill line is a tuple:
(claim_id, line_no, patient_id, provider_id, service_date, code, units, modifiers, amount)
service_date is a number such as 20260215. modifiers is text such as "59" or "LT 59".
"""
import time
from collections import namedtuple
from itertools import groupby

from .rules import quarter_of

COLUMNS = ["claim_id", "line_no", "patient_id", "provider_id", "service_date",
           "code", "units", "modifier", "amount"]

ANATOMIC = frozenset(
    "E1 E2 E3 E4 FA F1 F2 F3 F4 F5 F6 F7 F8 F9 TA T1 T2 T3 T4 T5 T6 T7 T8 T9 "
    "LT RT LC LD RC LM RI".split())
BYPASS = ANATOMIC | frozenset("24 25 57 58 78 79 27 59 91 XE XS XP XU".split())

Finding = namedtuple("Finding", "claim_id line_no code rule rule_id table_version reason amount")


def clean_line(row):
    """Tidy one raw line so 'dr01' and 'DR01 ' count as the same doctor."""
    claim, no, patient, provider, day, code, units, mods, amount = row
    return (str(claim).strip(), int(no), str(patient).strip().upper(), str(provider).strip().upper(),
            int(str(day).replace("-", "")), str(code).strip().upper(), int(units),
            " ".join(str(mods or "").upper().replace(",", " ").split()), float(amount or 0))


def visit_key(line):
    """Same patient + same doctor + same day = checked together."""
    return line[2], line[3], line[4]


def exception_applies(mods1, mods2):
    """Does a modifier show that the two services were really separate?"""
    a, b = BYPASS.intersection(mods1.split()), BYPASS.intersection(mods2.split())
    if not a and not b:
        return False
    # The same body side on both lines proves nothing, so it does not count.
    same_place = a & b & ANATOMIC
    return bool((a | b) - same_place)


def _check_mue(lines, limits, version, out, prefix="MUE", rule="MUE"):
    totals = {}
    for ln in lines:
        lim = limits.get(ln[5])
        if lim is None:
            continue
        cap, mai = lim
        if mai == 1:
            if ln[6] > cap:
                out.append(Finding(ln[0], ln[1], ln[5], rule, f"{prefix}-{ln[5]}", version,
                                   f"{ln[6]} units billed on this line, limit is {cap}.", ln[8]))
        else:
            totals[ln[5]] = totals.get(ln[5], 0) + ln[6]
    for code, total in totals.items():
        cap = limits[code][0]
        if total > cap:
            for ln in lines:
                if ln[5] == code:
                    out.append(Finding(ln[0], ln[1], code, rule, f"{prefix}-{code}", version,
                                       f"{total} units billed in one day, limit is {cap} per day.", ln[8]))


def _check_pair(first, second, indicator, rule, rule_id, version, out):
    """Flag each column-2 line that is already included in a column-1 line."""
    c1 = first[0][5]
    for ln in second:
        if indicator == 1 and all(exception_applies(f[7], ln[7]) for f in first):
            continue
        why = ("no exception is allowed for this pair" if indicator == 0
               else "an exception is allowed, but no valid modifier separates them")
        out.append(Finding(ln[0], ln[1], ln[5], rule, rule_id, version,
                           f"{ln[5]} is already included in {c1}; {why}.", ln[8]))


def check_visit(lines, snapshot):
    """Check all lines of one visit. Returns None if that quarter isn't loaded yet."""
    day = lines[0][4]
    table = snapshot.tables.get(quarter_of(day))
    if table is None:
        return None
    out = []
    _check_mue(lines, table.mue, table.version, out)
    by_code = None
    if len(lines) > 1:
        by_code = {}
        for ln in lines:
            by_code.setdefault(ln[5], []).append(ln)
        if len(by_code) > 1:
            ptp = table.ptp
            for c2 in by_code:
                if c2 not in table.col2:
                    continue
                for c1 in by_code:
                    windows = ptp.get((c1, c2))
                    if windows is None:
                        continue
                    for eff, dele, ind in windows:
                        if eff <= day <= dele:
                            _check_pair(by_code[c1], by_code[c2], ind, "PTP",
                                        f"PTP-{c1}-{c2}", table.version, out)
                            break
    for r in snapshot.custom:
        if not (r["start"] <= day <= r["end"]):
            continue
        version = f"{r['id']}-v{r['version']}"
        if r["kind"] == "limit":
            _check_mue(lines, {r["code"]: (r["max_units"], 3 if r["per"] == "day" else 1)},
                       version, out, prefix=r["id"], rule="CUSTOM")
        elif by_code and r["code1"] in by_code and r["code2"] in by_code:
            _check_pair(by_code[r["code1"]], by_code[r["code2"]], r["indicator"], "CUSTOM",
                        r["id"], version, out)
    return out


class Result:
    def __init__(self):
        self.lines_in = self.lines_checked = 0
        self.findings, self.waiting, self.progress = [], [], []
        self.seconds = 0.0

    @property
    def dropped(self):
        """Every line must be checked or waiting. Anything else would be lost."""
        return self.lines_in - self.lines_checked - len(self.waiting)


def _run(lines, store, res, batch, on_batch):
    snap, since = store.snapshot, 0
    for _, group in groupby(lines, key=visit_key):
        visit = list(group)
        res.lines_in += len(visit)
        found = check_visit(visit, snap)
        if found is None:
            res.waiting.extend(visit)       # keep it, never drop it
        else:
            res.lines_checked += len(visit)
            res.findings.extend(found)
        since += len(visit)
        if since >= batch:                  # pick up new rules between batches
            since = 0
            if on_batch:
                on_batch(res)
            snap = store.snapshot


def check_stream(lines, store, batch=20_000, on_batch=None):
    """Check cleaned lines. New rules can be published while this is running.

    Lines whose quarter isn't loaded yet wait, and are re-checked at the end.
    """
    t0 = time.perf_counter()
    res = Result()
    lines = sorted(lines, key=visit_key)
    _run(lines, store, res, batch, on_batch)
    if res.waiting:
        retry, res.waiting = res.waiting, []
        res.lines_in -= len(retry)
        _run(retry, store, res, batch, None)
    res.seconds = time.perf_counter() - t0
    return res
