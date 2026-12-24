"""Hand-written test bills with the answers we expect.

Rules are tiny and made up. Each case: (name, lines, expected flags).
Line:   (claim, line, patient, doctor, date, code, units, modifier)
Expect: {(claim, line, "MUE" or "PTP")}
"""
from payright.engine import clean_line
from payright.rules import NO_END, RuleStore

Y, N = 1, 0   # exception allowed: yes / no


def store():
    s = RuleStore()
    ptp1 = {("SURG1", "STCH1"): ((20200101, NO_END, Y),),
            ("SURG1", "CAMR1"): ((20200101, NO_END, N),),
            ("LABS1", "BLOD1"): ((20200101, 20260215, N),)}     # ends mid-quarter
    mue1 = {"SURG1": (1, 2), "XRAY1": (4, 3), "PILL1": (2, 1), "STCH1": (1, 1)}
    s.publish("2026Q1", ptp1, mue1)
    ptp2 = {("SURG1", "STCH1"): ((20200101, NO_END, N),),       # exception removed
            ("SURG1", "XRAY1"): ((20260401, NO_END, N),)}       # new pair
    s.publish("2026Q2", ptp2, {**mue1, "XRAY1": (2, 3)})        # limit lowered
    return s


Q1, Q2 = 20260110, 20260410


def b(no, code, units=1, mod="", claim="C1", who="P1", doc="D1", day=Q1):
    return (claim, no, who, doc, day, code, units, mod)


CASES = [
    ("clean bill", [b(1, "SURG1"), b(2, "XRAY1", 4)], set()),
    ("too many X-rays", [b(1, "XRAY1", 5)], {("C1", 1, "MUE")}),
    ("exactly at the limit", [b(1, "PILL1", 2)], set()),
    ("unknown code has no rule", [b(1, "ZZZZ9", 99)], set()),
    ("stitching inside surgery", [b(1, "SURG1"), b(2, "STCH1")], {("C1", 2, "PTP")}),
    ("stitching alone is fine", [b(1, "STCH1")], set()),
    ("line order does not matter", [b(1, "STCH1"), b(2, "SURG1")], {("C1", 1, "PTP")}),
    ("modifier 59 excuses the pair", [b(1, "SURG1"), b(2, "STCH1", mod="59")], set()),
    ("modifier on the main code also works", [b(1, "SURG1", mod="XS"), b(2, "STCH1")], set()),
    ("modifier can't help when not allowed", [b(1, "SURG1"), b(2, "CAMR1", mod="59")], {("C1", 2, "PTP")}),
    ("unrelated modifier is no excuse", [b(1, "SURG1"), b(2, "STCH1", mod="GA")], {("C1", 2, "PTP")}),
    ("left and right are separate", [b(1, "SURG1", mod="LT"), b(2, "STCH1", mod="RT")], set()),
    ("same side is no excuse", [b(1, "SURG1", mod="LT"), b(2, "STCH1", mod="LT")], {("C1", 2, "PTP")}),
    ("same side but also 59", [b(1, "SURG1", mod="LT"), b(2, "STCH1", mod="LT 59")], set()),
    ("pair split over two claims", [b(1, "SURG1"), b(1, "STCH1", claim="C2")], {("C2", 1, "PTP")}),
    ("different day", [b(1, "SURG1"), b(2, "STCH1", day=Q1 + 1)], set()),
    ("different doctor", [b(1, "SURG1"), b(2, "STCH1", doc="D2")], set()),
    ("different patient", [b(1, "SURG1"), b(2, "STCH1", who="P2")], set()),
    ("messy IDs still match", [b(1, "SURG1", doc="d1 "), b(2, "stch1", who=" p1")], {("C1", 2, "PTP")}),
    ("per-day limit adds lines up", [b(1, "XRAY1", 3), b(2, "XRAY1", 3)], {("C1", 1, "MUE"), ("C1", 2, "MUE")}),
    ("per-day limit across claims", [b(1, "XRAY1", 3), b(1, "XRAY1", 2, claim="C2")],
     {("C1", 1, "MUE"), ("C2", 1, "MUE")}),
    ("per-line limit does not add up", [b(1, "PILL1", 2), b(2, "PILL1", 2)], set()),
    ("one line breaks both rules", [b(1, "SURG1"), b(2, "STCH1", 2)], {("C1", 2, "PTP"), ("C1", 2, "MUE")}),
    ("Q1 bill uses the Q1 limit", [b(1, "XRAY1", 3)], set()),
    ("Q2 bill uses the Q2 limit", [b(1, "XRAY1", 3, day=Q2)], {("C1", 1, "MUE")}),
    ("exception gone in Q2", [b(1, "SURG1", day=Q2), b(2, "STCH1", mod="59", day=Q2)], {("C1", 2, "PTP")}),
    ("pair that starts in Q2, billed in Q1", [b(1, "SURG1"), b(2, "XRAY1")], set()),
    ("pair that starts in Q2, billed in Q2", [b(1, "SURG1", day=Q2), b(2, "XRAY1", day=Q2)], {("C1", 2, "PTP")}),
    ("last day of a pair", [b(1, "LABS1", day=20260215), b(2, "BLOD1", day=20260215)], {("C1", 2, "PTP")}),
    ("day after a pair ends", [b(1, "LABS1", day=20260216), b(2, "BLOD1", day=20260216)], set()),
]


def lines_of(case):
    return [clean_line((*row, 100)) for row in case[1]]
