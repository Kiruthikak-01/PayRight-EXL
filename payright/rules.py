"""Rule store: keeps every quarter's PTP and MUE tables side by side.

A table is never edited after it is built. To change rules we build a NEW
snapshot and swap one reference, so a running check is never disturbed.
"""
import csv
import io
import re
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CODE = re.compile(r"^[0-9A-Z]{5}$")
NO_END = 99999999


def quarter_of(day: int) -> str:
    """20260215 -> '2026Q1'"""
    return f"{day // 10000}Q{(day // 100 % 100 - 1) // 3 + 1}"


def quarter_bounds(quarter: str):
    year, q = int(quarter[:4]), int(quarter[5])
    last = {1: 331, 2: 630, 3: 930, 4: 1231}[q]
    return year * 10000 + (q * 3 - 2) * 100 + 1, year * 10000 + last


@dataclass(frozen=True)
class Table:
    """One quarter's official rules."""
    quarter: str
    revision: int
    # (column1, column2) -> ((effective, deletion, modifier_indicator), ...)
    ptp: dict = field(repr=False)
    # code -> (max_units, adjudication_indicator)
    mue: dict = field(repr=False)
    # every code that appears as a column-2 code (lets the engine skip fast)
    col2: frozenset = field(repr=False)

    @property
    def version(self):
        return f"{self.quarter}-r{self.revision}"


def _text_files(path):
    """Yield text from a .txt/.csv file, or from each one inside a CMS .zip."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith((".txt", ".csv"))]
            if not names:
                raise ValueError(f"{path.name}: no .txt or .csv file inside")
            for n in names:
                with z.open(n) as f:
                    yield io.TextIOWrapper(f, encoding="latin-1", newline="")
    else:
        with open(path, encoding="latin-1", newline="") as f:
            yield f


def _rows(stream):
    lines = iter(stream)
    for line in lines:
        yield line.rstrip("\r\n").split("\t") if "\t" in line else next(csv.reader([line]), [])


def read_ptp(paths, quarter):
    """Read CMS PTP files. Keeps only pairs active at some point in the quarter.

    CMS columns: column1, column2, pre-1996 flag, effective, deletion, modifier.
    """
    start, end = quarter_bounds(quarter)
    pairs, shared, seen = {}, {}, 0
    for path in paths:
        for stream in _text_files(path):
            for row in _rows(stream):
                if len(row) < 6:
                    continue
                c1, c2 = row[0].strip().upper(), row[1].strip().upper()
                eff, ind = row[3].strip(), row[5].strip()
                if not (CODE.match(c1) and CODE.match(c2) and eff.isdigit() and ind in ("0", "1", "9")):
                    continue
                seen += 1
                dele = row[4].strip()
                eff, dele = int(eff), int(dele) if dele.isdigit() else NO_END
                # indicator 9 = deleted on its own start date, so never active
                if ind == "9" or dele <= eff or eff > end or dele < start:
                    continue
                window = (eff, dele, int(ind))
                window = shared.setdefault(window, window)
                old = pairs.get((c1, c2), ())
                if window not in old:
                    new = old + (window,)
                    pairs[(c1, c2)] = shared.setdefault(new, new)
    if not seen:
        raise ValueError("No PTP rows found. Is this a CMS PTP file?")
    return pairs


def read_mue(paths):
    """Read CMS MUE files: code, max units, adjudication indicator ('3 Date...')."""
    limits = {}
    for path in paths:
        for stream in _text_files(path):
            for row in _rows(stream):
                if len(row) < 3:
                    continue
                code, units, mai = row[0].strip().upper(), row[1].strip(), row[2].strip()[:1]
                if CODE.match(code) and units.isdigit() and mai in ("1", "2", "3"):
                    limits[code] = (int(units), int(mai))
    if not limits:
        raise ValueError("No MUE rows found. Is this a CMS MUE file?")
    return limits


@dataclass(frozen=True)
class Snapshot:
    """Everything the engine needs, frozen at one moment."""
    tables: dict
    custom: tuple = ()


class RuleStore:
    def __init__(self):
        self._snapshot = Snapshot({})
        self._lock = threading.Lock()   # only writers take this, never the engine

    @property
    def snapshot(self):
        return self._snapshot

    def publish(self, quarter, ptp, mue):
        """Add a quarter, or fully replace it with a corrected file."""
        col2 = frozenset(c2 for _, c2 in ptp)
        with self._lock:
            old = self._snapshot.tables.get(quarter)
            table = Table(quarter, old.revision + 1 if old else 0, ptp, mue, col2)
            tables = {**self._snapshot.tables, quarter: table}
            self._snapshot = Snapshot(tables, self._snapshot.custom)   # the swap
        return table

    def load_quarter(self, quarter, ptp_paths, mue_paths):
        # The slow reading happens first, before anything is swapped.
        return self.publish(quarter, read_ptp(ptp_paths, quarter), read_mue(mue_paths))

    def load_in_background(self, quarter, ptp_paths, mue_paths):
        t = threading.Thread(target=self.load_quarter, args=(quarter, ptp_paths, mue_paths), daemon=True)
        t.start()
        return t

    def set_custom(self, rules):
        with self._lock:
            self._snapshot = Snapshot(self._snapshot.tables, tuple(rules))

    def remove(self, quarters):
        with self._lock:
            tables = {q: t for q, t in self._snapshot.tables.items() if q not in quarters}
            self._snapshot = Snapshot(tables, self._snapshot.custom)
