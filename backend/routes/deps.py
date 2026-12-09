"""Shared dependencies: one Filters definition used by every list/analytics endpoint."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import Query

from backend.errors import AppError
from backend.services.rules import RuleViolation, Status, normalize_city
from config import settings


def as_of() -> date:
    return settings().as_of


def filters(
    date_from: Optional[date] = Query(None, description="shipment_date >= (YYYY-MM-DD)"),
    date_to: Optional[date] = Query(None, description="shipment_date <= (YYYY-MM-DD)"),
    source_city: Optional[list[str]] = Query(None, description="Repeat for several"),
    destination_city: Optional[list[str]] = Query(None),
    agent_id: Optional[list[str]] = Query(None),
    status: Optional[list[Status]] = Query(None),
) -> dict:
    if date_from and date_to and date_from > date_to:
        raise AppError(422, "INVALID_DATE_RANGE", "date_from must be on or before date_to")
    try:
        src = [normalize_city(c) for c in source_city] if source_city else None
        dst = [normalize_city(c) for c in destination_city] if destination_city else None
    except RuleViolation as e:
        raise AppError(422, e.code, e.message) from None
    return {"date_from": date_from, "date_to": date_to, "source_city": src, "destination_city": dst,
            "agent_id": agent_id, "status": [s.value for s in status] if status else None}
