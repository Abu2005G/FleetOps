"""Single source of truth for domain rules.

Imported by BOTH the pipeline (silver cleaning) and the API, so a bad CSV row and a bad
API request are rejected by exactly the same code with the same reason codes.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from enum import Enum
from typing import Any


class Status(str, Enum):
    REGISTERED = "REGISTERED"
    PICKED_UP = "PICKED_UP"
    IN_TRANSIT = "IN_TRANSIT"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


STATUSES = [s.value for s in Status]
TERMINAL = {Status.DELIVERED.value, Status.CANCELLED.value}
ACTIVE = {s for s in STATUSES if s not in TERMINAL}  # includes FAILED (can be re-attempted)

# Allowed transitions. DELIVERED and CANCELLED are terminal (rule 2 falls out of this).
# FAILED -> OUT_FOR_DELIVERY models a re-delivery attempt.
TRANSITIONS: dict[str, set[str]] = {
    "REGISTERED": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"IN_TRANSIT", "FAILED", "CANCELLED"},
    "IN_TRANSIT": {"OUT_FOR_DELIVERY", "FAILED", "CANCELLED"},
    "OUT_FOR_DELIVERY": {"DELIVERED", "FAILED", "CANCELLED"},
    "FAILED": {"OUT_FOR_DELIVERY", "CANCELLED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

CANONICAL_CITIES = ["Ahmedabad", "Bangalore", "Chennai", "Delhi", "Hyderabad",
                    "Jaipur", "Kochi", "Kolkata", "Mumbai", "Pune"]
CITY_ALIASES = {
    "bombay": "Mumbai", "new delhi": "Delhi", "bengaluru": "Bangalore", "blr": "Bangalore",
    "madras": "Chennai", "calcutta": "Kolkata", "hyd": "Hyderabad", "poona": "Pune",
    "cochin": "Kochi", "amdavad": "Ahmedabad",
}
_CITY_LOOKUP = {c.lower(): c for c in CANONICAL_CITIES} | CITY_ALIASES

STATUS_ALIASES = {
    "dlvd": "DELIVERED", "ofd": "OUT_FOR_DELIVERY", "canceled": "CANCELLED", "new": "REGISTERED",
}

MANDATORY = ["shipment_id", "customer_id", "source_city", "destination_city",
             "shipment_date", "expected_date", "status"]

_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d-%m-%Y"]


class RuleViolation(Exception):
    """A business-rule failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- normalisers
def is_blank(v: Any) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and v.strip() == "")


def normalize_city(v: Any) -> str | None:
    """Returns the canonical city, or None when blank. Unknown non-blank cities raise."""
    if is_blank(v):
        return None
    key = re.sub(r"\s+", " ", str(v)).strip().lower()
    if key in _CITY_LOOKUP:
        return _CITY_LOOKUP[key]
    raise RuleViolation("UNKNOWN_CITY", f"Unknown city '{v}'")


def normalize_status(v: Any) -> str | None:
    if is_blank(v):
        return None
    key = re.sub(r"[\s\-]+", "_", str(v).strip()).upper()
    key = STATUS_ALIASES.get(key.lower(), key)
    if key in STATUSES:
        return key
    raise RuleViolation("INVALID_STATUS", f"Unknown status '{v}'")


def parse_date(v: Any, field: str = "date") -> date | None:
    if is_blank(v):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise RuleViolation("INVALID_DATE", f"{field}: cannot parse '{v}'")


def parse_number(v: Any, field: str) -> float | None:
    if is_blank(v):
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        num = float(v)
    else:
        s = re.sub(r"[₹$,\s]|INR|Rs\.?", "", str(v), flags=re.I)
        try:
            num = float(s)
        except ValueError:
            raise RuleViolation(f"INVALID_{field.upper()}", f"{field}: '{v}' is not a number") from None
    if num != num or num in (float("inf"), float("-inf")):
        raise RuleViolation(f"INVALID_{field.upper()}", f"{field}: '{v}' is not a finite number")
    return num


# ---------------------------------------------------------------- validation
def normalize_shipment(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalise one raw shipment dict. Raises RuleViolation on the FIRST problem."""
    for f in MANDATORY:
        if is_blank(raw.get(f)):
            raise RuleViolation("MISSING_FIELD", f"Mandatory field '{f}' is missing")
    rec = {
        "shipment_id": str(raw["shipment_id"]).strip(),
        "customer_id": str(raw["customer_id"]).strip(),
        "agent_id": None if is_blank(raw.get("agent_id")) else str(raw["agent_id"]).strip(),
        "source_city": normalize_city(raw["source_city"]),
        "destination_city": normalize_city(raw["destination_city"]),
        "shipment_date": parse_date(raw["shipment_date"], "shipment_date"),
        "expected_date": parse_date(raw["expected_date"], "expected_date"),
        "actual_date": parse_date(raw.get("actual_date"), "actual_date"),
        "delivery_cost": parse_number(raw.get("delivery_cost"), "cost"),
        "distance_km": parse_number(raw.get("distance_km"), "distance"),
        "status": normalize_status(raw["status"]),
    }
    validate_shipment(rec)
    return rec


def validate_shipment(rec: dict[str, Any]) -> None:
    """Business rules on an already-normalised record (dates are `date`, numbers float)."""
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", rec["shipment_id"]):
        raise RuleViolation("INVALID_ID", "shipment_id must be 1-40 chars of letters, digits, '-' or '_'")
    sd, ed, ad = rec["shipment_date"], rec["expected_date"], rec.get("actual_date")
    if ed < sd:
        raise RuleViolation("EXPECTED_BEFORE_SHIPMENT", "expected_date cannot precede shipment_date")
    if ad is not None and ad < sd:  # rule 4
        raise RuleViolation("ACTUAL_BEFORE_SHIPMENT", "actual_date cannot precede shipment_date")
    if rec["status"] == "DELIVERED" and ad is None:  # rule 1
        raise RuleViolation("DELIVERED_WITHOUT_DATE", "A DELIVERED shipment needs an actual_date")
    if rec["status"] != "DELIVERED" and ad is not None:
        raise RuleViolation("ACTUAL_DATE_NOT_DELIVERED", "actual_date is only allowed on DELIVERED shipments")
    for f, code in (("delivery_cost", "NEGATIVE_COST"), ("distance_km", "NEGATIVE_DISTANCE")):  # rule 6
        v = rec.get(f)
        if v is not None and v < 0:
            raise RuleViolation(code, f"{f} cannot be negative")
    if rec["agent_id"] is None and rec["status"] not in ("REGISTERED", "CANCELLED"):
        raise RuleViolation("MISSING_AGENT", "An agent must be assigned once the shipment is picked up")


def check_transition(current: str, new: str) -> None:
    if current == new:
        raise RuleViolation("INVALID_TRANSITION", f"Shipment is already {current}")
    if current == "CANCELLED" and new == "DELIVERED":  # rule 2, explicit message
        raise RuleViolation("CANCELLED_TO_DELIVERED", "A cancelled shipment cannot be delivered")
    if new not in TRANSITIONS[current]:
        allowed = ", ".join(sorted(TRANSITIONS[current])) or "none (terminal)"
        raise RuleViolation("INVALID_TRANSITION", f"{current} -> {new} not allowed. Allowed: {allowed}")


def is_delayed(status: str, expected: date | None, actual: date | None, as_of: date) -> bool:
    """Rule 5 + overdue: delivered late, or still open past the expected date."""
    if expected is None:
        return False
    if status == "DELIVERED":
        return actual is not None and actual > expected
    if status in ACTIVE:
        return as_of > expected
    return False
