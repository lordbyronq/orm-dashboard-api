from pathlib import Path
import json
import tempfile

from app.ingest.parser import parse_worksheet, ParsedWorksheet, ParsedHazard
from app.ingest.reconcile import reconcile

FIXTURE = Path(__file__).parent / "fixtures" / "sample EA-37B 14 FEB 25 TRON42.xlsx"


def _template_without_consecutive_fdps():
    """A minimal template JSON lacking the Consecutive FDPs question."""
    data = {
        "flightQuestions": [
            {"category": "Mission Planning", "questions": [
                {"text": "Mission"}, {"text": "Airspace/Airfield"},
            ]},
            {"category": "Environment", "questions": [
                {"text": "Turbulence"}, {"text": "Crosswinds (knots)"},
                {"text": "Night Departures/Arrivals"},
            ]},
        ]
    }
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(data, f)
    f.close()
    return Path(f.name)


def test_reconcile_flags_missing_hazard():
    parsed = parse_worksheet(FIXTURE)
    report = reconcile(parsed, _template_without_consecutive_fdps())
    missing = {m["hazard"] for m in report["missing_from_template"]}
    # A scored row not present in the template is reported (e.g. Touch and Go).
    assert "Touch and Go Training" in missing


def test_reconcile_reports_alias_normalization():
    # Build a worksheet whose scored rows DO exercise both alias paths. (In the
    # real sample, the Human-category and Night-Departures rows happen to carry
    # no score, so they are never ingested and never aliased.)
    long_night = "Night Departures/Arrivals (not including multiple IFR/VFR patterns)"
    parsed = ParsedWorksheet(
        callsign="TEST 01",
        hazards=[ParsedHazard(category="Human", name=long_night, score=1)],
    )
    report = reconcile(parsed, _template_without_consecutive_fdps())
    aliased_from = {a["from"] for a in report["aliased"]}
    assert "Human" in aliased_from  # category alias applied
    assert long_night in aliased_from  # hazard alias applied


def test_real_template_has_consecutive_fdps():
    tpl = Path(__file__).resolve().parents[2] / "iORM" / "EA-37B-Template.json"
    data = json.loads(tpl.read_text())
    mp = next(c for c in data["flightQuestions"] if c["category"] == "Mission Planning")
    texts = [q["text"] for q in mp["questions"]]
    assert "Consecutive FDPs (≥ 12 hrs)" in texts
    orders = [q["order"] for q in mp["questions"]]
    assert orders == sorted(orders)  # contiguous, ascending
    assert len(set(q["id"] for q in mp["questions"])) == len(mp["questions"])  # unique ids
