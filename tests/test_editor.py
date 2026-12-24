import pytest
from cases import b, lines_of, store
from payright.editor import EXAMPLES, RuleBook, find_clashes, parse, preview
from payright.engine import check_stream


@pytest.mark.parametrize("text,want", [
    ("Don't allow more than 2 units of XRAY1 per day", ("XRAY1", 2, "day")),
    ("Limit XRAY1 to 3 per line", ("XRAY1", 3, "line")),
    ("no more than two xray1 a day", ("XRAY1", 2, "day")),
    ("Reject fewer than 4 XRAY1", ("XRAY1", 3, "day")),
])
def test_limits(text, want):
    d = parse(text)
    assert (d["code"], d["max_units"], d["per"]) == want


@pytest.mark.parametrize("text,want", [
    ("Never pay STCH1 with SURG1", ("SURG1", "STCH1", 0)),
    ("STCH1 cannot be billed with SURG1 unless there is a modifier", ("SURG1", "STCH1", 1)),
    ("STCH1 is included in SURG1", ("SURG1", "STCH1", 0)),
])
def test_pairs(text, want):
    d = parse(text)
    assert (d["code1"], d["code2"], d["indicator"]) == want


@pytest.mark.parametrize("text", ["", "hello", "limit XRAY1", "allow more than 3 XRAY1",
                                  "XRAY1 STCH1", "pay STCH1 with SURG1", "between 2 and 3 XRAY1"])
def test_unclear_sentences_are_refused(text):
    with pytest.raises(ValueError):
        parse(text)


def test_examples_work():
    for e in EXAMPLES:
        parse(e)


def test_dates():
    d = parse("Limit XRAY1 to 3 per day from 2026-02-01 until 2026-02-28")
    assert (d["start"], d["end"], d["max_units"]) == (20260201, 20260228, 3)


def test_clashes():
    s = store()
    book = RuleBook(s)
    book.publish(parse("Limit PILL1 to 1 per line"))
    kinds = lambda text: {k for k, _ in find_clashes(parse(text), s.snapshot)}
    assert "Duplicate" in kinds("Limit PILL1 to 1 per line")
    assert "Conflict" in kinds("Limit PILL1 to 5 per line")
    assert "No effect" in kinds("Limit XRAY1 to 9 per day")
    assert "Stricter" in kinds("Never pay STCH1 with SURG1")
    assert "Conflict" in kinds("Never pay SURG1 with STCH1")
    assert not kinds("Limit ZZZZ9 to 1 per day")


def test_preview_changes_nothing_then_publish_works():
    s, bill = store(), lines_of(("", [b(1, "XRAY1", 3), b(1, "PILL1", claim="C2", who="P2")], None))
    draft = parse("Limit XRAY1 to 2 per day")
    p = preview(draft, bill, s.snapshot)
    assert p["newly_flagged"] == 1 and p["amount"] == 100 and p["lines_checked"] == 2
    assert not check_stream(bill, s).findings
    RuleBook(s).publish(draft)
    f = check_stream(bill, s).findings
    assert len(f) == 1 and f[0].table_version == "C001-v1"


def test_versions_and_undo(tmp_path):
    s = store()
    book = RuleBook(s, tmp_path / "r.json")
    book.publish(parse("Limit XRAY1 to 2 per day"))
    book.publish(parse("Limit XRAY1 to 1 per day"), "C001")
    assert book.current()[0]["max_units"] == 1
    book.roll_back("C001", 1)
    assert book.current()[0]["max_units"] == 2 and book.current()[0]["version"] == 3
    book.switch_off("C001")
    assert not book.current() and not s.snapshot.custom
    assert len(RuleBook(store(), tmp_path / "r.json").history) == 4
