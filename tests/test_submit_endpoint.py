"""
Tests for BE-2: /api/v1/orm/submit ingest-key auth and unit_id stamping.

Behaviors under test:
- Missing/invalid/revoked ingest keys are rejected with 401.
- A mismatch between client-supplied unitData.unitId and the key's Unit
  is tolerated (the key wins) but logged as a warning, AND the persisted
  Flight's unit_id is the key's Unit, not the client-supplied one.

Tests are async because httpx.ASGITransport only exposes handle_async_request;
the sync TestClient path is broken with httpx>=0.28.
"""

from __future__ import annotations

import logging

import pytest
from sqlalchemy.orm import Session

from app.auth.ingest_key import mint_ingest_key
from app.models import CrewMember, Flight, PIIVault, Unit


def _valid_submit_payload(payload_unit_id: str = "ea37b_55ecg") -> dict:
    """Minimal payload accepted by submit_orm()."""
    return {
        "flightData": {
            "flightDate": "2026-05-24T12:00:00",
            "callsign": "TEST01",
            "aircraftCommander": "Capt Test",
            "tailNumber": "12345",
            "aircraftType": "EA-37B",
            "missionType": "Training",
        },
        "unitData": {
            "unitId": payload_unit_id,
            "unitName": "Test Unit",
            "worksheetVersion": "1.0",
        },
        "riskData": {"totalScore": 5, "riskTier": "low", "hazards": []},
        "approvalData": {
            "isBriefed": True,
            "isApproved": True,
            "submissionDate": "2026-05-24T13:00:00",
        },
        "crewData": {"crewCount": 1, "crewMembers": []},
    }


@pytest.mark.asyncio
async def test_submit_without_authorization_returns_401(client, sample_unit):
    response = await client.post("/api/v1/orm/submit", json=_valid_submit_payload())
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_submit_with_invalid_bearer_returns_401(client, sample_unit):
    response = await client.post(
        "/api/v1/orm/submit",
        json=_valid_submit_payload(),
        headers={"Authorization": "Bearer iuk_live_definitely_not_a_real_key_xx"},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_submit_with_revoked_key_returns_401(
    client, db_session: Session, sample_unit: Unit
):
    record, cleartext = mint_ingest_key(db_session, sample_unit.id)
    record.is_active = False
    db_session.commit()
    response = await client.post(
        "/api/v1/orm/submit",
        json=_valid_submit_payload(payload_unit_id=sample_unit.id),
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_submit_redacts_aircraft_commander(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    payload = _valid_submit_payload(payload_unit_id=sample_unit.id)
    payload["flightData"]["aircraftCommander"] = "Capt PII-Sensitive Name"
    response = await client.post(
        "/api/v1/orm/submit",
        json=payload,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    assert flight.aircraft_commander == "[REDACTED]"
    assert flight.is_pii_scrubbed is True
    # The raw value should be retrievable via pii_vault (as a hash), not the flights row.
    assert (
        db_session.query(PIIVault)
        .filter(
            PIIVault.flight_id == flight.id,
            PIIVault.field_name == "aircraft_commander",
        )
        .count()
        == 1
    )


@pytest.mark.asyncio
async def test_submit_redacts_tail_number(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    payload = _valid_submit_payload(payload_unit_id=sample_unit.id)
    payload["flightData"]["tailNumber"] = "AF1-12345"
    response = await client.post(
        "/api/v1/orm/submit",
        json=payload,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    assert flight.tail_number == "[REDACTED]"
    assert (
        db_session.query(PIIVault)
        .filter(
            PIIVault.flight_id == flight.id,
            PIIVault.field_name == "tail_number",
        )
        .count()
        == 1
    )


@pytest.mark.asyncio
async def test_submit_redacts_crew_member_names(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    payload = _valid_submit_payload(payload_unit_id=sample_unit.id)
    payload["crewData"] = {
        "crewCount": 2,
        "crewMembers": [
            {"name": "Lt Alice Real", "riskScore": 3, "hasHighRiskFactors": False},
            {"name": "Cpt Bob Actual", "riskScore": 5, "hasHighRiskFactors": True},
        ],
    }
    response = await client.post(
        "/api/v1/orm/submit",
        json=payload,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    crew = db_session.query(CrewMember).filter(CrewMember.flight_id == flight.id).all()
    assert len(crew) == 2
    assert all(member.name == "[REDACTED]" for member in crew), \
        f"Expected all crew names redacted; got {[m.name for m in crew]}"
    # Two vault rows for crew names (one per member, history-style)
    assert (
        db_session.query(PIIVault)
        .filter(
            PIIVault.flight_id == flight.id,
            PIIVault.field_name == "crew_member_name",
        )
        .count()
        == 2
    )


@pytest.mark.asyncio
async def test_submit_with_mismatched_unit_id_uses_key_unit_and_logs_warning(
    client, db_session: Session, sample_unit: Unit, caplog
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    with caplog.at_level(logging.WARNING, logger="app.main"):
        response = await client.post(
            "/api/v1/orm/submit",
            json=_valid_submit_payload(payload_unit_id="totally_other_unit"),
            headers={"Authorization": f"Bearer {cleartext}"},
        )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    assert flight.unit_id == sample_unit.id  # NOT "totally_other_unit"
    assert any(
        "unit_id mismatch" in rec.message.lower() for rec in caplog.records
    ), f"Expected a 'unit_id mismatch' warning; got: {[r.message for r in caplog.records]}"
