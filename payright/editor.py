"""Smart rule editor: plain English -> rule -> clash check -> preview -> publish.

The sentence reader is a small set of patterns, not an AI model, so it either
understands a sentence or says it doesn't. A person approves every rule.
"""
import json
import re
from datetime import datetime
from pathlib import Path

from .engine import check_visit, visit_key
from .rules import NO_END, Snapshot, quarter_of
from itertools import groupby

WORDS = dict(zip("zero one two three four five six seven eight nine ten".split(), range(11)))
_CODE = r"\b(?=[0-9A-Z]*[0-9])[0-9A-Z]{5}\b"

EXAMPLES = [
    "Don't allow more than 1 unit of X1254 per day",
    "Limit X1002 to 3 per line from 2026-10-01",
    "Never pay X1003 with X1004",
    "X1005 cannot be billed with X1006 unless there is a modifier",
]


def parse(text):
    """Turn a sentence into a draft rule, or raise ValueError with a hint."""
    raw = text.strip()
    start, end = 0, NO_END
    for word, date in re.findall(r"\b(from|starting|until|till|to)\s+(\d{4}-\d{2}-\d{2})", raw, re.I):
        value = int(datetime.strptime(date, "%Y-%m-%d").strftime("%Y%m%d"))
        if word.lower() in ("from", "starting"):
            start = value
        else:
            end = value
    if start > end:
        raise ValueError("The end date is before the start date.")
    body = re.sub(r"\d{4}-\d{2}-\d{2}", " ", raw)
    codes = list(dict.fromkeys(re.findall(_CODE, body.upper())))
    low = body.lower()
    draft = {"text": raw, "start": start, "end": end}
    if len(codes) == 2:
        if not re.search(r"\b(with|together|alongside|and|when|included in|part of)\b", low):
            raise ValueError("I found two codes, but not how they relate. Try: 'Never pay A with B'.")
        c1, c2 = codes
        if re.search(r"included in|part of", low):
            c1, c2 = c2, c1                     # "B is included in A"
        elif re.search(r"\b(never|don't|do not|deny|reject|block|cannot|can't|not)\b", low):
            c1, c2 = c2, c1                     # the first code named is the one refused
        else:
            raise ValueError("Say what should not be paid. Try: 'Never pay A with B'.")
        ind = 1 if re.search(r"unless|except|modifier", low) else 0
        return {**draft, "kind": "pair", "code1": c1, "code2": c2, "indicator": ind}
    if len(codes) == 1:
        rest = low.replace(codes[0].lower(), " ")
        nums = [int(n) for n in re.findall(r"\b\d+\b", rest)]
        nums += [WORDS[w] for w in re.findall(r"[a-z]+", rest) if w in WORDS]
        if len(nums) != 1:
            raise ValueError("Give one maximum number. Try: 'No more than 2 units of X1001 per day'.")
        cap = nums[0]
        if re.search(r"\b(less|fewer) than\b", low):
            cap -= 1
        elif re.search(r"\b(at least|minimum)\b", low) or (
                "more than" in low and not re.search(
                    r"\b(no|not|never|don't|do not|deny|reject|block|flag|cannot|can't)\b", low)):
            raise ValueError("Only maximum limits are supported.")
        per = "line" if re.search(r"\bline\b", low) else "day"
        return {**draft, "kind": "limit", "code": codes[0], "max_units": cap, "per": per}
    raise ValueError("Name one code (for a limit) or two codes (for a pair). Codes have 5 characters.")


def describe(r):
    if r["kind"] == "limit":
        s = f"{r['code']}: at most {r['max_units']} unit{'' if r['max_units'] == 1 else 's'} per {r['per']}"
    else:
        s = f"{r['code2']} is not paid with {r['code1']}"
        s += " unless a valid modifier is given" if r["indicator"] else ", with no exceptions"
    if r["start"]:
        s += f", from {r['start']}"
    if r["end"] != NO_END:
        s += f", until {r['end']}"
    return s


