import pytest

NEW = {"shipment_id": "N1", "customer_id": "C1", "agent_id": "A1", "source_city": "bombay",
       "destination_city": "Pune", "shipment_date": "2026-12-08", "expected_date": "2026-12-10",
       "delivery_cost": 450, "distance_km": 150}


def err(r):
    return r.json()["error"]["code"]


def test_create_and_get(client):
    r = client.post("/shipments", json=NEW)
    assert r.status_code == 201
    body = r.json()
    assert body["source_city"] == "Mumbai" and body["status"] == "REGISTERED" and body["origin"] == "api"
    assert body["history"][0]["event_type"] == "CREATED"
    assert client.get("/shipments/N1").json()["shipment_id"] == "N1"


def test_create_generates_id(client):
    r = client.post("/shipments", json={**NEW, "shipment_id": None})
    assert r.status_code == 201 and r.json()["shipment_id"].startswith("SHP-")


def test_duplicate_id_409(client):
    assert client.post("/shipments", json={**NEW, "shipment_id": "S01"}).status_code == 409
    assert err(client.post("/shipments", json={**NEW, "shipment_id": "S01"})) == "DUPLICATE_SHIPMENT_ID"


@pytest.mark.parametrize("patch,code", [
    ({"delivery_cost": -1}, "NEGATIVE_COST"),
    ({"distance_km": -1}, "NEGATIVE_DISTANCE"),
    ({"customer_id": "NOPE"}, "UNKNOWN_CUSTOMER"),
    ({"agent_id": "NOPE"}, "UNKNOWN_AGENT"),
    ({"source_city": "Atlantis"}, "UNKNOWN_CITY"),
    ({"expected_date": "2026-12-01"}, "EXPECTED_BEFORE_SHIPMENT"),
    ({"status": "DELIVERED"}, "DELIVERED_WITHOUT_DATE"),
    ({"status": "DELIVERED", "actual_date": "2026-12-01"}, "ACTUAL_BEFORE_SHIPMENT"),
    ({"shipment_date": "2026-02-30"}, "VALIDATION_ERROR"),
    ({"shipment_id": "bad id!"}, "VALIDATION_ERROR"),
    ({"delivery_cost": "lots"}, "VALIDATION_ERROR"),
    ({"unexpected": 1}, "VALIDATION_ERROR"),
    ({"customer_id": "x" * 41}, "VALIDATION_ERROR"),
])
def test_create_validation(client, patch, code):
    r = client.post("/shipments", json={**NEW, **patch})
    assert r.status_code in (409, 422) and err(r) == code


def test_missing_fields(client):
    r = client.post("/shipments", json={"shipment_id": "X"})
    assert r.status_code == 422 and len(r.json()["error"]["details"]) == 5


