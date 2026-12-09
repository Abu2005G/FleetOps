"""Pydantic request/response schemas - these ARE the API contract (see /docs)."""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.services.rules import Status

ID = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$")
CITY = Field(min_length=1, max_length=60)
MONEY = Field(default=None, allow_inf_nan=False)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ShipmentCreate(Strict):
    shipment_id: Optional[str] = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$",
                                       description="Optional; generated when omitted")
    customer_id: str = ID
    agent_id: Optional[str] = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$")
    source_city: str = CITY
    destination_city: str = CITY
    shipment_date: date
    expected_date: date
    actual_date: Optional[date] = None
    delivery_cost: Optional[float] = MONEY
    distance_km: Optional[float] = MONEY
    status: Status = Status.REGISTERED

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, json_schema_extra={"example": {
        "shipment_id": "SHP900001", "customer_id": "C00001", "agent_id": "A004",
        "source_city": "Mumbai", "destination_city": "Pune", "shipment_date": "2026-12-08",
        "expected_date": "2026-12-10", "delivery_cost": 450.0, "distance_km": 150.0}})


class ShipmentUpdate(Strict):
    """Edit details. Status is NOT editable here - use PATCH /shipments/{id}/status."""
    customer_id: Optional[str] = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$")
    agent_id: Optional[str] = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_\-]+$")
    source_city: Optional[str] = Field(default=None, min_length=1, max_length=60)
    destination_city: Optional[str] = Field(default=None, min_length=1, max_length=60)
    shipment_date: Optional[date] = None
    expected_date: Optional[date] = None
    actual_date: Optional[date] = None
    delivery_cost: Optional[float] = MONEY
    distance_km: Optional[float] = MONEY


class StatusUpdate(Strict):
    status: Status
    actual_date: Optional[date] = Field(default=None, description="Required when status is DELIVERED")
    note: Optional[str] = Field(default=None, max_length=500)


class Shipment(BaseModel):
    shipment_id: str
    customer_id: str
    agent_id: Optional[str]
    source_city: str
    destination_city: str
    shipment_date: date
    expected_date: date
    actual_date: Optional[date]
    delivery_cost: Optional[float]
    distance_km: Optional[float]
    status: Status
    origin: str
    created_at: str
    updated_at: str
    is_delayed: bool
    risk_score: Optional[int] = None
    risk_level: Optional[str] = None
    risk_factors: Optional[str] = None


class HistoryEntry(BaseModel):
    id: int
    event_type: str
    from_status: Optional[str]
    to_status: Optional[str]
    changed_at: str
    source: str
    note: Optional[str]


class ShipmentDetail(Shipment):
    history: list[HistoryEntry]


class ShipmentPage(BaseModel):
    items: list[Shipment]
    total: int
    limit: int
    offset: int


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Optional[Any] = None


class ErrorResponse(BaseModel):
    error: ErrorBody
