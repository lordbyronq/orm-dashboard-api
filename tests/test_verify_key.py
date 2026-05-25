"""
Tests for BE-4: POST /api/v1/units/verify-key.

The iPad's Unit Setup screen (CL-3) calls this endpoint with the freshly-pasted
ingest key. On success the device learns the canonical Unit name/id for the
key. Behaviors under test:
- Valid key → 200 with {unit_id, unit_name, verified_at}.
- Unknown key → 401.
- Revoked key → 401.
- Missing `key` in body → 422 (FastAPI's standard validation error).
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.auth.ingest_key import mint_ingest_key
from app.models import Unit


@pytest.mark.asyncio
async def test_verify_key_with_valid_key_returns_unit(
    client, db_session: Session, sample_unit: Unit
):
    _, cleartext = mint_ingest_key(db_session, sample_unit.id)
    response = await client.post("/api/v1/units/verify-key", json={"key": cleartext})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["unit_id"] == sample_unit.id
    assert payload["unit_name"] == sample_unit.name
    assert "verified_at" in payload


@pytest.mark.asyncio
async def test_verify_key_with_unknown_key_returns_401(
    client, db_session: Session, sample_unit: Unit
):
    response = await client.post(
        "/api/v1/units/verify-key",
        json={"key": "iuk_live_unknown_key_does_not_match_anything_xxx"},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_verify_key_with_revoked_key_returns_401(
    client, db_session: Session, sample_unit: Unit
):
    record, cleartext = mint_ingest_key(db_session, sample_unit.id)
    record.is_active = False
    db_session.commit()
    response = await client.post("/api/v1/units/verify-key", json={"key": cleartext})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_verify_key_with_missing_body_returns_422(client, sample_unit):
    response = await client.post("/api/v1/units/verify-key", json={})
    # FastAPI returns 422 for required-field validation errors
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_verify_key_with_empty_string_returns_401(
    client, db_session: Session, sample_unit: Unit
):
    response = await client.post("/api/v1/units/verify-key", json={"key": ""})
    # Empty string is well-formed JSON but no key matches; verify_ingest_key
    # returns None for an empty plaintext, so 401.
    assert response.status_code == 401
