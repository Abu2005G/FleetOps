#!/usr/bin/env bash
# One-command demo: generate data (if empty), run pipeline, start API + dashboard.
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
ls data/*.csv >/dev/null 2>&1 || .venv/bin/python scripts/generate_data.py
.venv/bin/python -m pipeline.runner > /dev/null && echo "pipeline: OK"
.venv/bin/uvicorn backend.main:app --port 8000 &
API_PID=$!
trap 'kill $API_PID' EXIT
API_URL=http://127.0.0.1:8000 .venv/bin/streamlit run frontend/dashboard/app.py --server.port 8501
