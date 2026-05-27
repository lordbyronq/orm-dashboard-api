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
from app.models import CrewMember, Flight, FlightHistory, PIIVault, Unit


# BE-3.1 test fixtures: a known PII bundle that should never appear in any
# persisted JSON blob or any API response body. Each value is a long,
# distinctive string so substring matching is unambiguous.
_RAW_COMMANDER = "Capt-PII-DO-NOT-LEAK-aircraftCommander-xY9z"
_RAW_TAIL = "AF1-PII-DO-NOT-LEAK-tailNumber-7Q4w"
_RAW_CREW_A = "Lt-PII-DO-NOT-LEAK-crewName-Alpha-3kP2"
_RAW_CREW_B = "Cpt-PII-DO-NOT-LEAK-crewName-Bravo-9wM5"
_ALL_RAW_PII = (_RAW_COMMANDER, _RAW_TAIL, _RAW_CREW_A, _RAW_CREW_B)


def _pii_loaded_payload(payload_unit_id: str = "ea37b_55ecg") -> dict:
    """A submit payload with the four known PII values planted in."""
    payload = _valid_submit_payload(payload_unit_id=payload_unit_id)
    payload["flightData"]["aircraftCommander"] = _RAW_COMMANDER
    payload["flightData"]["tailNumber"] = _RAW_TAIL
    payload["crewData"] = {
        "crewCount": 2,
        "crewMembers": [
            {"name": _RAW_CREW_A, "riskScore": 3, "hasHighRiskFactors": False},
            {"name": _RAW_CREW_B, "riskScore": 5, "hasHighRiskFactors": True},
        ],
    }
    return payload


def _assert_no_raw_pii(blob, *, context: str) -> None:
    """Stringify any persisted/returned blob and assert no raw PII substrings."""
    import json as _json
    serialized = blob if isinstance(blob, str) else _json.dumps(blob, default=str)
    for raw in _ALL_RAW_PII:
        assert raw not in serialized, (
            f"raw PII leak in {context}: found '{raw}' in:\n{serialized[:500]}"
        )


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


# ── BE-2.1: client payload cannot rename a Unit ──