def test_malformed_json(client):
    r = client.post("/shipments", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 422 and err(r) == "VALIDATION_ERROR"


def test_not_found(client):
    assert client.get("/shipments/NOPE").status_code == 404
    assert err(client.patch("/shipments/NOPE/status", json={"status": "PICKED_UP"})) == "SHIPMENT_NOT_FOUND"
    assert err(client.put("/shipments/NOPE", json={"delivery_cost": 1})) == "SHIPMENT_NOT_FOUND"


def test_full_lifecycle_and_history(client):
    client.post("/shipments", json=NEW)
    for s in ("PICKED_UP", "IN_TRANSIT", "OUT_FOR_DELIVERY"):
        assert client.patch("/shipments/N1/status", json={"status": s}).status_code == 200
    r = client.patch("/shipments/N1/status", json={"status": "DELIVERED", "actual_date": "2026-12-09", "note": "ok"})
    assert r.status_code == 200 and r.json()["actual_date"] == "2026-12-09"
    h = client.get("/shipments/N1/history").json()
    assert [x["to_status"] for x in h] == ["REGISTERED", "PICKED_UP", "IN_TRANSIT", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert h[-1]["from_status"] == "OUT_FOR_DELIVERY" and h[-1]["note"] == "ok"


def test_status_rules(client):
    client.post("/shipments", json=NEW)
    assert err(client.patch("/shipments/N1/status", json={"status": "DELIVERED", "actual_date": "2026-12-09"})) \
        == "INVALID_TRANSITION"
    assert err(client.patch("/shipments/N1/status", json={"status": "REGISTERED"})) == "INVALID_TRANSITION"
    assert err(client.patch("/shipments/N1/status", json={"status": "PICKED_UP", "actual_date": "2026-12-09"})) \
        == "ACTUAL_DATE_NOT_DELIVERED"
    assert err(client.patch("/shipments/N1/status", json={"status": "TELEPORTED"})) == "VALIDATION_ERROR"
    for s in ("PICKED_UP", "IN_TRANSIT", "OUT_FOR_DELIVERY"):
        client.patch("/shipments/N1/status", json={"status": s})
    assert err(client.patch("/shipments/N1/status", json={"status": "DELIVERED"})) == "DELIVERED_WITHOUT_DATE"
    assert err(client.patch("/shipments/N1/status", json={"status": "DELIVERED", "actual_date": "2099-01-01"})) \
        == "ACTUAL_DATE_IN_FUTURE"
    # failed attempts don't change state or write history
    assert len(client.get("/shipments/N1/history").json()) == 4


def test_cancelled_cannot_be_delivered(client):
    client.post("/shipments", json=NEW)
    client.patch("/shipments/N1/status", json={"status": "CANCELLED"})
    assert err(client.patch("/shipments/N1/status", json={"status": "DELIVERED", "actual_date": "2026-12-09"})) \
        == "CANCELLED_TO_DELIVERED"


def test_failed_can_be_reattempted(client):
    r = client.patch("/shipments/S09/status", json={"status": "OUT_FOR_DELIVERY"})
    assert r.status_code == 200
    assert client.patch("/shipments/S09/status", json={"status": "DELIVERED", "actual_date": "2026-12-09"}).status_code == 200


def test_put_update(client):
    r = client.put("/shipments/S12", json={"delivery_cost": 250, "destination_city": "chennai"})
    assert r.status_code == 200 and r.json()["delivery_cost"] == 250 and r.json()["destination_city"] == "Chennai"
    assert r.json()["history"][-1]["event_type"] == "UPDATE"
    assert err(client.put("/shipments/S12", json={"status": "DELIVERED"})) == "VALIDATION_ERROR"
    assert err(client.put("/shipments/S12", json={"shipment_date": "2026-12-20"})) == "EXPECTED_BEFORE_SHIPMENT"
    assert err(client.put("/shipments/S12", json={"source_city": None})) == "MISSING_FIELD"
    # actual_date on a non-delivered shipment is refused
    assert err(client.put("/shipments/S12", json={"actual_date": "2026-12-09"})) == "ACTUAL_DATE_NOT_DELIVERED"


def test_put_noop_writes_no_history(client):
    n = len(client.get("/shipments/S12/history").json())
    client.put("/shipments/S12", json={"delivery_cost": 200})
    assert len(client.get("/shipments/S12/history").json()) == n


def test_list_filters_and_pagination(client):
    r = client.get("/shipments", params={"limit": 5, "offset": 0, "sort": "shipment_id"})
    body = r.json()
    assert body["total"] == 13 and len(body["items"]) == 5 and body["items"][0]["shipment_id"] == "S01"
    assert client.get("/shipments", params={"agent_id": "A2"}).json()["total"] == 6
    assert client.get("/shipments", params=[("status", "FAILED"), ("status", "CANCELLED")]).json()["total"] == 3
    assert client.get("/shipments", params={"q": "s1"}).json()["total"] == 4
    assert client.get("/shipments", params={"source_city": "bombay"}).json()["total"] == 6
    assert client.get("/shipments", params={"limit": 1000}).status_code == 422
    assert client.get("/shipments", params={"offset": 999}).json()["items"] == []


def test_filter_errors(client):
    assert err(client.get("/analytics/overview", params={"date_from": "2026-12-01", "date_to": "2026-11-01"})) \
        == "INVALID_DATE_RANGE"
    assert err(client.get("/analytics/overview", params={"source_city": "Atlantis"})) == "UNKNOWN_CITY"
    assert err(client.get("/analytics/overview", params={"status": "LOST"})) == "VALIDATION_ERROR"


def test_analytics_overview(client):
    ov = client.get("/analytics/overview").json()
    assert ov["total_shipments"] == 13 and ov["successful_deliveries"] == 8
    assert ov["delayed_shipments"] == 1 and ov["failed_deliveries"] == 2
    f = client.get("/analytics/overview", params={"agent_id": "A1"}).json()
    assert f["total_shipments"] == 7


def test_analytics_overview_updates_after_write(client):
    before = client.get("/analytics/overview").json()["total_shipments"]
    client.post("/shipments", json=NEW)
    assert client.get("/analytics/overview").json()["total_shipments"] == before + 1


def test_analytics_agents(client):
    a = client.get("/analytics/agents").json()
    assert [x["agent_id"] for x in a["high_failure_agents"]] == ["A2"]
    assert a["top_performers"][0]["agent_id"] == "A1"


def test_analytics_risk(client):
    r = client.get("/analytics/risk").json()
    ids = {s["shipment_id"]: s for s in r["shipments"]}
    assert ids["S11"]["risk_level"] == "HIGH" and ids["S11"]["risk_score"] == 100
    assert r["counts"]["HIGH"] >= 1 and sum(r["counts"].values()) == r["scored_open_shipments"]
    assert all(s["risk_level"] == "HIGH" for s in client.get("/analytics/risk", params={"level": "HIGH"}).json()["shipments"])


@pytest.mark.parametrize("path", ["/analytics/cities", "/analytics/routes", "/analytics/trends",
                                  "/analytics/status-distribution", "/analytics/cost-efficiency", "/analytics/alerts",
                                  "/meta", "/agents", "/customers", "/pipeline/runs", "/pipeline/rejects", "/health"])
def test_read_endpoints(client, path):
    assert client.get(path).status_code == 200


def test_analytics_on_empty_filter_result(client):
    p = {"date_from": "2030-01-01"}
    for path in ("/analytics/overview", "/analytics/agents", "/analytics/risk", "/analytics/cities", "/analytics/routes",
                 "/analytics/trends", "/analytics/status-distribution", "/analytics/cost-efficiency", "/analytics/alerts",
                 "/shipments"):
        assert client.get(path, params=p).status_code == 200, path


def test_pipeline_endpoint_idempotent(client):
    r1 = client.post("/pipeline/run").json()
    assert r1["shipments"]["inserted"] == 0 and r1["rejected_new"] == 0
    assert client.get(f"/pipeline/runs/{r1['run_id']}").json()["status"] == "SUCCESS"
    rej = client.get("/pipeline/rejects", params={"reason": "NEGATIVE_COST"}).json()
    assert rej["total"] == 1 and rej["items"][0]["raw_data"]["shipment_id"] == "B03"


def test_pipeline_rejects_csv_row_colliding_with_api_id(client, env):
    client.post("/shipments", json={**NEW, "shipment_id": "S99"})
    with open(env / "data" / "shipments.csv", "a") as f:
        f.write("S99,C1,Mumbai,Pune,A1,2026-11-01,2026-11-03,,10,10,REGISTERED\n")
    s = client.post("/pipeline/run").json()
    assert s["rejects_by_reason"].get("ID_CONFLICT") == 1
    assert client.get("/shipments/S99").json()["origin"] == "api"


def test_unknown_route_uses_envelope(client):
    r = client.get("/nope")
    assert r.status_code == 404 and err(r) == "NOT_FOUND"
