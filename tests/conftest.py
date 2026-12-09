import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

AS_OF = "2026-12-09"

CUSTOMERS = """customer_id,name,city,phone,email
C1,Asha Rao,Mumbai,,a@example.com
C2,Ben Iyer,Pune,,b@example.com
C2,Ben Iyer,Pune,,b@example.com
,No Id,Pune,,
"""
AGENTS = """agent_id,name,base_city,vehicle_type,active
A1,Good Agent,Mumbai,Van,true
A2,Bad Agent,Delhi,Truck,true
"""
# 5 good deliveries for A1 (one late), A2: 3 delivered + 2 failed (40% failure), plus open & dirty rows.
SHIPMENTS = """shipment_id,customer_id,source_city,destination_city,agent_id,shipment_date,expected_date,actual_date,delivery_cost,distance_km,status
S01,C1,Mumbai,Pune,A1,2026-11-01,2026-11-03,2026-11-03,300,150,DELIVERED
S02,C1,bombay,Pune,A1,2026-11-02,2026-11-04,2026-11-06,320,150,delivered
S03,C2,Mumbai,Delhi,A1,2026-11-03,2026-11-07,07/11/2026,1500,1400,DELIVERED
S04,C2,Pune,Mumbai,A1,2026-11-04,2026-11-06,2026-11-05,"₹1,000.50",150,Delivered
S05,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,2026-11-07,310,150,DELIVERED
S06,C1,Delhi,Jaipur,A2,2026-11-01,2026-11-03,2026-11-03,500,300,DELIVERED
S07,C1,Delhi,Jaipur,A2,2026-11-02,2026-11-04,2026-11-04,500,300,DELIVERED
S08,C1,Delhi,Jaipur,A2,2026-11-03,2026-11-05,2026-11-05,500,300,DELIVERED
S09,C1,Delhi,Jaipur,A2,2026-11-04,2026-11-06,,500,300,failed
S10,C1,Delhi,Jaipur,A2,2026-11-05,2026-11-07,,500,300,FAILED
S11,C2,Delhi,Chennai,A2,2026-11-20,2026-11-25,,2500,2200,In Transit
S12,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,,200,150,PICKED_UP
S13,C2,Mumbai,Pune,A1,2026-12-08,2026-12-10,,200,150,CANCELLED
S01,C1,Mumbai,Pune,A1,2026-11-01,2026-11-03,2026-11-03,300,150,DELIVERED
S05,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,2026-11-07,999,150,DELIVERED
B01,C1,Mumbai,Pune,A1,2026-11-01,2026-11-03,,300,150,DELIVERED
B02,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,2026-11-01,300,150,DELIVERED
B03,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,,-10,150,REGISTERED
B04,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,,10,-150,REGISTERED
B05,C1,Atlantis,Pune,A1,2026-11-05,2026-11-07,,10,150,REGISTERED
B06,C1,Mumbai,Pune,A1,2026-13-45,2026-11-07,,10,150,REGISTERED
B07,C9,Mumbai,Pune,A1,2026-11-05,2026-11-07,,10,150,REGISTERED
B08,C1,Mumbai,Pune,A9,2026-11-05,2026-11-07,,10,150,REGISTERED
B09,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,,abc,150,REGISTERED
B10,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,,10,150,LOST
,C1,Mumbai,Pune,A1,2026-11-05,2026-11-07,,10,150,REGISTERED
"""
EVENTS = """shipment_id,status,event_time,location
S11,REGISTERED,2026-11-20 08:00:00,Delhi
S11,PICKED_UP,2026-11-20 10:00:00,Delhi
S11,IN_TRANSIT,2026-11-21 09:00:00,Delhi
S11,IN_TRANSIT,2026-11-21 09:00:00,Delhi
B01,REGISTERED,2026-11-01 08:00:00,Mumbai
ZZZ,REGISTERED,2026-11-01 08:00:00,Mumbai
S12,TELEPORTED,2026-12-08 08:00:00,Mumbai
"""


def write_fixture_data(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "customers.csv").write_text(CUSTOMERS)
    (data_dir / "delivery_agents.csv").write_text(AGENTS)
    (data_dir / "shipments.csv").write_text(SHIPMENTS)
    (data_dir / "tracking_events.csv").write_text(EVENTS)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEETOPS_HOME", str(tmp_path))
    monkeypatch.setenv("FLEETOPS_AS_OF", AS_OF)
    monkeypatch.delenv("FLEETOPS_DB", raising=False)
    monkeypatch.delenv("FLEETOPS_DATA_DIR", raising=False)
    write_fixture_data(tmp_path / "data")
    from backend.services import data
    data.invalidate()
    return tmp_path


@pytest.fixture
def loaded(env):
    from pipeline.runner import run_pipeline
    return run_pipeline()


@pytest.fixture
def client(loaded):
    from fastapi.testclient import TestClient
    from backend.main import app
    with TestClient(app) as c:
        yield c
