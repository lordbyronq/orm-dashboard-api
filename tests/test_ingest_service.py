from pathlib import Path

from app.ingest.ingest_service import ingest_worksheet
from app.models import Flight, CrewMember, PIIVault

FIXTURE = Path(__file__).parent / "fixtures" / "sample EA-37B 14 FEB 25 TRON42.xlsx"


def test_ingest_creates_flight(db_session, sample_unit):
    result = ingest_worksheet(db_session, FIXTURE, sample_unit)
    assert result["action"] == "created"
    flight = db_session.query(Flight).one()
    assert flight.callsign == "TRON 42"
    assert flight.total_risk_score == 6


def test_ingest_scrubs_pii(db_session, sample_unit):
    ingest_worksheet(db_session, FIXTURE, sample_unit)
    flight = db_session.query(Flight).one()
    assert flight.aircraft_commander == "[REDACTED]"
    assert flight.is_pii_scrubbed is True
    # Raw names never persisted to crew_members.
    crew_names = {c.name for c in db_session.query(CrewMember).all()}
    assert "Quine" not in crew_names and "Bailey" not in crew_names
    # pii_vault rows were written.
    assert db_session.query(PIIVault).count() >= 1


def test_ingest_is_idempotent(db_session, sample_unit):
    ingest_worksheet(db_session, FIXTURE, sample_unit)
    result2 = ingest_worksheet(db_session, FIXTURE, sample_unit)
    assert result2["action"] == "updated"
    assert db_session.query(Flight).count() == 1
