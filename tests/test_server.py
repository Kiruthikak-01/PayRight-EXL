import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from server import create_app

ROOT = Path(__file__).parents[1]
USERS = {u["role"]: u for u in json.loads((ROOT / "demo_users.json").read_text())}


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return create_app(tmp_path_factory.mktemp("data"), feed=False)


def sign_in(app, role):
    c = TestClient(app)
    u = USERS[role]
    assert c.post("/api/login", json={"username": u["username"], "password": u["password"]}).status_code == 200
    return c


def bill(cid, patient, *lines, day="2027-01-15"):
    return {"claim_id": cid, "patient_id": patient, "provider_id": "DR1", "service_date": day,
            "lines": [{"line_no": i, "code": c, "units": u, "amount": 100} for i, (c, u) in enumerate(lines, 1)]}


def send(app, b, key=None):
    return TestClient(app).post("/api/v1/bills", json=b, headers={"X-API-Key": key or app.state.svc.api_key})


def test_login_and_roles(app):
    c = TestClient(app)
    assert c.get("/api/queue").status_code == 401
    assert c.post("/api/login", json={"username": "priya", "password": "wrong"}).status_code == 401
    assert sign_in(app, "reviewer").get("/api/system").status_code == 403
    assert sign_in(app, "rules").get("/api/queue").status_code == 403
    assert sign_in(app, "it").get("/api/rules").status_code == 403


def test_api_needs_key_and_valid_bill(app):
    assert send(app, bill("K1", "PK", ("X1005", 1)), "nope").status_code == 401
    assert send(app, bill("K1", "PK", ("X1005", 1), day="2027-02-31")).status_code == 422
    assert send(app, bill("K1", "PK")).status_code == 422
    assert not app.state.svc.claim("K1")


def test_bill_is_checked_on_arrival_and_only_once(app):
    r = send(app, bill("A1", "PA", ("X1005", 5))).json()
    assert r["status"] == "review" and "limit is 2" in r["lines"][0]["reasons"][0]
    assert send(app, bill("A1", "PA", ("X1005", 5))).status_code == 409


def test_mistake_across_two_bills_and_decision(app):
    assert send(app, bill("S2", "PS", ("X1241", 1))).json()["status"] == "clear"
    send(app, bill("S1", "PS", ("X1522", 1)))
    c = sign_in(app, "reviewer")
    b = c.get("/api/bills/S2").json()                 # the earlier bill is now flagged
    assert b["status"] == "review" and b["related"] == ["S1"]
    line = b["lines"][0]["id"]
    done = c.post(f"/api/lines/{line}/decision", json={"decision": "deny", "note": "in S1"}).json()
    assert done["status"] == "decided" and done["lines"][0]["decided_by"] == "Priya"
    assert c.get("/api/queue").json()["numbers"]["stopped"] == 100
    assert c.delete(f"/api/lines/{line}/decision").json()["status"] == "review"


def test_csv_upload(app):
    c = sign_in(app, "reviewer")
    good = "claim_id,line_no,patient_id,provider_id,service_date,code,units,modifier,amount\nU1,1,PU,D1,20270115,X1005,9,,50\n"
    assert c.post("/api/upload", files={"file": ("b.csv", good)}).json() == {"bills": 1, "lines": 1}
    assert c.post("/api/upload", files={"file": ("b.csv", "a,b\n1,2\n")}).status_code == 422


def test_new_rule_applies_to_the_next_bill(app):
    c = sign_in(app, "rules")
    p = c.post("/api/rules/preview", json={"text": "No more than 1 unit of ZZZ99 per day"}).json()
    assert p["new"] == 0 and p["clashes"] == []
    assert c.post("/api/rules/preview", json={"text": "hello"}).status_code == 422
    r = c.post("/api/rules", json={"text": "No more than 1 unit of ZZZ99 per day"}).json()
    assert send(app, bill("R1", "PR", ("ZZZ99", 2))).json()["status"] == "review"
    c.post(f"/api/rules/{r['id']}/off")
    assert send(app, bill("R2", "PR2", ("ZZZ99", 2))).json()["status"] == "clear"
    c.post(f"/api/rules/{r['id']}/restore?version=1")
    assert send(app, bill("R3", "PR3", ("ZZZ99", 2))).json()["status"] == "review"


def test_waiting_bill_is_checked_when_rules_arrive_and_rules_survive_restart(tmp_path):
    app = create_app(tmp_path, feed=False)
    assert send(app, bill("W1", "PW", ("A1001", 3), day="2027-05-01")).json()["status"] == "waiting"
    c = sign_in(app, "it")
    files = [("ptp", ("p.txt", "A1001\tB1001\t\t20200101\t*\t1\tx\n")), ("mue", ("m.csv", "A1001,2,3 Date\n"))]
    assert c.post("/api/quarters", data={"quarter": "2027Q2"}, files=files).json()["limits"] == 1
    assert app.state.svc.claim("W1")["status"] == "review"
    bad = [("ptp", ("p.txt", "hello")), ("mue", ("m.csv", "hello"))]
    assert c.post("/api/quarters", data={"quarter": "2027Q2"}, files=bad).status_code == 422
    again = create_app(tmp_path, feed=False).state.svc
    assert set(again.store.snapshot.tables) == {"2027Q2"} and again.claim("W1")


def test_feed_bills_are_valid(app):
    svc = app.state.svc
    states = [next(iter(svc.receive([(f"F{i}", *r[1:]) for r in svc.test_bill()], "test").values()))["status"] for i in range(60)]
    assert "review" in states and "clear" in states


def test_accuracy_and_page(app):
    a = sign_in(app, "it").get("/api/accuracy").json()
    assert a["precision"] == a["recall"] == 1
    assert "PayRight" in TestClient(app).get("/").text


def test_new_account(app):
    c = TestClient(app)
    new = {"name": "Asha Rao", "username": "Asha", "password": "test-pass-1", "role": "reviewer"}
    assert c.post("/api/register", json=new).json()["name"] == "Asha Rao"
    assert c.get("/api/queue").status_code == 200
    assert c.get("/api/system").status_code == 403
    assert TestClient(app).post("/api/register", json=new).status_code == 409
    again = {"username": "asha", "password": "test-pass-1"}
    assert TestClient(app).post("/api/login", json=again).status_code == 200
    for bad in ({"password": "short"}, {"role": "boss"}, {"name": ""}, {"username": "a b"}):
        assert TestClient(app).post("/api/register", json={**new, "username": "other", **bad}).status_code == 422
