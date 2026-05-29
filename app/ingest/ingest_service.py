"""Orchestrate: parse one worksheet, build payload, persist via shared core."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from ..models import Unit
from ..orm_persist import persist_orm_submission
from .parser import parse_worksheet
from .payload_builder import build_submit_payload


def ingest_worksheet(db: Session, path, unit: Unit) -> dict:
    """Parse and persist a single .xlsx worksheet. Returns {action, flight_id}."""
    path = Path(path)
    parsed = parse_worksheet(path)
    if not parsed.callsign:
        raise ValueError(f"{path.name}: no callsign found")
    if parsed.flight_date is None:
        raise ValueError(f"{path.name}: could not resolve flight date")
    payload = build_submit_payload(parsed, unit.id)
    return persist_orm_submission(
        db,
        payload,
        unit,
        flight_date=parsed.flight_date,
        submitted_at=parsed.flight_date,
    )
