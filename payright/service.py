"""The working part of the website: stores bills, checks them as they arrive,
saves decisions, and keeps a log of who did what."""
import hashlib
import json
import re
import random
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from .data import make_demo_bills, make_demo_rules, DEMO_QUARTERS
from .editor import RuleBook
from .engine import check_stream, check_visit, clean_line, visit_key
from .rules import RuleStore, quarter_bounds, quarter_of

DECISIONS = {"pay": "Pay", "deny": "Don't pay", "ask": "Ask the doctor"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims(
  id TEXT PRIMARY KEY, received_at TEXT, source TEXT, ms REAL);
CREATE TABLE IF NOT EXISTS lines(
  id INTEGER PRIMARY KEY, claim_id TEXT, line_no INTEGER, patient TEXT, provider TEXT, day INTEGER,
  code TEXT, units INTEGER, mods TEXT, amount REAL, state TEXT DEFAULT 'ok',
  decision TEXT, note TEXT, decided_by TEXT, decided_at TEXT, UNIQUE(claim_id, line_no));
CREATE INDEX IF NOT EXISTS visit ON lines(patient, provider, day);
CREATE INDEX IF NOT EXISTS todo ON lines(state, decision);
CREATE TABLE IF NOT EXISTS flags(
  line_id INTEGER, rule TEXT, rule_id TEXT, version TEXT, reason TEXT);
CREATE INDEX IF NOT EXISTS flag_line ON flags(line_id);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, at TEXT, who TEXT, what TEXT);
CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, name TEXT, role TEXT, salt TEXT, hash TEXT);
"""
TUPLE = "claim_id, line_no, patient, provider, day, code, units, mods, amount"


class Duplicate(ValueError):
    pass


def now():
    return datetime.now().isoformat(timespec="seconds")


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


class Service:
    def __init__(self, folder, users_file, feed=None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.folder / "payright.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.version = 0                    # goes up on every change; browsers watch it
        self.sessions = {}
        self._pools = {}
        self.speed = {"running": False}
        self._add_users(users_file)
        self._load_rules()
        self.book = RuleBook(self.store, self.folder / "custom_rules.json")
        key = self.folder / "api_key.txt"
        if not key.exists():
            key.write_text(secrets.token_urlsafe(24))
        self.api_key = key.read_text().strip()
        self.feeding = self.demo if feed is None else feed
        threading.Thread(target=self._feed, daemon=True).start()

    def changed(self):
        self.version += 1

    def q(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def log(self, who, what):
        with self.lock, self.db:
            self.db.execute("INSERT INTO log(at, who, what) VALUES(?,?,?)", (now(), who, what))
        self.changed()

    # ---------- people ----------
    def _add_users(self, path):
        if self.q("SELECT 1 FROM users LIMIT 1"):
            return
        with self.lock, self.db:
            for u in json.loads(Path(path).read_text(encoding="utf-8")):
                salt = secrets.token_hex(16)
                self.db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                                (u["username"], u["name"], u["role"], salt, hash_password(u["password"], salt)))

    def register(self, name, username, password, role):
        """A new person makes their own account. The password is stored only as a salted hash."""
        name, username = " ".join(name.split()), username.strip().lower()
        if not 2 <= len(name) <= 40:
            raise ValueError("Enter your name (2 to 40 characters).")
        if role not in ("reviewer", "rules", "it"):
            raise ValueError("Choose your working role.")
        if not re.fullmatch(r"[a-z0-9._-]{3,30}", username):
            raise ValueError("Username: 3 to 30 letters or numbers, with no spaces.")
        if len(password) < 8:
            raise ValueError("Password: use at least 8 characters.")
        salt = secrets.token_hex(16)
        with self.lock, self.db:
            if self.q("SELECT 1 FROM users WHERE username=?", username):
                raise Duplicate("That username is already taken.")
            self.db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                            (username, name, role, salt, hash_password(password, salt)))
        self.log(name, "Created an account")
        return self.login(username, password)

    def login(self, username, password):
        found = self.q("SELECT * FROM users WHERE username=?", username.strip().lower())
        salt = found[0]["salt"] if found else "00" * 16
        good = hash_password(password, salt)
        if not found or not secrets.compare_digest(good, found[0]["hash"]):
            return None
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {k: found[0][k] for k in ("username", "name", "role")}
        self.log(found[0]["name"], "Signed in")
        return token

    # ---------- rules ----------
    def _load_rules(self):
        self.store = RuleStore()
        raw = self.folder / "raw"
        self.demo = True
        for d in sorted(raw.glob("20??Q?")) if raw.exists() else []:
            ptp = sorted(p for p in d.iterdir() if any(w in p.name.lower() for w in ("ptp", "cci")))
            mue = sorted(p for p in d.iterdir() if "mue" in p.name.lower())
            if ptp and mue:
                print(f"Loading {d.name}...")
                self.store.load_quarter(d.name, ptp, mue)
                self.demo = False
        if self.demo:
            demo = self.folder / "demo"
            if not (demo / f"mue_{DEMO_QUARTERS[-1]}.csv").exists():
                make_demo_rules(demo)
            for q in DEMO_QUARTERS:
                self.store.load_quarter(q, [demo / f"ptp_{q}.txt"], [demo / f"mue_{q}.csv"])

    def add_quarter(self, quarter, ptp, mue, who):
        """ptp and mue: lists of (file name, bytes). Files are kept, so they survive a restart."""
        quarter_bounds(quarter)
        raw = self.folder / "raw"
        raw.mkdir(exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=raw, prefix="new_"))
        try:
            paths = {"ptp": [], "mue": []}
            for kind, files in (("ptp", ptp), ("mue", mue)):
                for i, (name, content) in enumerate(files):
                    p = tmp / f"{kind}_{i}{Path(name).suffix.lower()}"
                    p.write_bytes(content)
                    paths[kind].append(p)
            table = self.store.load_quarter(quarter, paths["ptp"], paths["mue"])
            shutil.rmtree(raw / quarter, ignore_errors=True)
            shutil.move(str(tmp), str(raw / quarter))
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        if self.demo:
            self.store.remove([q for q in DEMO_QUARTERS if q != quarter])
            self.demo = False
        self._pools.clear()
        moved = self._recheck_waiting()
        self.log(who, f"Loaded {table.version}: {len(table.ptp):,} pairs, {len(table.mue):,} limits"
                 + (f". {moved} waiting lines checked" if moved else ""))
        return table

    # ---------- bills ----------
    def receive(self, raw_lines, source):
        """Check one or more bills the moment they arrive. Returns {claim id: summary}."""
        lines = [clean_line(r) for r in raw_lines]
        if not lines:
            raise ValueError("The bill has no lines.")
        for ln in lines:
            datetime.strptime(str(ln[4]), "%Y%m%d")
            if not ln[0] or ln[6] < 1 or ln[8] < 0:
                raise ValueError("Each line needs a claim ID, at least 1 unit and an amount of 0 or more.")
        ids = list(dict.fromkeys(ln[0] for ln in lines))
        if len({(ln[0], ln[1]) for ln in lines}) != len(lines):
            raise ValueError("Two lines have the same claim ID and line number.")
        with self.lock, self.db:
            t0 = time.perf_counter()
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                old = self.db.execute(f"SELECT id FROM claims WHERE id IN ({','.join('?' * len(part))})", part).fetchone()
                if old:
                    raise Duplicate(f"Claim {old[0]} was already received.")
            self.db.executemany(f"INSERT INTO lines({TUPLE}) VALUES(?,?,?,?,?,?,?,?,?)", lines)
            for key in dict.fromkeys(visit_key(ln) for ln in lines):
                self._check(key)
            ms = (time.perf_counter() - t0) * 1000 / len(ids)
            self.db.executemany("INSERT INTO claims VALUES(?,?,?,?)", [(c, now(), source, ms) for c in ids])
        self.changed()
        return {c: self.claim(c) for c in ids[:200]}

    def _check(self, key):
        """Re-check a whole visit, including lines that came earlier on other bills."""
        rows = self.db.execute(f"SELECT id, decision, {TUPLE} FROM lines WHERE patient=? AND provider=? AND day=?",
                               key).fetchall()
        found = check_visit([tuple(r)[2:] for r in rows], self.store.snapshot)
        by_line = {}
        for f in found or []:
            by_line.setdefault((f.claim_id, f.line_no), []).append(f)
        for r in rows:
            if r["decision"]:
                continue                        # a person has decided; leave it alone
            flags = by_line.get((r["claim_id"], r["line_no"]), [])
            state = "waiting" if found is None else "flagged" if flags else "ok"
            self.db.execute("UPDATE lines SET state=? WHERE id=?", (state, r["id"]))
            self.db.execute("DELETE FROM flags WHERE line_id=?", (r["id"],))
            self.db.executemany("INSERT INTO flags VALUES(?,?,?,?,?)",
                                [(r["id"], f.rule, f.rule_id, f.table_version, f.reason) for f in flags])

    def _recheck_waiting(self):
        with self.lock, self.db:
            rows = self.db.execute("SELECT patient, provider, day, COUNT(*) n FROM lines WHERE state='waiting' "
                                   "GROUP BY patient, provider, day").fetchall()
            done = 0
            for r in rows:
                if quarter_of(r["day"]) in self.store.snapshot.tables:
                    self._check((r["patient"], r["provider"], r["day"]))
                    done += r["n"]
        return done

    def claim(self, claim_id):
        head = self.q("SELECT * FROM claims WHERE id=?", claim_id)
        if not head:
            return None
        lines = self.q("SELECT * FROM lines WHERE claim_id=? ORDER BY line_no", claim_id)
        for ln in lines:
            ln["flags"] = self.q("SELECT rule, rule_id, version, reason FROM flags WHERE line_id=?", ln["id"])
        related = self.q("SELECT DISTINCT b.claim_id FROM lines a JOIN lines b ON a.patient=b.patient AND "
                         "a.provider=b.provider AND a.day=b.day WHERE a.claim_id=? AND b.claim_id<>?",
                         claim_id, claim_id)
        open_ = any(ln["state"] == "flagged" and not ln["decision"] for ln in lines)
        status = ("review" if open_ else "waiting" if any(ln["state"] == "waiting" for ln in lines)
                  else "decided" if any(ln["decision"] for ln in lines) else "clear")
        return {**head[0], "status": status, "lines": lines, "related": [r["claim_id"] for r in related]}

    def queue(self, view, limit=100):
        having = {"review": "open > 0", "decided": "open = 0 AND decided > 0",
                  "clear": "open = 0 AND decided = 0 AND waiting = 0", "waiting": "waiting > 0"}[view]
        order = "held DESC, c.received_at" if view == "review" else "c.received_at DESC"
        return self.q(f"""SELECT c.id, c.received_at, COUNT(*) n, SUM(l.amount) total,
            SUM(l.state='flagged' AND l.decision IS NULL) open, SUM(l.decision IS NOT NULL) decided,
            SUM(l.state='waiting') waiting, MIN(l.patient) patient, MIN(l.provider) provider,
            SUM(CASE WHEN l.state='flagged' THEN l.amount ELSE 0 END) held
            FROM claims c JOIN lines l ON l.claim_id=c.id GROUP BY c.id HAVING {having}
            ORDER BY {order} LIMIT ?""", limit)

    def numbers(self):
        r = self.q("""SELECT COUNT(DISTINCT claim_id) bills, COUNT(*) lines,
            COUNT(DISTINCT CASE WHEN state='flagged' AND decision IS NULL THEN claim_id END) to_review,
            COALESCE(SUM(CASE WHEN state='flagged' AND decision IS NULL THEN amount END),0) held,
            COALESCE(SUM(CASE WHEN decision='deny' THEN amount END),0) stopped,
            COALESCE(SUM(state='waiting'),0) waiting FROM lines""")[0]
        r["ms"] = self.q("SELECT COALESCE(AVG(ms),0) m FROM (SELECT ms FROM claims ORDER BY rowid DESC LIMIT 200)")[0]["m"]
        return r

    def decide(self, line_id, decision, note, who):
        if decision not in DECISIONS:
            raise ValueError("Choose pay, deny or ask.")
        with self.lock, self.db:
            ln = self.db.execute("SELECT * FROM lines WHERE id=?", (line_id,)).fetchone()
            if ln is None or ln["state"] != "flagged":
                raise ValueError("This line has no flag to decide on.")
            self.db.execute("UPDATE lines SET decision=?, note=?, decided_by=?, decided_at=? WHERE id=?",
                            (decision, note.strip()[:500], who, now(), line_id))
        self.log(who, f"{DECISIONS[decision]}: {ln['claim_id']} line {ln['line_no']} (${ln['amount']:,.0f})")
        return self.claim(ln["claim_id"])

    def undo(self, line_id, who):
        with self.lock, self.db:
            ln = self.db.execute("SELECT * FROM lines WHERE id=? AND decision IS NOT NULL", (line_id,)).fetchone()
            if ln is None:
                raise ValueError("There is no decision to undo.")
            self.db.execute("UPDATE lines SET decision=NULL, note=NULL, decided_by=NULL, decided_at=NULL WHERE id=?",
                            (line_id,))
            self._check((ln["patient"], ln["provider"], ln["day"]))
        self.log(who, f"Undid the decision on {ln['claim_id']} line {ln['line_no']}")
        return self.claim(ln["claim_id"])

    def sample(self):
        """Bills used to preview a rule: the ones we have, or demo bills while there are few."""
        rows = [tuple(r.values()) for r in self.q(f"SELECT {TUPLE} FROM lines ORDER BY id DESC LIMIT 50000")]
        if self.demo and len(rows) < 5000:
            if not hasattr(self, "_demo_bills"):
                self._demo_bills = make_demo_bills(50_000)
            return self._demo_bills, "sample lines"
        return rows, "received lines"

    # ---------- test feed ----------
    def test_bill(self, rng=random):
        """A made-up bill that uses codes from the loaded rules. About 1 in 3 has a mistake."""
        snap = self.store.snapshot
        quarter = max(snap.tables)
        table = snap.tables[quarter]
        if self._pools.get("v") != table.version:
            step = max(1, len(table.ptp) // 5000)
            pairs = [k for i, k in enumerate(table.ptp) if i % step == 0]
            self._pools = {"v": table.version, "codes": [c for c, (u, _) in table.mue.items() if u], "pairs": pairs}
        codes, pairs = self._pools["codes"], self._pools["pairs"]
        day = quarter_bounds(quarter)[0] + rng.randint(0, 2) * 100 + rng.randint(0, 27)
        who, doc = f"P{rng.randint(10000, 99999)}", f"DR{rng.randint(100, 999)}"
        picks = [(c, 1) for c in rng.sample(codes, min(len(codes), rng.randint(1, 4)))]
        kind = rng.random()
        if kind < 0.2 and pairs:
            picks += [(c, 1) for c in rng.choice(pairs)]
        elif kind < 0.33:
            c = rng.choice(codes)
            picks.append((c, table.mue[c][0] + rng.randint(1, 4)))
        picks = list(dict(picks).items())
        cid = f"B{int(time.time() * 1000) % 10**9:09d}"
        return [(cid, i, who, doc, day, c, u, "", rng.randint(4, 240) * 10) for i, (c, u) in enumerate(picks, 1)]

    def _feed(self):
        while True:
            time.sleep(random.uniform(1.2, 2.8))
            if self.feeding and self.store.snapshot.tables:
                try:
                    if self.numbers()["to_review"] < 80:
                        self.receive(self.test_bill(), "test feed")
                except (Duplicate, sqlite3.Error):
                    pass

    # ---------- speed test ----------
    def start_speed_test(self, n, who):
        with self.lock:
            if self.speed["running"]:
                raise ValueError("A speed test is already running.")
            self.speed = {"running": True, "stage": "Preparing bills", "n": n, "done": 0, "switch": None}
        threading.Thread(target=self._speed_test, args=(n, who), daemon=True).start()

    def _speed_test(self, n, who):
        """Demo rules and bills in a separate store, so live bills are never touched."""
        try:
            demo = self.folder / "demo"
            if not (demo / f"mue_{DEMO_QUARTERS[-1]}.csv").exists():
                make_demo_rules(demo)
            files = {q: ([demo / f"ptp_{q}.txt"], [demo / f"mue_{q}.csv"]) for q in DEMO_QUARTERS}
            store, new = RuleStore(), DEMO_QUARTERS[-1]
            for q in DEMO_QUARTERS[:-1]:
                store.load_quarter(q, *files[q])
            bills, box = make_demo_bills(n), {}
            self.speed["stage"] = "Checking"

            def step(res):
                done = res.lines_in / n
                if "t" not in box and done >= 0.1:
                    box["t"] = store.load_in_background(new, *files[new])
                if self.speed["switch"] is None and new in store.snapshot.tables:
                    self.speed["switch"] = done
                self.speed["done"] = done

            res = check_stream(bills, store, on_batch=step)
            box["t"].join()
            if res.waiting:
                more = check_stream(res.waiting, store)
                res.seconds += more.seconds
                res.lines_checked += more.lines_checked
                res.waiting = more.waiting
            self.speed.update(done=1, seconds=res.seconds, per_second=n / res.seconds, dropped=res.dropped,
                              checked=res.lines_checked, quarter=new, stage="Done")
            self.log(who, f"Speed test: {n:,} lines in {res.seconds:.1f} s, {res.dropped} dropped")
        except Exception as e:
            self.speed.update(stage="Failed", error=str(e))
        finally:
            self.speed["running"] = False
            self.changed()
