import zipfile
import pytest
from cases import lines_of, store, b
from payright.data import make_demo_bills, make_demo_rules, DEMO_QUARTERS
from payright.engine import check_stream
from payright.rules import RuleStore, read_mue, read_ptp

PTP = ("Copyright notice\nColumn 1\tColumn 2\tpre\tEff\tDel\tMod\tWhy\n"
       "A1001\tB1001\t\t20200101\t*\t1\tx\n"
       "A1001\tB1002\t\t20200101\t20251231\t0\tx\n"        # ended before the quarter
       "A1001\tB1003\t\t20260401\t*\t0\tx\n"               # starts after the quarter
       "A1001\tB1004\t\t20260101\t20260101\t9\tx\n")       # never active


def test_reads_only_pairs_active_in_the_quarter(tmp_path):
    (tmp_path / "p.txt").write_text(PTP)
    assert set(read_ptp([tmp_path / "p.txt"], "2026Q1")) == {("A1001", "B1001")}
    assert set(read_ptp([tmp_path / "p.txt"], "2026Q2")) == {("A1001", "B1001"), ("A1001", "B1003")}
    assert set(read_ptp([tmp_path / "p.txt"], "2025Q4")) == {("A1001", "B1001"), ("A1001", "B1002")}


def test_reads_zip_and_quoted_csv(tmp_path):
    with zipfile.ZipFile(tmp_path / "m.zip", "w") as z:
        z.writestr("m.csv", '"Long, notice"\r\n"HCPCS/CPT Code",MUE,MAI,Why\r\nA1001,2,"3 Date of Service Edit: Clinical",x\r\n')
    assert read_mue([tmp_path / "m.zip"]) == {"A1001": (2, 3)}


def test_wrong_file_is_refused(tmp_path):
    (tmp_path / "x.txt").write_text("hello\nworld\n")
    with pytest.raises(ValueError):
        read_ptp([tmp_path / "x.txt"], "2026Q1")
    with pytest.raises(ValueError):
        read_mue([tmp_path / "x.txt"])


def test_corrected_file_removes_old_rules():
    s = store()
    bill = lines_of(("", [b(1, "SURG1"), b(2, "STCH1")], None))
    assert check_stream(bill, s).findings
    s.publish("2026Q1", {}, {"SURG1": (1, 2)})
    assert not check_stream(bill, s).findings
    assert s.snapshot.tables["2026Q1"].version == "2026Q1-r1"


def test_new_quarter_loads_while_bills_are_running(tmp_path):
    make_demo_rules(tmp_path, codes=200, pairs=2000)
    files = {q: ([tmp_path / f"ptp_{q}.txt"], [tmp_path / f"mue_{q}.csv"]) for q in DEMO_QUARTERS}
    bills = make_demo_bills(30_000, codes=200)
    live, full = RuleStore(), RuleStore()
    for q in DEMO_QUARTERS:
        full.load_quarter(q, *files[q])
        if q != DEMO_QUARTERS[-1]:
            live.load_quarter(q, *files[q])
    calls = []

    def halfway(res):
        calls.append(1)
        if len(calls) == 5:
            live.load_in_background(DEMO_QUARTERS[-1], *files[DEMO_QUARTERS[-1]]).join()

    a = check_stream(bills, live, batch=2000, on_batch=halfway)
    c = check_stream(bills, full)
    assert a.lines_in == 30_000 and a.dropped == 0 and not a.waiting
    assert set(a.findings) == set(c.findings)      # same answers as if loaded from the start


def test_missing_quarter_waits_and_is_not_dropped():
    r = check_stream(lines_of(("", [b(1, "SURG1", day=20270105)], None)), store())
    assert len(r.waiting) == 1 and r.dropped == 0 and r.lines_checked == 0
