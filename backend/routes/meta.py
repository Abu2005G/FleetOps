from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query

from backend.database import get_db
from backend.routes.deps import as_of
from backend.services.rules import CANONICAL_CITIES, STATUSES, TRANSITIONS

router = APIRouter(tags=["reference"])


@router.get("/health")
def health(conn=Depends(get_db)):
    n = conn.execute("SELECT count(*) FROM shipments").fetchone()[0]
    return {"status": "ok", "shipments": n}


@router.get("/meta")
def meta(conn=Depends(get_db), today: date = Depends(as_of)):
    """Reference data for UI dropdowns."""
    rng = conn.execute("SELECT min(shipment_date), max(shipment_date) FROM shipments").fetchone()
    agents = conn.execute("SELECT agent_id, name FROM delivery_agents ORDER BY agent_id")
    return {
        "as_of": today.isoformat(), "cities": CANONICAL_CITIES, "statuses": STATUSES,
        "transitions": {k: sorted(v) for k, v in TRANSITIONS.items()},
        "agents": [dict(a) for a in agents],
        "date_range": {"min": rng[0], "max": rng[1]},
    }


@router.get("/customers")
def customers(q: Optional[str] = Query(None, max_length=60), limit: int = Query(100, ge=1, le=1000),
              conn=Depends(get_db)):
    if q:
        rows = conn.execute("""SELECT * FROM customers WHERE customer_id LIKE ? OR name LIKE ?
                               ORDER BY customer_id LIMIT ?""", [f"%{q}%", f"%{q}%", limit])
    else:
        rows = conn.execute("SELECT * FROM customers ORDER BY customer_id LIMIT ?", [limit])
    return [dict(r) for r in rows]


@router.get("/agents")
def agents(conn=Depends(get_db)):
    return [dict(r) for r in conn.execute("SELECT * FROM delivery_agents ORDER BY agent_id")]
