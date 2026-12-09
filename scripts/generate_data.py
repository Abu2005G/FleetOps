"""Generate a realistic *dirty* logistics dataset with known, countable defects.

Usage:
    python scripts/generate_data.py                       # ~600 shipments into ./data
    python scripts/generate_data.py --shipments 50000 --out /tmp/big --seed 7

Defects injected on purpose (so the pipeline has something to clean):
  exact duplicate rows, conflicting duplicate IDs, city spelling variants,
  status spelling variants, mixed date formats, unparseable dates,
  currency-formatted / negative / non-numeric costs, negative distances,
  DELIVERED without actual date, actual date before shipment date,
  missing mandatory fields, unknown customer/agent references, invalid statuses,
  tracking events for unknown shipments.
"""
from __future__ import annotations

import argparse
import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

CITIES = {
    "Mumbai": (19.076, 72.878), "Delhi": (28.704, 77.102), "Bangalore": (12.972, 77.595),
    "Chennai": (13.083, 80.271), "Hyderabad": (17.385, 78.487), "Pune": (18.520, 73.857),
    "Kolkata": (22.573, 88.364), "Ahmedabad": (23.023, 72.571), "Jaipur": (26.912, 75.787),
    "Kochi": (9.931, 76.267),
}
CITY_VARIANTS = {
    "Mumbai": ["mumbai", " MUMBAI ", "Bombay"], "Delhi": ["New Delhi", "delhi ", "DELHI"],
    "Bangalore": ["Bengaluru", "bangalore", "BLR"], "Chennai": ["chennai", "Madras"],
    "Kolkata": ["Calcutta", "kolkata"], "Hyderabad": ["hyderabad", "HYD"],
    "Pune": ["pune", "Poona"], "Kochi": ["Cochin", "kochi"],
    "Ahmedabad": ["ahmedabad", "Amdavad"], "Jaipur": ["jaipur ", "JAIPUR"],
}
STATUS_VARIANTS = {
    "DELIVERED": ["delivered", "Delivered ", "DLVD"], "IN_TRANSIT": ["In Transit", "in-transit"],
    "OUT_FOR_DELIVERY": ["OFD", "out for delivery"], "PICKED_UP": ["picked up", "Picked-Up"],
    "CANCELLED": ["Canceled", "cancelled"], "FAILED": ["failed", "Failed"],
    "REGISTERED": ["registered", "New"],
}
FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Isha", "Vikram", "Ananya", "Arjun", "Sara",
         "Nikhil", "Priya", "Farhan", "Neha", "Rahul", "Zoya", "Karan", "Tara", "Imran", "Leela"]
LAST = ["Sharma", "Iyer", "Khan", "Reddy", "Das", "Mehta", "Nair", "Gupta", "Singh", "Patel"]
FLOW = ["REGISTERED", "PICKED_UP", "IN_TRANSIT", "OUT_FOR_DELIVERY"]


def road_km(a: str, b: str) -> float:
    (la1, lo1), (la2, lo2) = CITIES[a], CITIES[b]
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * 6371 * math.asin(math.sqrt(h)) * 1.25, 1)  # 1.25 road factor


def fmt_date(d: date, rng: random.Random, messy: bool) -> str:
    if not messy or rng.random() > 0.15:
        return d.isoformat()
    return rng.choice([d.strftime("%d/%m/%Y"), d.strftime("%Y/%m/%d"), d.strftime("%d-%b-%Y")])