@pytest.mark.asyncio
async def test_submit_does_not_rename_unit(
    client, db_session: Session, sample_unit: Unit
):
    """A submit payload with a different unitName must not overwrite the
    canonical Unit.name. Unit metadata is admin-managed (BE-6 territory),
    not client-controlled."""
    original_name = sample_unit.name
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    payload = _valid_submit_payload(sample_unit.id)
    payload["unitData"]["unitName"] = "HACKED_BY_ROGUE_DEVICE"
    response = await client.post(
        "/api/v1/orm/submit",
        json=payload,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    db_session.expire_all()  # ensure we read from DB, not session cache
    unit_after = db_session.query(Unit).filter(Unit.id == sample_unit.id).one()
    assert unit_after.name == original_name, (
        f"Unit name was renamed by client payload: {unit_after.name!r} "
        f"(expected unchanged {original_name!r})"
    )


# ── BE-3.2: dedup must use client-supplied flightId, not weak (callsign+date) key ──

@pytest.mark.asyncio
async def test_submit_with_same_flight_id_updates_existing(
    client, db_session: Session, sample_unit: Unit
):
    """Two submits with the same flightId update the single Flight, even if
    other fields differ. Proves dedup keys off the client-generated id."""
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    flight_id = "11111111-1111-1111-1111-111111111111"

    p1 = _valid_submit_payload(sample_unit.id)
    p1["flightData"]["flightId"] = flight_id
    p1["riskData"]["totalScore"] = 5
    r1 = await client.post(
        "/api/v1/orm/submit",
        json=p1,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r1.status_code == 200, r1.text

    p2 = _valid_submit_payload(sample_unit.id)
    p2["flightData"]["flightId"] = flight_id
    p2["riskData"]["totalScore"] = 17
    r2 = await client.post(
        "/api/v1/orm/submit",
        json=p2,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["action"] == "updated"

    flights = db_session.query(Flight).filter(Flight.unit_id == sample_unit.id).all()
    assert len(flights) == 1, f"expected 1 Flight after dedup, got {len(flights)}"
    assert flights[0].total_risk_score == 17


@pytest.mark.asyncio
async def test_submit_with_different_flight_ids_creates_separate_records(
    client, db_session: Session, sample_unit: Unit
):
    """Two distinct flightIds in the same Unit on the same day with the same
    callsign must produce two Flights. This is the regression the audit
    flagged — the weak (callsign+date+unit) dedup would collapse these."""
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)

    p1 = _valid_submit_payload(sample_unit.id)
    p1["flightData"]["flightId"] = "22222222-2222-2222-2222-222222222222"
    r1 = await client.post(
        "/api/v1/orm/submit",
        json=p1,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["action"] == "created"

    p2 = _valid_submit_payload(sample_unit.id)
    p2["flightData"]["flightId"] = "33333333-3333-3333-3333-333333333333"
    # Same callsign + date + unit as p1, only flightId differs.
    r2 = await client.post(
        "/api/v1/orm/submit",
        json=p2,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["action"] == "created"

    flights = db_session.query(Flight).filter(Flight.unit_id == sample_unit.id).all()
    assert len(flights) == 2, (
        f"expected 2 Flights for distinct flightIds; got {len(flights)} "
        "(weak dedup may have collapsed them — audit finding 2)"
    )


@pytest.mark.asyncio
async def test_submit_without_flight_id_falls_back_to_callsign_date_unit(
    client, db_session: Session, sample_unit: Unit
):
    """Transitional: payloads without flightId (older clients) still dedup
    on callsign+date+unit. Removed once CL-1.1 ships."""
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)

    p1 = _valid_submit_payload(sample_unit.id)
    # No flightId in p1 or p2.
    r1 = await client.post(
        "/api/v1/orm/submit",
        json=p1,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r1.status_code == 200, r1.text

    p2 = _valid_submit_payload(sample_unit.id)
    p2["riskData"]["totalScore"] = 22
    r2 = await client.post(
        "/api/v1/orm/submit",
        json=p2,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["action"] == "updated"

    flights = db_session.query(Flight).filter(Flight.unit_id == sample_unit.id).all()
    assert len(flights) == 1, f"expected fallback dedup; got {len(flights)} flights"


@pytest.mark.asyncio
async def test_submit_persists_client_flight_id(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    flight_id = "44444444-4444-4444-4444-444444444444"
    payload = _valid_submit_payload(sample_unit.id)
    payload["flightData"]["flightId"] = flight_id
    response = await client.post(
        "/api/v1/orm/submit",
        json=payload,
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.unit_id == sample_unit.id).one()
    assert flight.client_flight_id == flight_id


# ── BE-3.1: PII must not leak through JSON snapshot fields or read responses ──

@pytest.mark.asyncio
async def test_persisted_orm_matrix_snapshot_has_no_raw_pii(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    response = await client.post(
        "/api/v1/orm/submit",
        json=_pii_loaded_payload(sample_unit.id),
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    _assert_no_raw_pii(flight.orm_matrix_snapshot, context="Flight.orm_matrix_snapshot")


@pytest.mark.asyncio
async def test_persisted_flight_snapshot_has_no_raw_pii(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    response = await client.post(
        "/api/v1/orm/submit",
        json=_pii_loaded_payload(sample_unit.id),
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    history = (
        db_session.query(FlightHistory)
        .filter(FlightHistory.flight_id == flight.id)
        .one()
    )
    _assert_no_raw_pii(history.flight_snapshot, context="FlightHistory.flight_snapshot")


@pytest.mark.asyncio
async def test_persisted_crew_responses_has_no_raw_name(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    response = await client.post(
        "/api/v1/orm/submit",
        json=_pii_loaded_payload(sample_unit.id),
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert response.status_code == 200, response.text
    flight = db_session.query(Flight).filter(Flight.callsign == "TEST01").one()
    crew = db_session.query(CrewMember).filter(CrewMember.flight_id == flight.id).all()
    assert len(crew) == 2
    for member in crew:
        _assert_no_raw_pii(member.responses, context="CrewMember.responses")


@pytest.mark.asyncio
async def test_flight_detail_response_body_has_no_raw_pii(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    submit = await client.post(
        "/api/v1/orm/submit",
        json=_pii_loaded_payload(sample_unit.id),
        headers={"Authorization": f"Bearer {cleartext}"},
    )
    assert submit.status_code == 200, submit.text
    flight_id = submit.json()["flight_id"]

    detail = await client.get(f"/api/v1/flights/{flight_id}")
    assert detail.status_code == 200, detail.text
    # The full response text is the leak surface; substring-check it.
    _assert_no_raw_pii(detail.text, context="GET /api/v1/flights/{id} body")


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
