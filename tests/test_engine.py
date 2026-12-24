import pytest
from cases import CASES, lines_of, store
from payright.data import DEMO_QUARTERS, make_demo_bills, make_demo_rules
from payright.engine import check_stream
from payright.rules import RuleStore, quarter_bounds, quarter_of
from slow_checker import slow_check


def flags(res):
    return {(f.claim_id, f.line_no, f.rule) for f in res.findings}


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_hand_written_case(case):
    assert flags(check_stream(lines_of(case), store())) == case[2]


def test_every_flag_explains_itself():
    for f in check_stream(lines_of(CASES[4]), store()).findings:
        assert f.rule_id == "PTP-SURG1-STCH1" and f.table_version == "2026Q1-r0" and "SURG1" in f.reason


def test_quarters():
    assert quarter_of(20260331) == "2026Q1" and quarter_of(20260401) == "2026Q2"
    assert quarter_bounds("2026Q4") == (20261001, 20261231)


def test_agrees_with_slow_checker(tmp_path):
    make_demo_rules(tmp_path, codes=40, pairs=300)
    s = RuleStore()
    for q in DEMO_QUARTERS:
        s.load_quarter(q, [tmp_path / f"ptp_{q}.txt"], [tmp_path / f"mue_{q}.csv"])
    for seed in range(5):
        bills = make_demo_bills(1500, codes=40, seed=seed)
        fast = flags(check_stream(bills, s))
        assert fast == slow_check(bills, s.snapshot) and len(fast) > 100
