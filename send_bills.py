"""Acts like an insurer's system: sends bills to PayRight through its API.

  python send_bills.py        (while server.py is running in another terminal)
"""
import sys
import time
from pathlib import Path

import httpx

from payright.engine import COLUMNS  # noqa: F401  (column names, for reference)

URL = "http://localhost:8000/api/v1/bills"
key = (Path(__file__).parent / "data" / "api_key.txt").read_text().strip()
stamp = int(time.time())


def send(name, visit, lines):
    bill = {"claim_id": f"{name}-{stamp}", "patient_id": f"P{stamp}-{visit}", "provider_id": "DR500",
            "service_date": "2027-01-15",
            "lines": [{"line_no": i, "code": c, "units": u, "modifier": m, "amount": a}
                      for i, (c, u, m, a) in enumerate(lines, 1)]}
    try:
        r = httpx.post(URL, json=bill, headers={"X-API-Key": key}, timeout=10)
    except httpx.ConnectError:
        sys.exit("PayRight isn't running. Start it first: python server.py")
    print(f"\n{bill['claim_id']}: {r.json()}")


# A code that already includes another one (sent on two separate bills), then too many units.
# Real CMS code numbers when the CMS tables are loaded, made-up ones for the demo rules.
if any((Path(__file__).parent / "data" / "raw").glob("20??Q?/*mue*")):
    big, part, many = "80053", "80048", "36415"
else:
    big, part, many = "X1522", "X1241", "X1005"

send("HOSP-A", 1, [(big, 1, "", 900)])
send("HOSP-B", 1, [(part, 1, "", 150)])
send("HOSP-C", 2, [(many, 5, "", 400)])
