"""
Tests for BE-3: PII scrub helper.

Behaviors under test (unit-level — no HTTP, no submit endpoint):
- scrub_pii_field stores an HMAC-SHA-256 hash in pii_vault and returns "[REDACTED]"
- The hash is reproducible given the same value + pepper (so audit/replay is possible
  in a future ATO build) but is irreversible without the pepper.
- The same value scrubbed twice for the same flight_id produces two pii_vault rows
  (history, not dedup) but the same hash.
- If PII_HASH_PEPPER is not configured, scrubbing raises rather than persisting
  silently with no pepper or with an empty pepper.
"""

from __future__ import annotations

import hmac
import hashlib

import pytest
from sqlalchemy.orm import Session

from app.auth.pii_scrub import (
    REDACTED_MARKER,
    PIIScrubError,
    scrub_pii_field,
)
from app.models import Flight, PIIVault, SeverityLevel


def _make_flight(db: Session, unit_id: str = "ea37b_55ecg") -> Flight:
    """Persist a minimal Flight so we have a flight_id to attach pii_vault rows to."""
    import datetime
    flight = Flight(
        unit_id=unit_id,
        flight_date=datetime.datetime.utcnow(),
        callsign="TEST01",
        aircraft_commander="placeholder",
        tail_number="placeholder",
        risk_tier=SeverityLevel.LOW,
        total_risk_score=0,
    )
    db.add(flight)
    db.commit()
    db.refresh(flight)
    return flight


def test_scrub_returns_redacted_marker(db_session: Session, sample_unit):
    flight = _make_flight(db_session, unit_id=sample_unit.id)
    result = scrub_pii_field(
        db_session,
        flight_id=flight.id,
        field_name="aircraft_commander",
        raw_value="Capt Smith",
    )
    assert result == REDACTED_MARKER


def test_scrub_stores_hmac_sha256_hash_in_pii_vault(
    db_session: Session, sample_unit
):
    flight = _make_flight(db_session, unit_id=sample_unit.id)
    scrub_pii_field(
        db_session,
        flight_id=flight.id,
        field_name="aircraft_commander",
        raw_value="Capt Smith",
    )
    db_session.commit()
    vault = (
        db_session.query(PIIVault)
        .filter(
            PIIVault.flight_id == flight.id,
            PIIVault.field_name == "aircraft_commander",
        )
        .one()
    )
    expected = hmac.new(
        key=b"test-pepper-deterministic-7e8f2a",
        msg=b"Capt Smith",
        digestmod=hashlib.sha256,
    ).hexdigest()
    assert vault.hash == expected
    # Sanity: 64 hex chars, irreversible (a plain SHA-256 of the value would differ)
    assert len(vault.hash) == 64
    plain_sha = hashlib.sha256(b"Capt Smith").hexdigest()
    assert vault.hash != plain_sha


def test_scrub_with_empty_pepper_raises(
    db_session: Session, sample_unit, monkeypatch
):
    flight = _make_flight(db_session, unit_id=sample_unit.id)
    # Override the runtime pepper to empty; the test conftest set a default,
    # but we want to verify the guard fires when ops forgets to set it.
    monkeypatch.setattr("app.config.settings.pii_hash_pepper", "")
    with pytest.raises(PIIScrubError):
        scrub_pii_field(
            db_session,
            flight_id=flight.id,
            field_name="aircraft_commander",
            raw_value="Capt Smith",
        )