def generate(out: Path, n_shipments: int, seed: int, end: date) -> dict:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    city_names = list(CITIES)
    start = end - timedelta(days=90)
    defects: dict[str, int] = {}

    def bump(k: str, n: int = 1) -> None:
        defects[k] = defects.get(k, 0) + n

    # ---- customers ----
    n_customers = max(60, n_shipments // 10)
    customers = []
    for i in range(1, n_customers + 1):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        customers.append({
            "customer_id": f"C{i:05d}", "name": name, "city": rng.choice(city_names),
            "phone": f"+91-9{rng.randint(100000000, 999999999)}",
            "email": f"{name.lower().replace(' ', '.')}{i}@example.com",
        })
    cust_rows = customers + [dict(customers[3])]  # exact duplicate customer
    cust_rows.append({"customer_id": "", "name": "No Id Person", "city": "Pune", "phone": "", "email": ""})
    bump("customer_duplicate"); bump("customer_missing_id")
    _write(out / "customers.csv", cust_rows)

    # ---- agents (some deliberately unreliable) ----
    n_agents = max(15, n_shipments // 40)
    agents = []
    for i in range(1, n_agents + 1):
        agents.append({
            "agent_id": f"A{i:03d}", "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            "base_city": rng.choice(city_names), "vehicle_type": rng.choice(["Bike", "Van", "Truck"]),
            "active": "true",
        })
    _write(out / "delivery_agents.csv", agents)
    bad_agents = {a["agent_id"] for a in agents[:3]}
    slow_cities = {"Kolkata", "Kochi"}

    # ---- shipments ----
    shipments, events = [], []
    for i in range(1, n_shipments + 1):
        sid = f"SHP{i:06d}"
        src, dst = rng.sample(city_names, 2)
        if rng.random() < 0.3:  # intra-city deliveries are common
            dst = src
        dist = round(12.0 + rng.random() * 25, 1) if src == dst else road_km(src, dst)
        agent = rng.choice(agents)["agent_id"]
        cust = rng.choice(customers)["customer_id"]
        ship_d = start + timedelta(days=rng.randint(0, 90))
        transit = 1 + math.ceil(dist / 600)
        exp_d = ship_d + timedelta(days=transit)
        age = (end - ship_d).days
        fail_p = 0.25 if agent in bad_agents else 0.05
        delay_p = 0.15 + (0.25 if dst in slow_cities else 0) + (0.15 if agent in bad_agents else 0)

        if age <= transit + 1:  # recent shipments still moving
            status = rng.choice(FLOW)
        else:
            r = rng.random()
            if r < fail_p:
                status = "FAILED"
            elif r < fail_p + 0.04:
                status = "CANCELLED"
            elif r < fail_p + 0.09:
                status = rng.choice(["IN_TRANSIT", "OUT_FOR_DELIVERY"])  # stuck
            else:
                status = "DELIVERED"
        actual = None
        if status == "DELIVERED":
            slip = rng.randint(1, 4) if rng.random() < delay_p else -rng.randint(0, min(1, transit - 1))
            actual = min(exp_d + timedelta(days=slip), end)
        cost = round(80 + dist * rng.uniform(1.1, 1.6) + rng.uniform(0, 120), 2)
        shipments.append({
            "shipment_id": sid, "customer_id": cust, "source_city": src, "destination_city": dst,
            "agent_id": agent, "shipment_date": ship_d, "expected_date": exp_d, "actual_date": actual,
            "delivery_cost": cost, "distance_km": dist, "status": status,
        })
        # tracking events consistent with the final status
        path = {"REGISTERED": FLOW[:1], "PICKED_UP": FLOW[:2], "IN_TRANSIT": FLOW[:3],
                "OUT_FOR_DELIVERY": FLOW, "DELIVERED": FLOW + ["DELIVERED"],
                "FAILED": FLOW + ["FAILED"], "CANCELLED": FLOW[:2] + ["CANCELLED"]}[status]
        t = ship_d
        for k, st in enumerate(path):
            if st == "DELIVERED" and actual:
                t = actual
            elif k:
                t = min(t + timedelta(days=rng.choice([0, 0, 1])), end)
            events.append({"shipment_id": sid, "status": st,
                           "event_time": f"{t.isoformat()} {8 + k:02d}:{rng.randint(0, 59):02d}:00",
                           "location": src if k < 2 else dst})

    # ---- serialise with mess ----
    rows = []
    for s in shipments:
        r = dict(s)
        for col in ("source_city", "destination_city"):
            if rng.random() < 0.12:
                r[col] = rng.choice(CITY_VARIANTS[r[col]]); bump("city_variant")
        if rng.random() < 0.12:
            r["status"] = rng.choice(STATUS_VARIANTS[r["status"]]); bump("status_variant")
        for col in ("shipment_date", "expected_date", "actual_date"):
            r[col] = fmt_date(r[col], rng, True) if r[col] else ""
        if rng.random() < 0.05:
            r["delivery_cost"] = f"₹{r['delivery_cost']:,.2f}"; bump("currency_cost")
        rows.append(r)

    def corrupt(kind: str, fn, count: int) -> None:
        for r in rng.sample(rows, min(count, len(rows))):
            fn(r)
        bump(kind, count)

    k = max(3, n_shipments // 100)
    corrupt("negative_cost", lambda r: r.update(delivery_cost="-" + str(r["delivery_cost"]).lstrip("₹")), k)
    corrupt("non_numeric_cost", lambda r: r.update(delivery_cost=rng.choice(["abc", "N/A", "twelve"])), k)
    corrupt("missing_cost", lambda r: r.update(delivery_cost=""), k)
    corrupt("negative_distance", lambda r: r.update(distance_km=-abs(float(r["distance_km"]))), k)
    corrupt("bad_date", lambda r: r.update(shipment_date=rng.choice(["2026-13-45", "N/A", "yesterday"])), k)
    corrupt("delivered_no_actual", lambda r: r.update(status="DELIVERED", actual_date=""), k)
    corrupt("actual_before_ship", lambda r: r.update(
        status="DELIVERED", actual_date=(date.fromisoformat(_iso(r["shipment_date"], r)) - timedelta(days=3)).isoformat()
        if _iso(r["shipment_date"], r) else "2020-01-01"), k)
    corrupt("missing_customer", lambda r: r.update(customer_id=""), k)
    corrupt("unknown_agent", lambda r: r.update(agent_id="A999"), k)
    corrupt("unknown_customer", lambda r: r.update(customer_id="C99999"), k)
    corrupt("invalid_status", lambda r: r.update(status=rng.choice(["LOST", "RETURNED", "???"])), k)
    corrupt("missing_destination", lambda r: r.update(destination_city=""), k)

    # duplicates: exact copies + conflicting copies with the same ID
    exact = [dict(r) for r in rng.sample(rows, k * 2)]
    conflict = []
    for r in rng.sample(rows, k):
        c = dict(r)
        c["delivery_cost"] = 999.0  # same ID, different content -> conflicting duplicate
        conflict.append(c)
    bump("exact_duplicate", len(exact)); bump("conflicting_duplicate", len(conflict))
    rows.extend(exact + conflict)
    missing_id = dict(rows[0]); missing_id["shipment_id"] = ""
    rows.append(missing_id); bump("missing_shipment_id")
    rng.shuffle(rows)

    half = len(rows) // 2
    _write(out / "shipments_part1.csv", rows[:half])
    _write(out / "shipments_part2.csv", rows[half:])

    events.append({"shipment_id": "SHP999999", "status": "IN_TRANSIT", "event_time": f"{end} 10:00:00", "location": "Pune"})
    events.append({"shipment_id": shipments[0]["shipment_id"], "status": "TELEPORTED", "event_time": "not-a-time", "location": ""})
    bump("bad_events", 2)
    _write(out / "tracking_events.csv", events)
    return {"shipments": n_shipments, "rows_written": len(rows), "events": len(events), "defects": defects}


def _iso(v: str, r: dict) -> str | None:
    try:
        return date.fromisoformat(v).isoformat()
    except (ValueError, TypeError):
        return None


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data"))
    ap.add_argument("--shipments", type=int, default=600)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--end-date", default=date.today().isoformat())
    a = ap.parse_args()
    print(generate(Path(a.out), a.shipments, a.seed, date.fromisoformat(a.end_date)))
