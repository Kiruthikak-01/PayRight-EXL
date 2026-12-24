import pytest
from payright.data import convert_synpuf, move_date, read_bills, write_bills
from payright.engine import clean_line
from payright.rules import quarter_of


def test_move_date_stays_valid():
    for d in (20080101, 20080229, 20090531, 20101231, 20100830):
        new = move_date(d, ["2026Q4", "2027Q1"])
        assert quarter_of(new) in ("2026Q4", "2027Q1")
        assert new % 100 <= 28 or new // 100 % 100 != 2


def test_convert_synpuf(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("DESYNPUF_ID,CLM_ID,CLM_FROM_DT,PRF_PHYSN_NPI_1,PRF_PHYSN_NPI_2,LINE_NCH_PMT_AMT_1,LINE_NCH_PMT_AMT_2,HCPCS_CD_1,HCPCS_CD_2\n"
                 "AA,1,20080105,11,11,50.0,20.0,99213,\nAA,2,20090105,11,11,50.0,20.0,99213,G0008\n")
    lines, notes = convert_synpuf(p, ["2027Q1"])
    assert len(lines) == 3 == notes["lines"]
    assert lines[0][2] != lines[1][2]          # different original visits stay apart


def test_csv_round_trip_and_missing_column(tmp_path):
    line = clean_line(("c1", 1, "p1", "d1", "2026-01-10", "a1001", 2, "59,LT", 10))
    write_bills([line], tmp_path / "b.csv")
    assert read_bills(tmp_path / "b.csv") == [line]
    (tmp_path / "bad.csv").write_text("claim_id,code\n1,2\n")
    with pytest.raises(ValueError, match="Missing columns"):
        read_bills(tmp_path / "bad.csv")
