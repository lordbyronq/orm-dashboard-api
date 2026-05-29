from pathlib import Path
from datetime import datetime

from app.ingest.parser import parse_worksheet

FIXTURE = Path(__file__).parent / "fixtures" / "sample EA-37B 14 FEB 25 TRON42.xlsx"


def test_parse_header_fields():
    p = parse_worksheet(FIXTURE)
    assert p.callsign == "TRON 42"
    assert p.aircraft_commander == "Quine"
    assert p.tail_number == "19-5591"


def test_parse_hazard_scores():
    p = parse_worksheet(FIXTURE)
    by_name = {h.name: h for h in p.hazards}
    # Only scored rows are captured; sample has 4 scored hazards in column F.
    assert by_name["Airspace/Airfield"].score == 1
    assert by_name["Crosswinds (knots)"].score == 1
    assert by_name["Turbulence"].score == 2
    assert by_name["Touch and Go Training"].score == 2
    # Category context is tracked from the header rows.
    assert by_name["Airspace/Airfield"].category == "Mission Planning"
    assert by_name["Turbulence"].category == "Environment"
    # Severity-mapped option text comes from the matching B–E column.
    assert by_name["Turbulence"].option_text == "Moderate"


def test_unscored_rows_are_skipped():
    p = parse_worksheet(FIXTURE)
    names = {h.name for h in p.hazards}
    assert "Mission" not in names  # no score entered in sample


def test_parse_total_and_approver():
    p = parse_worksheet(FIXTURE)
    assert p.total_score == 6
    assert p.approver == "BQ"


def test_parse_crew():
    p = parse_worksheet(FIXTURE)
    names = [c.name for c in p.crew]
    assert names == ["Quine", "Bailey"]
    quine = p.crew[0]
    assert quine.score == 4
    assert quine.level == "Low"
    assert quine.show == "630"


def test_flight_date_from_filename():
    p = parse_worksheet(FIXTURE)
    assert isinstance(p.flight_date, datetime)
    assert p.flight_date.year == 2025
    assert p.flight_date.month == 2
    assert p.flight_date.day == 14
