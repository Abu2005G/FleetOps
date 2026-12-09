from datetime import date

import pytest

from backend.services.rules import (RuleViolation, TRANSITIONS, check_transition, is_delayed, normalize_city,
                                    normalize_shipment, normalize_status, parse_date, parse_number)


def base(**kw):
    r = {"shipment_id": "S1", "customer_id": "C1", "agent_id": "A1", "source_city": "Mumbai",
         "destination_city": "Pune", "shipment_date": "2026-11-01", "expected_date": "2026-11-03",
         "actual_date": "", "delivery_cost": "100", "distance_km": "150", "status": "IN_TRANSIT"}
    r.update(kw)
    return r


def code_of(**kw):
    with pytest.raises(RuleViolation) as e:
        normalize_shipment(base(**kw))
    return e.value.code


def test_valid_record_normalises():
    rec = normalize_shipment(base(source_city=" bombay ", status="in transit", delivery_cost="₹1,250.50"))
    assert rec["source_city"] == "Mumbai" and rec["status"] == "IN_TRANSIT" and rec["delivery_cost"] == 1250.5


@pytest.mark.parametrize("field", ["shipment_id", "customer_id", "source_city", "destination_city",
                                   "shipment_date", "expected_date", "status"])
def test_mandatory_fields(field):
    assert code_of(**{field: ""}) == "MISSING_FIELD"


def test_rule1_delivered_needs_actual_date():
    assert code_of(status="DELIVERED", actual_date="") == "DELIVERED_WITHOUT_DATE"


def test_rule2_cancelled_cannot_be_delivered():
    with pytest.raises(RuleViolation) as e:
        check_transition("CANCELLED", "DELIVERED")
    assert e.value.code == "CANCELLED_TO_DELIVERED"


def test_rule4_actual_before_shipment():
    assert code_of(status="DELIVERED", actual_date="2026-10-31") == "ACTUAL_BEFORE_SHIPMENT"


def test_actual_on_shipment_day_is_ok():
    assert normalize_shipment(base(status="DELIVERED", actual_date="2026-11-01"))["actual_date"] == date(2026, 11, 1)


def test_rule5_delayed_classification():
    asof = date(2026, 12, 9)
    assert is_delayed("DELIVERED", date(2026, 11, 3), date(2026, 11, 4), asof)
    assert not is_delayed("DELIVERED", date(2026, 11, 3), date(2026, 11, 3), asof)
    assert is_delayed("IN_TRANSIT", date(2026, 12, 8), None, asof)        # open and overdue
    assert not is_delayed("IN_TRANSIT", date(2026, 12, 9), None, asof)    # due today: not yet late
    assert not is_delayed("CANCELLED", date(2026, 11, 3), None, asof)


@pytest.mark.parametrize("field,code", [("delivery_cost", "NEGATIVE_COST"), ("distance_km", "NEGATIVE_DISTANCE")])
def test_rule6_no_negatives(field, code):
    assert code_of(**{field: "-0.01"}) == code


def test_zero_cost_allowed():
    assert normalize_shipment(base(delivery_cost="0"))["delivery_cost"] == 0


@pytest.mark.parametrize("v", ["abc", "nan", "inf", "1.2.3"])
def test_non_numeric_cost(v):
    assert code_of(delivery_cost=v) == "INVALID_COST"


@pytest.mark.parametrize("v", ["2026-13-45", "2026-02-30", "yesterday", "N/A"])
def test_invalid_dates(v):
    assert code_of(shipment_date=v) == "INVALID_DATE"


@pytest.mark.parametrize("v,expected", [("2026-11-07", date(2026, 11, 7)), ("07/11/2026", date(2026, 11, 7)),
                                        ("2026/11/07", date(2026, 11, 7)), ("07-Nov-2026", date(2026, 11, 7))])
def test_date_formats(v, expected):
    assert parse_date(v) == expected


def test_expected_before_shipment():
    assert code_of(expected_date="2026-10-01") == "EXPECTED_BEFORE_SHIPMENT"


def test_actual_date_only_when_delivered():
    assert code_of(status="IN_TRANSIT", actual_date="2026-11-02") == "ACTUAL_DATE_NOT_DELIVERED"


def test_agent_required_after_pickup():
    assert code_of(agent_id="", status="PICKED_UP") == "MISSING_AGENT"
    assert normalize_shipment(base(agent_id="", status="REGISTERED"))["agent_id"] is None


def test_unknown_city_and_status():
    assert code_of(source_city="Atlantis") == "UNKNOWN_CITY"
    assert code_of(status="LOST") == "INVALID_STATUS"


def test_bad_id_rejected():
    assert code_of(shipment_id="S 1; DROP TABLE") == "INVALID_ID"


@pytest.mark.parametrize("v,exp", [("bengaluru", "Bangalore"), ("  NEW   DELHI ", "Delhi"), ("Calcutta", "Kolkata")])
def test_city_aliases(v, exp):
    assert normalize_city(v) == exp


@pytest.mark.parametrize("v,exp", [("OFD", "OUT_FOR_DELIVERY"), ("picked-up", "PICKED_UP"), ("Canceled", "CANCELLED"),
                                   ("dlvd", "DELIVERED")])
def test_status_aliases(v, exp):
    assert normalize_status(v) == exp


def test_transition_matrix_is_closed():
    for frm, tos in TRANSITIONS.items():
        for to in tos:
            check_transition(frm, to)  # every listed transition is legal
    for terminal in ("DELIVERED", "CANCELLED"):
        assert TRANSITIONS[terminal] == set()


@pytest.mark.parametrize("frm,to", [("REGISTERED", "DELIVERED"), ("DELIVERED", "FAILED"), ("IN_TRANSIT", "REGISTERED"),
                                    ("IN_TRANSIT", "IN_TRANSIT")])
def test_illegal_transitions(frm, to):
    with pytest.raises(RuleViolation) as e:
        check_transition(frm, to)
    assert e.value.code == "INVALID_TRANSITION"


def test_parse_number_rejects_inf():
    with pytest.raises(RuleViolation):
        parse_number("inf", "cost")
