# FleetOps: Logistics & Delivery Intelligence

FleetOps turns messy delivery CSVs into a validated SQLite database, analytics, rule-based risk scores, a REST API and an interactive dashboard.

```
 data/*.csv ─► PIPELINE  bronze → silver → load → gold ─┐
                  │ uses                                ▼
       backend/services/rules.py ◄── uses ── FastAPI ─► SQLite (single source of truth)
       pipeline/analytics.py     ◄── uses ──┘   ▲
       pipeline/risk_scoring.py                 │ HTTP/JSON only
                                         Streamlit dashboard
```

**The key design decision:** the business rules (`rules.py`) and the analytics (`analytics.py` and `risk_scoring.py`) each exist **once**. The pipeline and the API both import them:

- A bad CSV row and a bad API request are rejected by the same code, with the same reason code.
- The `/gold` files and the dashboard can never disagree about what "delayed" means.

## Quick start

```bash
cd FleetOps
./run.sh            # creates venv, generates sample data, runs the pipeline, starts API :8000 + dashboard :8501
```

Or step by step:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/generate_data.py          # ~600 dirty shipments into ./data (skip if you have real CSVs)
.venv/bin/python -m pipeline.runner                # bronze → silver → gold, prints a JSON run summary
.venv/bin/uvicorn backend.main:app --port 8000     # API + interactive docs at http://127.0.0.1:8000/docs
API_URL=http://127.0.0.1:8000 .venv/bin/streamlit run frontend/dashboard/app.py
.venv/bin/pytest -q                                # 123 unit + API tests
.venv/bin/python scripts/stress_test.py            # 50k-row load / race / fuzz test against a live server
```

Environment variables:
- `FLEETOPS_HOME`: base folder for data, bronze, silver, gold, logs and the DB.
- `FLEETOPS_DB`: database path.
- `FLEETOPS_AS_OF`: the "today" used for overdue and pending calculations. Defaults to the real date.
- `API_URL`: the API address the dashboard calls.

## Project structure

```
FleetOps/
├── data/                 input CSVs (any file names; the entity is detected from the header)
├── bronze/               byte-exact copies, named <sha256[:12]>_<file>.csv
├── silver/               cleaned CSVs + rejected_records.csv
├── gold/                 analytics outputs (overview, agents, cities, routes, trends, risk, ...)
├── logs/                 pipeline.log, rejected_records.log, api.log, stress_report.json
├── backend/
│   ├── main.py           FastAPI app, CORS, access log
│   ├── database.py       schema (PK/FK/CHECK constraints), connections, transactions
│   ├── models.py         Pydantic request/response contracts
│   ├── errors.py         one error envelope for every failure
│   ├── routes/           shipments, analytics, pipeline, meta
│   └── services/         rules.py (domain rules), shipments.py (use cases), data.py (analytics cache)
├── pipeline/             ingestion.py, cleaning.py, loader.py, analytics.py, risk_scoring.py, runner.py
├── frontend/dashboard/   app.py (Streamlit)
├── scripts/              generate_data.py, stress_test.py
└── tests/                test_rules, test_analytics_risk, test_pipeline, test_api
```

## Data pipeline

| Layer | What happens |
|---|---|
| **Bronze** | Every `data/*.csv` is copied byte-for-byte to `bronze/<hash>_<name>.csv`. The name is content-addressed, so a re-run never duplicates a copy, and a changed file gets its own copy. The entity (customer, agent, shipment or tracking event) is detected from the header. |
| **Silver** | Everything is read as text, so the original raw values survive into rejects. Cities and statuses are standardised through alias maps (`Bombay`→`Mumbai`, `OFD`→`OUT_FOR_DELIVERY`). Five date formats are parsed. Costs like `"₹1,250.50"` are parsed. Each row goes through `rules.normalize_shipment`, and references to customers and agents are checked. **Every dropped row becomes a reject with a reason code**, the source file and the line number. |
| **De-duplication** | Exact copies become `EXACT_DUPLICATE`. When the same ID appears with different data, the most complete row wins and ties go to the later row; the others become `CONFLICTING_DUPLICATE`. |
| **Load** | One transaction, all or nothing. Customers and agents are upserted. Each shipment carries a hash of its source row: an unchanged row is **skipped**, so re-running can never undo a status change made through the API. A changed row is applied, unless it would move a DELIVERED or CANCELLED shipment (`TERMINAL_STATUS_CHANGE`, `CANCELLED_TO_DELIVERED`). A CSV row whose ID collides with an API-created shipment is rejected (`ID_CONFLICT`). |
| **History** | Tracking events become `shipment_history` rows (`INSERT OR IGNORE` on a natural key). Shipments with no events get a `CREATED` row. Events for shipments rejected in the same run are held back (`PARENT_SHIPMENT_REJECTED`). |
| **Gold** | `analytics.py` and `risk_scoring.py` run over the database and write 10 CSVs to `/gold`. |

**Re-runnable:** running the pipeline twice gives 0 inserted, 0 updated, 0 new rejects and 0 new history rows. The tests and the stress test both assert this.

Each run is recorded in `pipeline_runs`, with the full JSON summary, and logged to `logs/pipeline.log`. Every reject is logged to `logs/rejected_records.log`.

## Database

| Table | Notes |
|---|---|
| `customers` | Primary key `customer_id` |
| `delivery_agents` | Primary key `agent_id`; `active` flag |
| `shipments` | Primary key `shipment_id`; foreign keys to customers and agents. CHECK constraints: cost ≥ 0, distance ≥ 0, valid status, `expected ≥ shipment`, `actual ≥ shipment`, DELIVERED ⇒ actual_date. Also stores `origin` (csv/api) and `source_row_hash`. |
| `shipment_history` | One row per creation, status change or field update. Columns include `source` (api/pipeline/tracking_events) and `note`. |
| `rejected_records` | The raw row as JSON, `reason_code`, `reason_detail`, file and line number. Unique on (file_hash, row, reason), so re-runs never duplicate rejects. |
| `pipeline_runs`, `ingested_files` | Audit trail of runs and files |

The constraints in the DB mirror `rules.py`. They're a backstop: even a bug in the application code can't write a negative cost or a DELIVERED shipment without a date.

## Business rules

| # | Rule | Where it's enforced | Error code |
|---|---|---|---|
| 1 | DELIVERED requires `actual_date` | rules.py + DB CHECK | `DELIVERED_WITHOUT_DATE` |
| 2 | CANCELLED can't become DELIVERED | transition map (terminal) | `CANCELLED_TO_DELIVERED` |
| 3 | Unique shipment ID | primary key + checked inside a locked transaction | `DUPLICATE_SHIPMENT_ID` (409) |
| 4 | `actual_date` ≥ `shipment_date` | rules.py + DB CHECK | `ACTUAL_BEFORE_SHIPMENT` |
| 5 | Delivered after the expected date counts as **delayed** | derived at query time, never stored | n/a |
| 6 | Cost and distance can't be negative | rules.py + DB CHECK | `NEGATIVE_COST` / `NEGATIVE_DISTANCE` |

Allowed status transitions:
- `REGISTERED → PICKED_UP | CANCELLED`
- `PICKED_UP → IN_TRANSIT | FAILED | CANCELLED`
- `IN_TRANSIT → OUT_FOR_DELIVERY | FAILED | CANCELLED`
- `OUT_FOR_DELIVERY → DELIVERED | FAILED | CANCELLED`
- `FAILED → OUT_FOR_DELIVERY` (a re-attempt) `| CANCELLED`

DELIVERED and CANCELLED are terminal.

### Decisions and assumptions (where the brief is ambiguous)

- **`distance_km`** isn't listed in the shipment fields, but rule 6 and the risk rules need it, so it's added.
- **Delayed vs overdue.** "Delayed shipments" means delivered after the expected date, as rule 5 says. Separately, **overdue** means still open and past the expected date. That's what the "already delayed" (+40) risk rule uses; otherwise it could never fire on the shipments that matter.
- **"Pending > 3 days"** means an open shipment where `as_of − shipment_date > 3` days.
- **Agent failure rate** = FAILED ÷ (DELIVERED + FAILED). An agent needs at least **5 completed jobs** to be ranked or flagged, so one failure out of one job doesn't flag a new agent.
- **Agent score** = 0.6 × success rate + 0.4 × on-time rate.
- **Success rate.** `delivery_success_rate` is delivered ÷ all shipments, exactly as specified. `completion_success_rate` (delivered ÷ finished shipments) is also reported, because in-flight shipments drag the first one down.
- **Missing cost** is kept as null and excluded from cost averages. Values are never invented.
- **`actual_date`** is only allowed on DELIVERED shipments and can't be in the future. An agent must be assigned once a shipment is picked up.
- **Cities** must be one of 10 known cities or an alias of one. An unknown city is rejected rather than guessed.

## Risk scoring (rule-based, no ML)

Only **open** shipments are scored: delivered and cancelled shipments carry no delivery risk.

| Condition | Points |
|---|---|
| Past the expected date and still open | +40 |
| Distance > 500 km | +20 |
| Agent failure rate > 15% | +20 |
| Cost above the fleet average | +10 |
| Pending more than 3 days | +10 |

The score is capped at 100. **0–20 Low, 21–50 Medium, 51–100 High.**

Risk is computed over the whole fleet and *then* filtered, so a shipment's score doesn't change when you change the dashboard filters.

## API

Interactive docs are at `/docs`. Every error has the same shape: `{"error": {"code", "message", "details"}}`.

Status codes: `404` not found · `409` duplicate or pipeline busy · `422` validation or business rule · `503` DB busy · `500` unexpected (logged).

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/shipments` | Create a shipment. ID is optional; the city is normalised. |
| GET | `/shipments` | List with filters, `q`, `risk_level`, `delayed_only`, `sort`, `limit`/`offset` |
| GET | `/shipments/{id}` | Detail, including risk score and history |
| PUT | `/shipments/{id}` | Update details. Status isn't editable here, so every status change goes through the transition rules. |
| PATCH | `/shipments/{id}/status` | Change status: `{status, actual_date?, note?}` |
| GET | `/shipments/{id}/history` | Shipment history |
| GET | `/analytics/overview` | Dashboard KPIs |
| GET | `/analytics/agents` | Rankings, top performers, agents with high failure rates |
| GET | `/analytics/risk` | Risk counts, rules, scored shipments (`?level=HIGH`) |
| GET | `/analytics/cities` · `/routes` · `/trends` · `/status-distribution` · `/cost-efficiency` · `/alerts` | Dashboard panels |
| POST | `/pipeline/run` | Run the pipeline (409 if a run is already in progress) |
| GET | `/pipeline/runs` · `/pipeline/runs/{id}` · `/pipeline/rejects` | Audit trail |
| GET | `/meta` · `/agents` · `/customers` · `/health` | Reference data |

Every list and analytics endpoint takes the same filters: `date_from`, `date_to`, and repeatable `source_city`, `destination_city`, `agent_id` and `status`.

## Dashboard

There are 5 tabs, with the filters in one row above them:
- **Overview:** KPIs, daily trend, status distribution.
- **Analytics:** most-delayed cities, agent ranking (agents with high failure rates in red), city table, top routes, cost per km by distance band.
- **Risk monitoring:** High/Medium/Low counts, high-risk list, overdue alerts, failed-delivery report.
- **Shipments:** search, detail with history, status change limited to the allowed transitions, edit, register, paged list.
- **Data pipeline:** run button, rejects by reason, run history, rejected rows.

The dashboard only talks to the API.

## Testing

- `pytest`: **123 tests.**
  - Rules: every business rule, transitions, normalisers.
  - Analytics and risk: every metric, and the score boundaries 20/21/50/51.
  - Pipeline: idempotency, dedup, rejects, standardisation, terminal protection, rollback on failure, empty and unrecognised files.
  - API: every endpoint, every error code, malformed JSON, pagination, filters.
- `scripts/stress_test.py` runs against a **live** server on a 50,000-shipment dataset in a temp folder. Your data isn't touched. It covers:
  - scale and re-run idempotency
  - read latency under 16 threads
  - 25 concurrent status updates
  - 25 concurrent creates with the same ID
  - 3 concurrent pipeline runs
  - writes during a pipeline run
  - 400 fuzzed requests
  - SQL injection and hostile IDs
  - a full DB integrity audit afterwards

  See [Stress test results](#stress-test-results).

## Stress test results

Run on a laptop: 50,000 generated shipments, which is 293,262 input rows including tracking events and injected defects. **26/26 checks passed.**

| Check | Result |
|---|---|
| Pipeline, first run / re-run | 7.9 s / 7.3 s. The re-run inserted 0, updated 0 and added 0 rejects and 0 history rows. |
| Row accounting | 51,501 shipment rows = 45,246 loaded + 6,255 rejected. Nothing was silently lost. |
| 600 mixed analytics GETs, 16 threads | All 200. p95 836 ms, 31 req/s. |
| 25 concurrent `DELIVERED` on one shipment | Exactly 1 × 200 and 24 × 422; exactly one history row |
| 25 concurrent creates with the same ID | Exactly 1 × 201 and 24 × 409 |
| 3 concurrent pipeline runs | 1 ran, 2 got `409 PIPELINE_BUSY` |
| 150 creates + status changes during a pipeline run | All succeeded; zero 5xx |
| 400 fuzzed payloads (garbage bytes, 100 KB strings, NaN/Inf, nested objects, SQL fragments) | Zero 5xx; every error uses the envelope |
| Hostile path IDs / SQL injection in query params | 404 / no effect |
| Audit afterwards | `integrity_check` ok, 0 foreign-key violations, 0 violations of rules 1/3/4/6, every shipment has history, status matches the latest history row |

**Bugs the stress test found and fixed** (unit tests couldn't catch them, because `TestClient` is single-threaded):

1. **585 of 600 concurrent reads returned 500.** FastAPI opens the per-request SQLite connection on one threadpool thread and may run the endpoint on another. SQLite's `check_same_thread` refused that. Fixed in `database.py`.
2. **The server hung at 50k rows during mixed writes.** Every write invalidated the analytics cache. Each write's response then rebuilt analytics over the whole table to attach one risk score, with 12 threads rebuilding at once. Fixed in two ways:
   - The cache rebuild is now *single-flight*: one thread rebuilds and the others wait for it.
   - A single shipment's risk is scored against the cached fleet context, so a write never triggers a full rebuild.
3. **`/analytics/agents` was the slowest endpoint** (p50 1.2 s) because of per-group Python lambdas. Vectorising them cut it to 0.8 s.

The latest run's report is written to `logs/stress_report.json`.

## Known limitations / next steps

- **SQLite allows one writer at a time.** Writes are serialised with `BEGIN IMMEDIATE`, which is correct and was stress-tested, but write throughput is capped. Postgres would be the next step.
- **The pipeline lock only works within one process.** Run the API with a single worker, or move the lock into the database.
- **Analytics are recomputed in memory** (pandas) whenever the data changes, and cached between changes. That's fine up to around 100k shipments. Beyond that, precomputed aggregate tables would be needed.
- **No authentication.** Out of scope for the brief.
