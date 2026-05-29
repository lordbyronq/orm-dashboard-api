from pathlib import Path

from app.ingest.parser import parse_worksheet
from app.ingest.payload_builder import build_submit_payload

FIXTURE = Path(__file__).parent / "fixtures" / "sample EA-37B 14 FEB 25 TRON42.xlsx"
UNIT = "ea37b_55ecg"


def test_payload_shape_and_values():
    parsed = parse_worksheet(FIXTURE)
    payload = build_submit_payload(parsed, UNIT)
    assert payload["flightData"]["callsign"] == "TRON 42"
    assert payload["flightData"]["aircraftType"] == "EA-37B"
    assert payload["unitData"]["unitId"] == UNIT
    assert payload["riskData"]["totalScore"] == 6
    assert payload["riskData"]["riskTier"] == "low"
    assert payload["crewData"]["crewCount"] == 2
    assert payload["approvalData"]["isApproved"] is True


def test_severity_and_alias_mapping():
    parsed = parse_worksheet(FIXTURE)
    payload = build_submit_payload(parsed, UNIT)
    hz = {h["hazardName"]: h for h in payload["riskData"]["hazards"]}
    assert hz["Turbulence"]["selectedSeverity"] == "high"  # 2 pts
    assert hz["Airspace/Airfield"]["selectedSeverity"] == "medium"  # 1 pt


def test_flight_id_is_deterministic():
    parsed = parse_worksheet(FIXTURE)
    a = build_submit_payload(parsed, UNIT)["flightData"]["flightId"]
    b = build_submit_payload(parsed, UNIT)["flightData"]["flightId"]
    assert a == b and len(a) == 36
