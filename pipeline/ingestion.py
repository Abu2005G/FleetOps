"""Bronze layer: copy every input CSV byte-for-byte into /bronze, content-addressed.

The bronze filename embeds the SHA-256 of the content, so re-running never creates a
second copy of the same file, while a changed file with the same name gets its own copy.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("fleetops.pipeline")

# Entity detection by header, so file names don't matter.
SIGNATURES = [
    ("event", {"shipment_id", "status", "event_time"}),
    ("shipment", {"shipment_id", "source_city", "destination_city"}),
    ("agent", {"agent_id", "name"}),
    ("customer", {"customer_id", "name"}),
]


@dataclass
class SourceFile:
    name: str
    source_path: Path
    bronze_path: Path
    file_hash: str
    entity: str | None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_entity(path: Path) -> str | None:
    with path.open("r", encoding="utf-8-sig", errors="replace") as f:
        header = {c.strip().lower() for c in f.readline().split(",")}
    for entity, required in SIGNATURES:
        if required <= header:
            return entity
    return None


def ingest(data_dir: Path, bronze_dir: Path) -> list[SourceFile]:
    bronze_dir.mkdir(parents=True, exist_ok=True)
    files: list[SourceFile] = []
    for src in sorted(data_dir.glob("*.csv")):
        digest = sha256(src)
        dest = bronze_dir / f"{digest[:12]}_{src.name}"
        if not dest.exists():
            shutil.copy2(src, dest)  # exact copy, metadata preserved
            log.info("bronze: copied %s -> %s", src.name, dest.name)
        entity = detect_entity(dest)
        if entity is None:
            log.warning("bronze: %s has an unrecognised header; skipped", src.name)
        files.append(SourceFile(src.name, src, dest, digest, entity))
    if not files:
        log.warning("bronze: no CSV files found in %s", data_dir)
    return files
