"""Shared ORM submission persistence core.

Extracted from main.submit_orm so the live /api/v1/orm/submit endpoint and the
legacy Excel ingester (app/ingest) write flights through identical logic. The
caller is responsible for parsing/validating dates (the endpoint maps malformed
dates to HTTP 400) and passes the parsed datetimes in.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from .models import Flight, Unit, SeverityLevel, FlightHazard, CrewMember, FlightHistory
from .auth.pii_scrub import (
    REDACTED_MARKER,
    sanitize_crew_member,
    sanitize_payload,
    scrub_pii_field,
)

logger = logging.getLogger(__name__)

# Map risk tier / severity strings to the backend's 4-tier SeverityLevel enum.
RISK_TIER_MAPPING = {
    "low": SeverityLevel.LOW,
    "mild": SeverityLevel.LOW,
    "medium": SeverityLevel.MEDIUM,
    "moderate": SeverityLevel.MEDIUM,
    "high": SeverityLevel.HIGH,
    "severe": SeverityLevel.EXTREME,
    "extreme": SeverityLevel.EXTREME,
}
SEVERITY_MAPPING = dict(RISK_TIER_MAPPING)


def persist_orm_submission(
    db: Session,
    orm_data: dict,
    ingest_unit: Unit,
    *,
    flight_date: datetime,
    submitted_at: datetime,
) -> dict:
    """Upsert a flight from a submit-shaped payload.

    Commits its own transaction (mirrors the original endpoint). Returns
    ``{"action": "created"|"updated", "flight_id": str}``. Raises on
    unexpected DB errors after rolling back — the caller decides how to map
    that to an HTTP status / CLI error.
    """
    flight_data = orm_data.get("flightData", {})
    unit_data = orm_data.get("unitData", {})
    risk_data = orm_data.get("riskData", {})
    approval_data = orm_data.get("approvalData", {})
    crew_data = orm_data.get("crewData", {})

    # Extract deduplication fields. unit_id is authoritatively the Unit owning
    # the ingest key — the client's unitData.unitId is advisory.
    callsign = flight_data.get("callsign", "")
    aircraft_commander = flight_data.get("aircraftCommander", "")
    payload_unit_id = unit_data.get("unitId")
    if payload_unit_id and payload_unit_id != ingest_unit.id:
        logger.warning(
            "unit_id mismatch on submit: payload=%s, ingest_key.unit=%s; "
            "using key's unit",
            payload_unit_id,
            ingest_unit.id,
        )
    unit_id = ingest_unit.id
    worksheet_version = str(unit_data.get("worksheetVersion", "1.0"))
    risk_tier_key = str(risk_data.get("riskTier", "low")).lower()

    # Unit metadata is admin-managed. An ingest key always resolves to an
    # existing Unit (require_ingest_key would have raised otherwise), so the
    # upsert below is defensive only.
    unit = db.query(Unit).filter(Unit.id == unit_id).first()
    if unit is None:
        db.add(Unit(
            id=unit_id,
            name=ingest_unit.name or unit_id,
            last_updated=datetime.utcnow()
        ))

    # Dedup strategy:
    # 1. Preferred: client-supplied flightId (stable UUID from the iPad / a
    #    deterministic uuid5 from the Excel ingester).
    # 2. Fallback (transitional): callsign + day + unit.
    date_start = flight_date.replace(hour=0, minute=0, second=0, microsecond=0)
    date_end = date_start + timedelta(days=1)

    client_flight_id = (flight_data.get("flightId") or "").strip() or None

    # Capture raw PII before scrubbing — needed to write pii_vault rows.
    raw_aircraft_commander = aircraft_commander
    raw_tail_number = flight_data.get("tailNumber", "")

    # Derive a sanitized payload ONCE; use it for every JSON blob persisted.
    sanitized_orm_data = sanitize_payload(orm_data)

    if client_flight_id:
        existing_flight = db.query(Flight).filter(
            Flight.unit_id == unit_id,
            Flight.client_flight_id == client_flight_id,
        ).first()
    else:
        existing_flight = db.query(Flight).filter(
            Flight.callsign == callsign,
            Flight.flight_date >= date_start,
            Flight.flight_date < date_end,
            Flight.unit_id == unit_id
        ).first()

    if existing_flight:
        previous_values = {
            "total_risk_score": existing_flight.total_risk_score,
            "risk_tier": existing_flight.risk_tier.value,
            "is_briefed": existing_flight.is_briefed,
            "is_approved": existing_flight.is_approved,
            "last_edited": existing_flight.last_edited.isoformat() if existing_flight.last_edited else None,
            "crew_count": existing_flight.crew_count
        }

        existing_flight.total_risk_score = risk_data.get("totalScore", 0)
        existing_flight.risk_tier = RISK_TIER_MAPPING.get(risk_tier_key, SeverityLevel.LOW)
        existing_flight.crew_count = crew_data.get("crewCount", 0)
        existing_flight.is_briefed = approval_data.get("isBriefed", False)
        existing_flight.is_approved = approval_data.get("isApproved", False)
        existing_flight.last_edited = datetime.utcnow()
        existing_flight.template_version = worksheet_version
        existing_flight.submitted_at = submitted_at
        existing_flight.orm_matrix_snapshot = sanitized_orm_data

        new_values = {
            "total_risk_score": existing_flight.total_risk_score,
            "risk_tier": existing_flight.risk_tier.value,
            "is_briefed": existing_flight.is_briefed,
            "is_approved": existing_flight.is_approved,
            "last_edited": existing_flight.last_edited.isoformat(),
            "crew_count": existing_flight.crew_count
        }

        flight_history = FlightHistory(
            flight_id=existing_flight.id,
            changed_by=ingest_unit.id,
            change_type="updated",
            change_description=f"Flight {callsign} updated via mobile app submission",
            previous_values=previous_values,
            new_values=new_values,
            flight_snapshot=sanitized_orm_data
        )
        db.add(flight_history)

        if raw_aircraft_commander:
            scrub_pii_field(
                db,
                flight_id=existing_flight.id,
                field_name="aircraft_commander",
                raw_value=raw_aircraft_commander,
            )
        if raw_tail_number:
            scrub_pii_field(
                db,
                flight_id=existing_flight.id,
                field_name="tail_number",
                raw_value=raw_tail_number,
            )

        db.query(FlightHazard).filter(FlightHazard.flight_id == existing_flight.id).delete()
        db.query(CrewMember).filter(CrewMember.flight_id == existing_flight.id).delete()

        flight = existing_flight
        action = "updated"

    else:
        new_flight = Flight(
            unit_id=unit_id,
            client_flight_id=client_flight_id,
            flight_date=flight_date,
            aircraft_commander=REDACTED_MARKER,
            callsign=callsign,
            tail_number=REDACTED_MARKER,
            aircraft_type=flight_data.get("aircraftType", ""),
            mission_type=flight_data.get("missionType", "Training"),
            total_risk_score=risk_data.get("totalScore", 0),
            risk_tier=RISK_TIER_MAPPING.get(risk_tier_key, SeverityLevel.LOW),
            crew_count=crew_data.get("crewCount", 0),
            is_briefed=approval_data.get("isBriefed", False),
            is_approved=approval_data.get("isApproved", False),
            template_version=worksheet_version,
            submitted_at=submitted_at,
            is_pii_scrubbed=True,
            orm_matrix_snapshot=sanitized_orm_data
        )

        db.add(new_flight)
        db.flush()  # Get the flight ID

        if raw_aircraft_commander:
            scrub_pii_field(
                db,
                flight_id=new_flight.id,
                field_name="aircraft_commander",
                raw_value=raw_aircraft_commander,
            )
        if raw_tail_number:
            scrub_pii_field(
                db,
                flight_id=new_flight.id,
                field_name="tail_number",
                raw_value=raw_tail_number,
            )

        flight_history = FlightHistory(
            flight_id=new_flight.id,
            changed_by=ingest_unit.id,
            change_type="created",
            change_description=f"Flight {callsign} created via mobile app submission",
            previous_values=None,
            new_values={
                "total_risk_score": new_flight.total_risk_score,
                "risk_tier": new_flight.risk_tier.value,
                "is_briefed": new_flight.is_briefed,
                "is_approved": new_flight.is_approved,
                "crew_count": new_flight.crew_count
            },
            flight_snapshot=sanitized_orm_data
        )
        db.add(flight_history)

        flight = new_flight
        action = "created"

    # Create/recreate hazard records
    for hazard in risk_data.get("hazards", []):
        flight_hazard = FlightHazard(
            flight_id=flight.id,
            hazard_id=f"hazard_{hazard.get('hazardName', '').lower().replace(' ', '_')}",
            hazard_name=hazard.get("hazardName", ""),
            selected_option_label=hazard.get("selectedOptionText"),
            selected_severity=SEVERITY_MAPPING.get(str(hazard.get("selectedSeverity", "low")).lower(), SeverityLevel.LOW),
            score=hazard.get("score", 0),
            hazard_snapshot=hazard
        )
        db.add(flight_hazard)

    # Create/recreate crew member records. Each crew member's raw name is
    # hashed into pii_vault, and the stored CrewMember.name is REDACTED_MARKER.
    for crew_member in crew_data.get("crewMembers", []):
        raw_crew_name = crew_member.get("name", "")
        if raw_crew_name:
            scrub_pii_field(
                db,
                flight_id=flight.id,
                field_name="crew_member_name",
                raw_value=raw_crew_name,
            )
        crew_record = CrewMember(
            flight_id=flight.id,
            name=REDACTED_MARKER if raw_crew_name else "",
            total_score=crew_member.get("riskScore", 0),
            risk_level=SeverityLevel.HIGH if crew_member.get("hasHighRiskFactors", False) else SeverityLevel.LOW,
            responses=sanitize_crew_member(crew_member)
        )
        db.add(crew_record)

    db.commit()

    return {"action": action, "flight_id": flight.id}
