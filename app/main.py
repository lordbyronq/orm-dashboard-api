"""
FastAPI main application for ORM Dashboard API
Secure backend for Commander's Dashboard - companion to iORM mobile app
"""

from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import List
import logging
import os
from datetime import datetime

from .database import get_db, engine
from .models import Base, Flight, Unit, User, SeverityLevel, FlightHazard, CrewMember, FlightHistory
from .config import settings
from .auth.workos_auth import callback, login, logout, me, require_auth, AuthenticatedUser
from .auth.ingest_key import require_ingest_key, verify_ingest_key
from .auth.pii_scrub import REDACTED_MARKER, sanitize_crew_member, sanitize_payload, scrub_pii_field

logger = logging.getLogger(__name__)

# Create tables with error handling
try:
    print(f"Attempting to connect to database: {settings.database_url[:50]}...")
    Base.metadata.create_all(bind=engine)
    print("Database tables created successfully")
except Exception as e:
    print(f"Database connection failed: {e}")
    print("API will start but database features may not work")

# Initialize FastAPI app
app = FastAPI(
    title="ORM Dashboard API",
    description="Secure API for Commander's ORM Dashboard - companion to iORM mobile app",
    version="1.0.0",
    docs_url="/docs" if settings.environment == "development" else None
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
async def root():
    """API information and health check"""
    return {
        "message": "ORM Dashboard API",
        "version": "1.0.0",
        "description": "Secure backend for Commander's ORM Dashboard",
        "status": "operational",
        "auth_enabled": settings.auth_enabled,
        "auth_configured": settings.workos_auth_configured,
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/v1/auth/login")
async def auth_login(response=Depends(login)):
    """Start WorkOS AuthKit login."""
    return response

@app.get("/api/v1/auth/callback")
async def auth_callback(response=Depends(callback)):
    """Handle WorkOS AuthKit callback."""
    return response

@app.get("/api/v1/auth/me")
async def auth_me(response=Depends(me)):
    """Return the current authenticated user."""
    return response

@app.post("/api/v1/auth/logout")
async def auth_logout(response=Depends(logout)):
    """End the current WorkOS session."""
    return response

class VerifyKeyRequest(BaseModel):
    """BE-4: body for POST /api/v1/units/verify-key."""
    key: str


@app.post("/api/v1/units/verify-key")
async def verify_unit_key(
    body: VerifyKeyRequest,
    db: Session = Depends(get_db),
):
    """Verify a per-Unit ingest key from the iPad's Unit Setup flow (CL-3).

    Returns the Unit identity the key resolves to so the device can display
    "Activated — {unit_name}" and persist (unit_id, unit_name) alongside the
    key in Keychain. Returns 401 for missing, malformed, unknown, or revoked
    keys. Rate-limiting is intentionally deferred to BE-5 (one shared
    primitive across the two write endpoints).
    """
    unit = verify_ingest_key(db, body.key)
    if unit is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid ingest key",
        )
    return {
        "unit_id": unit.id,
        "unit_name": unit.name,
        "verified_at": datetime.utcnow().isoformat(),
    }


@app.get("/api/v1/health")
async def health_check(db: Session = Depends(get_db)):
    """Detailed health check with database connectivity"""
    try:
        # Test database connection
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception as e:
        db_status = f"error: {str(e)}"

    return {
        "status": "healthy" if db_status == "connected" else "unhealthy",
        "database": db_status,
        "timestamp": datetime.utcnow().isoformat(),
        "version": "1.0.0"
    }

@app.get("/api/v1/flights")
async def get_flights(
    limit: int = 50,
    unit_id: str = None,
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get flights for dashboard with optional filtering"""
    query = db.query(Flight)

    if unit_id:
        query = query.filter(Flight.unit_id == unit_id)

    flights = query.order_by(Flight.flight_date.desc()).limit(limit).all()

    return {
        "data": [
            {
                "id": flight.id,
                "unit_id": flight.unit_id,
                "callsign": flight.callsign,
                "aircraft_type": flight.aircraft_type,
                "mission_type": flight.mission_type,
                "flight_date": flight.flight_date.isoformat(),
                "total_risk_score": flight.total_risk_score,
                "risk_tier": flight.risk_tier.value,
                "is_approved": flight.is_approved,
                "is_briefed": flight.is_briefed,
                "crew_count": flight.crew_count,
                "aircraft_commander": flight.aircraft_commander if not flight.is_pii_scrubbed else "[REDACTED]",
                "submitted_at": flight.submitted_at.isoformat() if flight.submitted_at else None,
                "last_edited": flight.last_edited.isoformat() if flight.last_edited else None
            }
            for flight in flights
        ],
        "total": len(flights),
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/v1/units")
async def get_units(
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get available units for dashboard"""
    units = db.query(Unit).all()

    return {
        "data": [
            {
                "id": unit.id,
                "name": unit.name,
                "patch_image_url": unit.patch_image_url,
                "last_updated": unit.last_updated.isoformat() if unit.last_updated else None
            }
            for unit in units
        ],
        "total": len(units),
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/v1/metrics/summary")
async def get_metrics_summary(
    unit_id: str = None,
    days: int = 30,
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get risk metrics summary for dashboard"""
    from datetime import timedelta

    # Calculate date range
    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=days)

    # Base query
    query = db.query(Flight).filter(
        Flight.flight_date >= start_date,
        Flight.flight_date <= end_date
    )

    if unit_id:
        query = query.filter(Flight.unit_id == unit_id)

    flights = query.all()

    # Calculate metrics
    total_flights = len(flights)
    if total_flights == 0:
        return {
            "data": {
                "total_flights": 0,
                "risk_distribution": {"low": 0, "medium": 0, "high": 0, "extreme": 0},
                "average_risk_score": 0,
                "approval_rate": 0
            },
            "timestamp": datetime.utcnow().isoformat()
        }

    risk_distribution = {"low": 0, "medium": 0, "high": 0, "extreme": 0}
    total_risk_score = 0
    approved_count = 0

    for flight in flights:
        risk_distribution[flight.risk_tier.value] += 1
        total_risk_score += flight.total_risk_score
        if flight.is_approved:
            approved_count += 1

    return {
        "data": {
            "total_flights": total_flights,
            "risk_distribution": risk_distribution,
            "average_risk_score": round(total_risk_score / total_flights, 2),
            "approval_rate": round((approved_count / total_flights) * 100, 2),
            "date_range": {
                "start": start_date.isoformat(),
                "end": end_date.isoformat(),
                "days": days
            }
        },
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/v1/risk-factors")
async def get_risk_factors(
    unit_id: str = None,
    days: int = 30,
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get aggregated risk factor statistics for histogram"""
    from datetime import timedelta
    from sqlalchemy import func

    # Calculate date range
    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=days)

    # Build query to get flight hazards with flight data
    query = db.query(
        FlightHazard.hazard_name,
        FlightHazard.selected_severity,
        func.count(FlightHazard.id).label('count')
    ).join(Flight, FlightHazard.flight_id == Flight.id).filter(
        Flight.flight_date >= start_date,
        Flight.flight_date <= end_date
    )

    if unit_id:
        query = query.filter(Flight.unit_id == unit_id)

    # Group by hazard name and severity
    results = query.group_by(
        FlightHazard.hazard_name,
        FlightHazard.selected_severity
    ).all()

    # Aggregate data by risk factor
    risk_factor_data = {}
    for hazard_name, severity, count in results:
        if hazard_name not in risk_factor_data:
            risk_factor_data[hazard_name] = {
                "riskFactor": hazard_name,
                "low": 0,
                "medium": 0,
                "high": 0,
                "extreme": 0,
                "total": 0
            }

        severity_key = severity.value if severity else "low"
        risk_factor_data[hazard_name][severity_key] += count
        risk_factor_data[hazard_name]["total"] += count

    # Convert to list and sort by total count
    result_list = list(risk_factor_data.values())
    result_list.sort(key=lambda x: x["total"], reverse=True)

    return {
        "data": result_list,
        "total": len(result_list),
        "date_range": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "days": days
        },
        "timestamp": datetime.utcnow().isoformat()
    }

@app.get("/api/v1/flights/{flight_id}")
async def get_flight_detail(
    flight_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get a single flight with submitted ORM detail for command review."""
    flight = db.query(Flight).filter(Flight.id == flight_id).first()
    if not flight:
        raise HTTPException(status_code=404, detail="Flight not found")

    hazards = db.query(FlightHazard).filter(
        FlightHazard.flight_id == flight.id
    ).order_by(FlightHazard.score.desc(), FlightHazard.hazard_name.asc()).all()

    crew_members = db.query(CrewMember).filter(
        CrewMember.flight_id == flight.id
    ).order_by(CrewMember.total_score.desc(), CrewMember.name.asc()).all()

    snapshot = flight.orm_matrix_snapshot or {}
    approval_data = snapshot.get("approvalData", {})
    unit = db.query(Unit).filter(Unit.id == flight.unit_id).first()

    return {
        "data": {
            "id": flight.id,
            "unit_id": flight.unit_id,
            "unit_name": unit.name if unit else flight.unit_id,
            "callsign": flight.callsign,
            "aircraft_commander": flight.aircraft_commander if not flight.is_pii_scrubbed else "[REDACTED]",
            "tail_number": flight.tail_number,
            "aircraft_type": flight.aircraft_type,
            "mission_type": flight.mission_type,
            "flight_date": flight.flight_date.isoformat(),
            "submitted_at": flight.submitted_at.isoformat() if flight.submitted_at else None,
            "last_edited": flight.last_edited.isoformat() if flight.last_edited else None,
            "template_version": flight.template_version,
            "total_risk_score": flight.total_risk_score,
            "risk_tier": flight.risk_tier.value,
            "is_briefed": flight.is_briefed,
            "is_approved": flight.is_approved,
            "required_approval": flight.required_approval,
            "approval_chain": approval_data.get("approvalChain", []),
            "hazards": [
                {
                    "id": hazard.id,
                    "hazard_id": hazard.hazard_id,
                    "hazard_name": hazard.hazard_name,
                    "selected_option_label": hazard.selected_option_label,
                    "selected_severity": hazard.selected_severity.value if hazard.selected_severity else "low",
                    "score": hazard.score,
                    "snapshot": hazard.hazard_snapshot
                }
                for hazard in hazards
            ],
            "crew_members": [
                {
                    "id": member.id,
                    "name": member.name if not flight.is_pii_scrubbed else "[REDACTED]",
                    "position": member.position,
                    "total_score": member.total_score,
                    "risk_level": member.risk_level.value if member.risk_level else "low",
                    "responses": member.responses
                }
                for member in crew_members
            ],
            "snapshot": snapshot
        },
        "timestamp": datetime.utcnow().isoformat()
    }

@app.post("/api/v1/orm/submit")
async def submit_orm(
    orm_data: dict,
    db: Session = Depends(get_db),
    ingest_unit: Unit = Depends(require_ingest_key),
):
    """
    Submit ORM data from mobile app and store in database.

    Requires a per-Unit ingest key via ``Authorization: Bearer …``. The
    persisted ``unit_id`` is taken from the key's Unit, not from the payload —
    a mismatch is tolerated for backwards compatibility but logged as a warning.
    Handles deduplication by updating existing flights with same callsign, date,
    and commander (scoped to the key's Unit).
    """
    try:
        flight_data = orm_data.get("flightData", {})
        unit_data = orm_data.get("unitData", {})
        risk_data = orm_data.get("riskData", {})
        approval_data = orm_data.get("approvalData", {})
        crew_data = orm_data.get("crewData", {})

        # Map risk tier string to enum
        risk_tier_mapping = {
            "low": SeverityLevel.LOW,
            "mild": SeverityLevel.LOW,
            "medium": SeverityLevel.MEDIUM,
            "moderate": SeverityLevel.MEDIUM,
            "high": SeverityLevel.HIGH,
            "severe": SeverityLevel.EXTREME,
            "extreme": SeverityLevel.EXTREME
        }

        # Map severity string to enum
        severity_mapping = {
            "low": SeverityLevel.LOW,
            "mild": SeverityLevel.LOW,
            "medium": SeverityLevel.MEDIUM,
            "moderate": SeverityLevel.MEDIUM,
            "high": SeverityLevel.HIGH,
            "severe": SeverityLevel.EXTREME,
            "extreme": SeverityLevel.EXTREME
        }

        # Parse flight date
        flight_date = datetime.fromisoformat(flight_data.get("flightDate", "").replace("Z", "+00:00"))

        # Extract deduplication fields. unit_id is authoritatively the Unit
        # owning the ingest key — the client's unitData.unitId is advisory.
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
        unit_name = unit_data.get("unitName") or ingest_unit.name or unit_id
        worksheet_version = str(unit_data.get("worksheetVersion", "1.0"))
        submitted_at = datetime.fromisoformat(approval_data.get("submissionDate", datetime.utcnow().isoformat()).replace("Z", "+00:00"))
        risk_tier_key = str(risk_data.get("riskTier", "low")).lower()

        # BE-2.1: Unit metadata is admin-managed (BE-6 territory). The client
        # payload is NOT allowed to rename the Unit — that's an explicit
        # privilege boundary, mirroring how unit_id is taken from the key.
        # An ingest key always resolves to an existing Unit (otherwise
        # require_ingest_key would have raised 401), so the upsert below is
        # defensive only; the auto-create branch should be unreachable in
        # practice.
        unit = db.query(Unit).filter(Unit.id == unit_id).first()
        if unit is None:
            db.add(Unit(
                id=unit_id,
                name=ingest_unit.name or unit_id,
                last_updated=datetime.utcnow()
            ))

        # Dedup strategy:
        # 1. Preferred (BE-3.2): client-supplied flightId from flightData.flightId.
        #    The iPad's Flight model has a stable UUID; using it eliminates the
        #    audit's "two same-day flights silently collapse" risk.
        # 2. Fallback (transitional): callsign + day + unit. Used until every
        #    iPad client ships CL-1.1; should be removed once telemetry shows
        #    every submit carries flightId.
        from datetime import timedelta
        date_start = flight_date.replace(hour=0, minute=0, second=0, microsecond=0)
        date_end = date_start + timedelta(days=1)

        client_flight_id = (flight_data.get("flightId") or "").strip() or None

        # Capture raw PII before scrubbing — we need it to write pii_vault rows.
        raw_aircraft_commander = aircraft_commander
        raw_tail_number = flight_data.get("tailNumber", "")

        # BE-3.1: derive a sanitized payload ONCE, use it for every JSON blob
        # persisted below. The raw `orm_data` is only used to read non-PII
        # scalars (callsign, scores, etc.) and is never persisted as-is.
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
            # Update existing flight - capture previous state for history
            previous_values = {
                "total_risk_score": existing_flight.total_risk_score,
                "risk_tier": existing_flight.risk_tier.value,
                "is_briefed": existing_flight.is_briefed,
                "is_approved": existing_flight.is_approved,
                "last_edited": existing_flight.last_edited.isoformat() if existing_flight.last_edited else None,
                "crew_count": existing_flight.crew_count
            }

            # Update flight with new data
            existing_flight.total_risk_score = risk_data.get("totalScore", 0)
            existing_flight.risk_tier = risk_tier_mapping.get(risk_tier_key, SeverityLevel.LOW)
            existing_flight.crew_count = crew_data.get("crewCount", 0)
            existing_flight.is_briefed = approval_data.get("isBriefed", False)
            existing_flight.is_approved = approval_data.get("isApproved", False)
            existing_flight.last_edited = datetime.utcnow()
            existing_flight.template_version = worksheet_version
            existing_flight.submitted_at = submitted_at
            existing_flight.orm_matrix_snapshot = sanitized_orm_data

            # Capture new values for history
            new_values = {
                "total_risk_score": existing_flight.total_risk_score,
                "risk_tier": existing_flight.risk_tier.value,
                "is_briefed": existing_flight.is_briefed,
                "is_approved": existing_flight.is_approved,
                "last_edited": existing_flight.last_edited.isoformat(),
                "crew_count": existing_flight.crew_count
            }

            # Create history record. changed_by is the submitting Unit's id
            # (BE-3: aircraft_commander is PII; we don't store it as the actor).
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

            # BE-3: store HMAC of the freshly-submitted PII values into pii_vault.
            # existing_flight.aircraft_commander / tail_number stay "[REDACTED]" from
            # the first submit; pii_vault accumulates a row per submit (history).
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

            # Delete existing hazards and crew to replace with new data
            db.query(FlightHazard).filter(FlightHazard.flight_id == existing_flight.id).delete()
            db.query(CrewMember).filter(CrewMember.flight_id == existing_flight.id).delete()

            flight = existing_flight
            action = "updated"

        else:
            # Create new flight record. aircraft_commander and tail_number are
            # stored as REDACTED_MARKER from the start; the raw values go to
            # pii_vault below (BE-3).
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
                risk_tier=risk_tier_mapping.get(risk_tier_key, SeverityLevel.LOW),
                crew_count=crew_data.get("crewCount", 0),
                is_briefed=approval_data.get("isBriefed", False),
                is_approved=approval_data.get("isApproved", False),
                template_version=worksheet_version,
                submitted_at=submitted_at,
                is_pii_scrubbed=True,
                # BE-3.1: sanitized snapshot only — raw PII never lands here.
                orm_matrix_snapshot=sanitized_orm_data
            )

            db.add(new_flight)
            db.flush()  # Get the flight ID

            # BE-3: write HMAC of the raw PII values into pii_vault.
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

            # Create history record for new flight. changed_by is the submitting
            # Unit's id (not aircraft_commander, which would be PII).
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
                # BE-3.1: sanitized snapshot only — raw PII never lands here.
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
                selected_severity=severity_mapping.get(str(hazard.get("selectedSeverity", "low")).lower(), SeverityLevel.LOW),
                score=hazard.get("score", 0),
                hazard_snapshot=hazard
            )
            db.add(flight_hazard)

        # Create/recreate crew member records. BE-3: each crew member's raw
        # name is hashed into pii_vault, and the stored CrewMember.name is
        # REDACTED_MARKER.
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
                # BE-3.1: store a sanitized copy of the crew dict — `name` is
                # redacted at write time so the JSON column never holds raw PII.
                responses=sanitize_crew_member(crew_member)
            )
            db.add(crew_record)

        # Commit all changes
        db.commit()

        return {
            "message": f"ORM data successfully {action}",
            "status": "success",
            "action": action,
            "flight_id": flight.id,
            "timestamp": datetime.utcnow().isoformat()
        }

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Failed to process ORM data: {str(e)}")

@app.get("/api/v1/flights/{flight_id}/history")
async def get_flight_history(
    flight_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedUser = Depends(require_auth)
):
    """Get change history for a specific flight"""
    # Verify flight exists
    flight = db.query(Flight).filter(Flight.id == flight_id).first()
    if not flight:
        raise HTTPException(status_code=404, detail="Flight not found")

    # Get history records
    history = db.query(FlightHistory).filter(
        FlightHistory.flight_id == flight_id
    ).order_by(FlightHistory.changed_at.desc()).all()

    return {
        "flight_id": flight_id,
        "flight_callsign": flight.callsign,
        "history": [
            {
                "id": record.id,
                "changed_at": record.changed_at.isoformat(),
                "changed_by": record.changed_by,
                "change_type": record.change_type,
                "change_description": record.change_description,
                "previous_values": record.previous_values,
                "new_values": record.new_values
            }
            for record in history
        ],
        "total_changes": len(history),
        "timestamp": datetime.utcnow().isoformat()
    }

# Include additional routers
# from .api import auth, flights, metrics
# app.include_router(auth.router, prefix="/api/v1/auth", tags=["authentication"])
# app.include_router(flights.router, prefix="/api/v1/flights", tags=["flights"])
# app.include_router(metrics.router, prefix="/api/v1/metrics", tags=["metrics"])
