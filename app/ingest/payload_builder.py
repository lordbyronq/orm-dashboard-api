"""Map a ParsedWorksheet into the /api/v1/orm/submit payload shape."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from .parser import ParsedWorksheet

_LAYOUT = json.loads((Path(__file__).parent / "worksheet_layout.json").read_text())
_SEVERITY = {0: "low", 1: "medium", 2: "high", 3: "extreme"}
# Stable namespace so the same worksheet always yields the same flightId.
_NS = uuid.UUID("6f3b9c1e-2d4a-5b6c-8e9f-0a1b2c3d4e5f")


def _canonical_category(name: str) -> str:
    return _LAYOUT["categoryAliases"].get(name, name)


def _canonical_hazard(name: str) -> str:
    return _LAYOUT["hazardAliases"].get(name, name)


def _risk_tier(total: int) -> str:
    for band in _LAYOUT["riskBands"]:
        if band["min"] <= total <= band["max"]:
            return band["tier"]
    return "low"


def _deterministic_flight_id(unit_id: str, callsign: str, date) -> str:
    day = date.strftime("%Y-%m-%d") if date else ""
    return str(uuid.uuid5(_NS, f"{unit_id}|{callsign}|{day}"))


def build_submit_payload(parsed: ParsedWorksheet, unit_id: str) -> dict:
    flight_date_iso = parsed.flight_date.isoformat() if parsed.flight_date else ""
    hazards = [
        {
            "hazardName": _canonical_hazard(h.name),
            "category": _canonical_category(h.category),
            "score": h.score,
            "selectedSeverity": _SEVERITY.get(h.score, "low"),
            "selectedOptionText": h.option_text,
        }
        for h in parsed.hazards
    ]
    crew = [
        {
            "name": c.name,
            "riskScore": c.score,
            "hasHighRiskFactors": c.level.strip().lower() == "high",
            "showtime": c.show,
        }
        for c in parsed.crew
    ]
    return {
        "flightData": {
            "flightId": _deterministic_flight_id(unit_id, parsed.callsign, parsed.flight_date),
            "callsign": parsed.callsign,
            "aircraftCommander": parsed.aircraft_commander,
            "tailNumber": parsed.tail_number,
            "aircraftType": _LAYOUT["platform"],
            "missionType": "Training",
            "flightDate": flight_date_iso,
        },
        "unitData": {"unitId": unit_id},
        "riskData": {
            "totalScore": parsed.total_score,
            "riskTier": _risk_tier(parsed.total_score),
            "hazards": hazards,
        },
        "crewData": {"crewCount": len(crew), "crewMembers": crew},
        "approvalData": {
            "isApproved": bool(parsed.approver),
            "isBriefed": bool(parsed.approver),
            "submissionDate": flight_date_iso,
            "approver": parsed.approver,
        },
    }
