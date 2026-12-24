"""PayRight website and API.   Start it with:  python server.py"""
import argparse
import asyncio
import io
import json
import re
import sys
import threading
import webbrowser
import zipfile
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from payright.data import read_bills
from payright.editor import EXAMPLES, describe, find_clashes, parse, preview
from payright.engine import check_stream
from payright.service import Duplicate, Service

ROOT = Path(__file__).parent


class Login(BaseModel):
    username: str
    password: str


class Line(BaseModel):
    line_no: int = Field(ge=1)
    code: str = Field(min_length=5, max_length=5)
    units: int = Field(1, ge=1)
    modifier: str = ""
    amount: float = Field(0, ge=0)


class Account(BaseModel):
    name: str = Field(max_length=80)
    username: str = Field(max_length=60)
    password: str = Field(max_length=200)
    role: str


class Bill(BaseModel):
    claim_id: str = Field(min_length=1, max_length=40)
    patient_id: str = Field(min_length=1, max_length=40)
    provider_id: str = Field(min_length=1, max_length=40)
    service_date: str
    lines: list[Line] = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    decision: str
    note: str = ""


class Sentence(BaseModel):
    text: str = Field(max_length=300)
    rule_id: str | None = None


def create_app(folder=ROOT / "data", feed=None):
    svc = Service(folder, ROOT / "demo_users.json", feed)
    app = FastAPI(title="PayRight API")
    app.state.svc = svc

    @app.exception_handler(Duplicate)
    async def duplicate(_, e):
        return JSONResponse({"detail": str(e)}, 409)

    @app.exception_handler(ValueError)
    async def bad_value(_, e):
        return JSONResponse({"detail": str(e)}, 422)

    def user(request: Request):
        me = svc.sessions.get(request.cookies.get("payright", ""))
        if not me:
            raise HTTPException(401, "Please sign in.")
        return me

    def only(role):
        def check(me=Depends(user)):
            if me["role"] != role:
                raise HTTPException(403, "Your account can't do this.")
            return me
        return check

    reviewer, rules, it = only("reviewer"), only("rules"), only("it")

    # ---------- for the insurer's own system ----------
    @app.post("/api/v1/bills", tags=["For other systems"])
    def send_bill(bill: Bill, x_api_key: str = Header("")):
        """Send one bill. It is checked at once, together with earlier bills from the same visit."""
        import secrets
        if not secrets.compare_digest(x_api_key.encode(), svc.api_key.encode()):
            raise HTTPException(401, "Wrong or missing API key.")
        rows = [(bill.claim_id, ln.line_no, bill.patient_id, bill.provider_id, bill.service_date, ln.code,
                 ln.units, ln.modifier, ln.amount) for ln in bill.lines]
        c = svc.receive(rows, "API")[bill.claim_id.strip()]
        return {"claim_id": c["id"], "status": c["status"], "checked_in_ms": round(c["ms"], 2),
                "lines": [{"line_no": ln["line_no"], "result": ln["state"],
                           "reasons": [f["reason"] for f in ln["flags"]]} for ln in c["lines"]]}

    # ---------- signing in ----------
    @app.post("/api/login")
    def login(body: Login):
        token = svc.login(body.username, body.password)
        if not token:
            raise HTTPException(401, "The username or password is wrong.")
        res = JSONResponse(svc.sessions[token])
        res.set_cookie("payright", token, httponly=True, samesite="strict", max_age=12 * 3600)
        return res

    @app.post("/api/register")
    def register(body: Account):
        token = svc.register(body.name, body.username, body.password, body.role)
        res = JSONResponse(svc.sessions[token])
        res.set_cookie("payright", token, httponly=True, samesite="strict", max_age=12 * 3600)
        return res

    @app.post("/api/logout")
    def logout(request: Request):
        svc.sessions.pop(request.cookies.get("payright", ""), None)
        res = JSONResponse({"ok": True})
        res.delete_cookie("payright")
        return res

    @app.get("/api/me")
    def who(me=Depends(user)):
        return {**me, "demo": svc.demo, "feeding": svc.feeding}

    @app.get("/api/events")
    async def events(request: Request, me=Depends(user)):
        async def stream():
            seen = -1
            while not await request.is_disconnected():
                if svc.version != seen or svc.speed["running"]:
                    seen = svc.version
                    yield f"data: {json.dumps({'v': seen, 'demo': svc.demo, 'feeding': svc.feeding})}\n\n"
                await asyncio.sleep(0.25)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---------- claims reviewer ----------
    @app.get("/api/queue")
    def queue(view: str = "review", me=Depends(reviewer)):
        if view not in ("review", "decided", "clear", "waiting"):
            raise ValueError("Unknown list.")
        return {"items": svc.queue(view), "numbers": svc.numbers()}

    @app.get("/api/bills/{claim_id}")
    def bill(claim_id: str, me=Depends(reviewer)):
        found = svc.claim(claim_id)
        if not found:
            raise HTTPException(404, "This bill doesn't exist.")
        return found

    @app.post("/api/lines/{line_id}/decision")
    def decide(line_id: int, body: Decision, me=Depends(reviewer)):
        return svc.decide(line_id, body.decision, body.note, me["name"])

    @app.delete("/api/lines/{line_id}/decision")
    def undo(line_id: int, me=Depends(reviewer)):
        return svc.undo(line_id, me["name"])

    @app.post("/api/upload")
    def upload(file: UploadFile = File(), me=Depends(reviewer)):
        try:
            rows = read_bills(io.StringIO(file.file.read(30_000_000).decode("utf-8-sig")))
        except UnicodeDecodeError:
            raise ValueError("This isn't a CSV text file.")
        if len(rows) > 50_000:
            raise ValueError("Upload at most 50,000 lines at a time.")
        svc.receive(rows, "upload")
        bills = len({r[0] for r in rows})
        svc.log(me["name"], f"Uploaded {bills:,} bills ({len(rows):,} lines)")
        return {"bills": bills, "lines": len(rows)}

    # ---------- rules manager ----------
    @app.get("/api/rules")
    def list_rules(me=Depends(rules)):
        latest = {r["id"]: r for r in svc.book.history}
        return {"examples": EXAMPLES, "rules": [
            {**r, "meaning": describe(r), "history": [
                {"version": h["version"], "meaning": describe(h), "action": h["action"], "saved_at": h["saved_at"]}
                for h in reversed(svc.book.history) if h["id"] == r["id"]]}
            for r in sorted(latest.values(), key=lambda r: r["id"], reverse=True)]}

    @app.post("/api/rules/preview")
    def try_rule(body: Sentence, me=Depends(rules)):
        draft = parse(body.text)
        snap = svc.store.snapshot
        lines, kind = svc.sample()
        clashes = list(dict.fromkeys(find_clashes({**draft, "id": body.rule_id}, snap)))
        p = preview({**draft, **({"id": body.rule_id} if body.rule_id else {})}, lines, snap)
        return {"meaning": describe(draft), "clashes": clashes, "checked": p["lines_checked"], "kind": kind,
                "new": p["newly_flagged"], "amount": p["amount"],
                "examples": [{"claim": f.claim_id, "line": f.line_no, "reason": f.reason, "amount": f.amount}
                             for f in p["examples"][:5]]}

    @app.post("/api/rules")
    def publish(body: Sentence, me=Depends(rules)):
        if body.rule_id and body.rule_id not in {r["id"] for r in svc.book.history}:
            raise ValueError("This rule doesn't exist.")
        with svc.lock:
            r = svc.book.publish(parse(body.text), body.rule_id)
        svc.log(me["name"], f"Published {r['id']} v{r['version']}: {describe(r)}")
        return {"id": r["id"], "version": r["version"]}

    @app.post("/api/rules/{rule_id}/{action}")
    def change_rule(rule_id: str, action: str, version: int = 1, me=Depends(rules)):
        count = sum(r["id"] == rule_id for r in svc.book.history)
        if not count or action not in ("off", "restore") or not 1 <= version <= count:
            raise HTTPException(404, "This rule or version doesn't exist.")
        with svc.lock:
            r = svc.book.switch_off(rule_id) if action == "off" else svc.book.roll_back(rule_id, version)
        svc.log(me["name"], f"{rule_id} {r['action']}")
        return {"ok": True}

    # ---------- IT team ----------
    @app.get("/api/system")
    def system(request: Request, me=Depends(it)):
        return {"tables": [{"quarter": q, "version": t.version, "pairs": len(t.ptp), "limits": len(t.mue)}
                           for q, t in sorted(svc.store.snapshot.tables.items(), reverse=True)],
                "demo": svc.demo, "feeding": svc.feeding, "numbers": svc.numbers(), "speed": svc.speed,
                "url": f"{request.base_url}api/v1/bills", "key": svc.api_key,
                "log": svc.q("SELECT at, who, what FROM log ORDER BY id DESC LIMIT 60")}

    @app.post("/api/quarters")
    def add_quarter(quarter: str = Form(), ptp: list[UploadFile] = File(), mue: list[UploadFile] = File(),
                    me=Depends(it)):
        if not re.fullmatch(r"20\d\dQ[1-4]", quarter):
            raise ValueError("Write the quarter like 2027Q1.")
        if any(Path(f.filename or "").suffix.lower() not in (".zip", ".txt", ".csv") for f in ptp + mue):
            raise ValueError("Use the .zip, .txt or .csv files from CMS.")
        try:
            t = svc.add_quarter(quarter, [(f.filename, f.file.read()) for f in ptp],
                                [(f.filename, f.file.read()) for f in mue], me["name"])
        except zipfile.BadZipFile:
            raise ValueError("One of the zip files is damaged. Download it again.")
        return {"version": t.version, "pairs": len(t.ptp), "limits": len(t.mue)}

    @app.post("/api/feed/{state}")
    def feed_switch(state: str, me=Depends(it)):
        svc.feeding = state == "on"
        svc.log(me["name"], f"Test feed switched {'on' if svc.feeding else 'off'}")
        return {"feeding": svc.feeding}

    @app.post("/api/speed")
    def speed(n: int = 1_000_000, me=Depends(it)):
        if n not in (100_000, 500_000, 1_000_000):
            raise ValueError("Choose 100,000, 500,000 or 1,000,000 lines.")
        svc.start_speed_test(n, me["name"])
        return {"ok": True}

    @app.get("/api/accuracy")
    def accuracy(me=Depends(it)):
        sys.path.insert(0, str(ROOT / "tests"))
        from cases import CASES, lines_of, store
        rows, tp, fp, fn = [], 0, 0, 0
        for case in CASES:
            got = {(f.claim_id, f.line_no, f.rule) for f in check_stream(lines_of(case), store()).findings}
            tp, fp, fn = tp + len(got & case[2]), fp + len(got - case[2]), fn + len(case[2] - got)
            rows.append({"name": case[0], "ok": got == case[2]})
        return {"cases": rows, "precision": tp / (tp + fp or 1), "recall": tp / (tp + fn or 1)}

    # ---------- website ----------
    @app.get("/api/demo-users")
    def demo_users():
        return json.loads((ROOT / "demo_users.json").read_text(encoding="utf-8"))

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(ROOT / "web" / "index.html")

    app.mount("/", StaticFiles(directory=ROOT / "web"))
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    site = f"http://localhost:{args.port}"
    application = create_app()
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, [site]).start()
    print(f"\n  PayRight is running at {site}\n  Press Ctrl + C to stop.\n")
    uvicorn.run(application, host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=1)
