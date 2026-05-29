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

    Requires a per-Unit ingest key via ``Authorization: Bearer …``. Date
    parsing/validation lives here (malformed dates -> 400); the upsert, dedup,
    PII scrubbing, and history writes are delegated to the shared
    ``persist_orm_submission`` core so the live endpoint and the legacy Excel
    ingester behave identically.
    """
    from .orm_persist import persist_orm_submission

    flight_data = orm_data.get("flightData", {})
    approval_data = orm_data.get("approvalData", {})

    # Parse flight date. A malformed date is a CLIENT payload error -> 400.
    flight_date_raw = flight_data.get("flightDate", "")
    try:
        flight_date = datetime.fromisoformat(
            (flight_date_raw or "").replace("Z", "+00:00")
        )
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid flightDate {flight_date_raw!r}: {exc}",
        )

    submission_date_raw = approval_data.get(
        "submissionDate", datetime.utcnow().isoformat()
    )
    try:
        submitted_at = datetime.fromisoformat(
            (submission_date_raw or "").replace("Z", "+00:00")
        )
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid submissionDate {submission_date_raw!r}: {exc}",
        )

    try:
        result = persist_orm_submission(
            db,
            orm_data,
            ingest_unit,
            flight_date=flight_date,
            submitted_at=submitted_at,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        # Anything that escapes here is NOT a client problem; treat as a
        # server-side failure so monitoring doesn't misread it as a payload error.
        db.rollback()
        logger.exception("submit_orm: unexpected server-side error")
        raise HTTPException(
            status_code=500,
            detail=f"Internal server error processing ORM submission: {e}",
        )

    return {
        "message": f"ORM data successfully {result['action']}",
        "status": "success",
        "action": result["action"],
        "flight_id": result["flight_id"],
        "timestamp": datetime.utcnow().isoformat(),
    }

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
