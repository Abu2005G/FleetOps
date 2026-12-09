"""Central configuration. Read from environment on every call so tests can redirect paths."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    home: Path
    data_dir: Path
    bronze_dir: Path
    silver_dir: Path
    gold_dir: Path
    log_dir: Path
    db_path: Path
    as_of: date  # reference "today" for overdue / pending calculations


def settings() -> Settings:
    home = Path(os.environ.get("FLEETOPS_HOME", BASE_DIR))
    as_of_raw = os.environ.get("FLEETOPS_AS_OF")
    as_of = date.fromisoformat(as_of_raw) if as_of_raw else date.today()
    return Settings(
        home=home,
        data_dir=Path(os.environ.get("FLEETOPS_DATA_DIR", home / "data")),
        bronze_dir=home / "bronze",
        silver_dir=home / "silver",
        gold_dir=home / "gold",
        log_dir=home / "logs",
        db_path=Path(os.environ.get("FLEETOPS_DB", home / "fleetops.db")),
        as_of=as_of,
    )