def find_clashes(draft, snapshot):
    """Compare a draft with custom rules and every loaded official table."""
    out = []
    for r in snapshot.custom:
        if r["id"] == draft.get("id") or r["kind"] != draft["kind"]:
            continue
        if r["end"] < draft["start"] or draft["end"] < r["start"]:
            continue
        if draft["kind"] == "limit" and r["code"] == draft["code"] and r["per"] == draft["per"]:
            same = r["max_units"] == draft["max_units"]
            out.append(("Duplicate" if same else "Conflict", f"{r['id']}: {describe(r)}"))
        elif draft["kind"] == "pair":
            if (r["code1"], r["code2"]) == (draft["code1"], draft["code2"]):
                same = r["indicator"] == draft["indicator"]
                out.append(("Duplicate" if same else "Conflict", f"{r['id']}: {describe(r)}"))
            elif (r["code1"], r["code2"]) == (draft["code2"], draft["code1"]):
                out.append(("Conflict", f"{r['id']} refuses the other code, so neither would be paid"))
    for t in snapshot.tables.values():
        if draft["kind"] == "limit" and draft["code"] in t.mue:
            cap, mai = t.mue[draft["code"]]
            if (mai == 1) == (draft["per"] == "line"):
                if draft["max_units"] == cap:
                    out.append(("Duplicate", f"{t.version} already limits it to {cap}"))
                elif draft["max_units"] > cap:
                    out.append(("No effect", f"{t.version} is already stricter ({cap})"))
        elif draft["kind"] == "pair":
            for key, kind, note in (((draft["code1"], draft["code2"]), "Duplicate", "already has this pair"),
                                    ((draft["code2"], draft["code1"]), "Conflict", "has this pair the other way round")):
                for _, _, ind in t.ptp.get(key, ())[-1:]:
                    if kind == "Duplicate" and ind == 1 and draft["indicator"] == 0:
                        out.append(("Stricter", f"{t.version} allows exceptions, this rule doesn't"))
                    else:
                        out.append((kind, f"{t.version} {note}"))
    return out


def preview(draft, lines, snapshot):
    """What would change if this rule went live? Nothing is published here."""
    draft = {"id": "DRAFT", "version": 0, **draft}
    others = tuple(r for r in snapshot.custom if r["id"] != draft["id"])
    before, after = Snapshot(snapshot.tables, others), Snapshot(snapshot.tables, others + (draft,))
    wanted = {draft["code"]} if draft["kind"] == "limit" else {draft["code1"], draft["code2"]}
    new, checked = [], 0
    for _, group in groupby(sorted(lines, key=visit_key), key=visit_key):
        visit = list(group)
        checked += len(visit)
        if not wanted.issubset({ln[5] for ln in visit}):
            continue
        old = {(f.claim_id, f.line_no) for f in check_visit(visit, before) or []}
        hit = {}
        for f in check_visit(visit, after) or []:
            if (f.claim_id, f.line_no) not in old:
                hit[(f.claim_id, f.line_no)] = f
        new.extend(hit.values())
    return {"lines_checked": checked, "newly_flagged": len(new),
            "amount": sum(f.amount for f in new), "examples": new[:20]}


class RuleBook:
    """Custom rules with full history, so any change can be undone."""

    def __init__(self, store, path=None):
        self.store, self.path = store, Path(path) if path else None
        self.history = []
        if self.path and self.path.exists():
            self.history = json.loads(self.path.read_text(encoding="utf-8"))
        self._apply()

    def current(self):
        latest = {}
        for r in self.history:
            latest[r["id"]] = r
        return [r for r in latest.values() if r["active"]]

    def _apply(self):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.history, indent=2), encoding="utf-8")
        self.store.set_custom(self.current())

    def _add(self, rule, rule_id, action, active=True):
        version = 1 + sum(r["id"] == rule_id for r in self.history)
        new = {**rule, "id": rule_id, "version": version, "active": active, "action": action,
               "saved_at": datetime.now().isoformat(timespec="seconds")}
        self.history.append(new)
        self._apply()
        return new

    def publish(self, draft, rule_id=None):
        if rule_id is None:
            rule_id = f"C{1 + len({r['id'] for r in self.history}):03d}"
            return self._add(draft, rule_id, "created")
        return self._add(draft, rule_id, "edited")

    def _versions(self, rule_id):
        found = [r for r in self.history if r["id"] == rule_id]
        if not found:
            raise KeyError(rule_id)
        return found

    def switch_off(self, rule_id):
        return self._add(self._versions(rule_id)[-1], rule_id, "switched off", active=False)

    def roll_back(self, rule_id, version):
        old = self._versions(rule_id)[version - 1]
        return self._add(old, rule_id, f"rolled back to v{version}")
