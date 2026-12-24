"""A second checker, written separately in the simplest way (every line against
every other line). It is slow, but if both checkers agree on thousands of random
bills, a mistake in the fast one is much less likely."""
from payright.rules import quarter_of

SIDES = {"E1","E2","E3","E4","FA","TA","LT","RT","LC","LD","RC","LM","RI"} | {
    f"{x}{i}" for x in "FT" for i in range(1, 10)}
OTHERS = {"24","25","57","58","78","79","27","59","91","XE","XS","XP","XU"}


def excused(m1, m2):
    m1, m2 = set(m1.split()), set(m2.split())
    for m in m1 | m2:
        if m in OTHERS:
            return True
        if m in SIDES and not (m in m1 and m in m2):
            return True
    return False


def slow_check(lines, snapshot):
    flags = set()
    for a in lines:
        t = snapshot.tables[quarter_of(a[4])]
        same_visit = [x for x in lines if x[2:5] == a[2:5]]
        if a[5] in t.mue:
            cap, mai = t.mue[a[5]]
            total = a[6] if mai == 1 else sum(x[6] for x in same_visit if x[5] == a[5])
            if total > cap:
                flags.add((a[0], a[1], "MUE"))
        for main in same_visit:
            for eff, dele, ind in t.ptp.get((main[5], a[5]), ()):
                if eff <= a[4] <= dele and not (ind == 1 and excused(main[7], a[7])):
                    flags.add((a[0], a[1], "PTP"))
    return flags
