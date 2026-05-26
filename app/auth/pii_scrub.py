"""
HMAC-SHA-256 PII scrub helper used by /api/v1/orm/submit (BE-3).

Replaces raw PII values (aircraft_commander, tail_number, crew member name)
with the literal string "[REDACTED]" on the public flights / crew_members
tables, and writes an HMAC of the raw value into pii_vault. The hash is
irreversible without PII_HASH_PEPPER, so the public flights row carries no
recoverable PII.

Per D-2 in PRD-INTEGRATION.md, the pepper is loaded from PII_HASH_PEPPER
(via app.config.settings.pii_hash_pepper). A missing/empty pepper raises
rather than persisting with a weak hash — silently storing PII with no
pepper would defeat the privacy contract.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from ..models import PIIVault

REDACTED_MARKER = "[REDACTED]"


def sanitize_payload(orm_data: dict) -> dict:
    """Return a deep-copy of an /orm/submit payload with PII fields redacted.

    Replaces ``flightData.aircraftCommander``, ``flightData.tailNumber``, and
    every ``crewData.crewMembers[].name`` with REDACTED_MARKER. The original
    payload is not mutated. Used by submit_orm to derive what's safe to
    persist into ``Flight.orm_matrix_snapshot`` and ``FlightHistory.flight_snapshot``
    (BE-3.1 — closes the GET /flights/{id} leak the audit found).
    """
    if not isinstance(orm_data, dict):
        return orm_data
    sanitized = copy.deepcopy(orm_data)
    flight_data = sanitized.get("flightData")
    if isinstance(flight_data, dict):
        if "aircraftCommander" in flight_data:
            flight_data["aircraftCommander"] = REDACTED_MARKER
        if "tailNumber" in flight_data:
            flight_data["tailNumber"] = REDACTED_MARKER
    crew_data = sanitized.get("crewData")
    if isinstance(crew_data, dict):
        members = crew_data.get("crewMembers")
        if isinstance(members, list):
            for member in members:
                if isinstance(member, dict) and "name" in member:
                    member["name"] = REDACTED_MARKER
    return sanitized


def sanitize_crew_member(member: Any) -> Any:
    """Return a deep-copy of a single crew member dict with ``name`` redacted."""
    if not isinstance(member, dict):
        return member
    sanitized = copy.deepcopy(member)
    if "name" in sanitized:
        sanitized["name"] = REDACTED_MARKER
    return sanitized


class PIIScrubError(RuntimeError):
    """Raised when PII scrubbing cannot be performed safely (e.g. no pepper)."""


def scrub_pii_field(
    db: Session,
    *,
    flight_id: str,
    field_name: str,
    raw_value: str,
) -> str:
    """Hash and persist a PII value, returning the REDACTED marker.

    The caller is responsible for assigning the returned marker to the public
    column on Flight / CrewMember (so the raw value never lands there). The
    pii_vault row is added to the session but NOT committed — the caller's
    surrounding transaction commits everything together.

    Raises PIIScrubError if PII_HASH_PEPPER is unset/empty.
    """
    pepper = settings.pii_hash_pepper or ""
    if not pepper:
        raise PIIScrubError(
            "PII_HASH_PEPPER is not configured; refusing to scrub PII without "
            "a pepper. Set PII_HASH_PEPPER in the environment."
        )
    digest = hmac.new(
        key=pepper.encode("utf-8"),
        msg=raw_value.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()
    db.add(
        PIIVault(
            flight_id=flight_id,
            field_name=field_name,
            hash=digest,
        )
    )
    return REDACTED_MARKER
