"""Label-scanning parser for EA-37B ORM worksheets (.xlsx).

Scans column A by label (not fixed row numbers) so year-to-year row drift in
the worksheet template does not break extraction. Returns a neutral
``ParsedWorksheet`` dataclass consumed by ``payload_builder``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import openpyxl

_LAYOUT = json.loads((Path(__file__).parent / "worksheet_layout.json").read_text())

_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


@dataclass
class ParsedHazard:
    category: str
    name: str
    score: int
    option_text: Optional[str] = None


@dataclass
class ParsedCrew:
    name: str
    score: int
    level: str
    show: str = ""


@dataclass
class ParsedWorksheet:
    callsign: str = ""
    aircraft_commander: str = ""
    tail_number: str = ""
    itinerary: str = ""
    flight_date: Optional[datetime] = None
    total_score: int = 0
    approver: str = ""
    hazards: list[ParsedHazard] = field(default_factory=list)
    crew: list[ParsedCrew] = field(default_factory=list)


def _cell(ws, col: str, row: int):
    v = ws[f"{col}{row}"].value
    return v.strip() if isinstance(v, str) else v


def _find_label_row(ws, label: str, max_row: int) -> Optional[int]:
    """Return the row number in column A whose stripped text == label."""
    for r in range(1, max_row + 1):
        if _cell(ws, "A", r) == label:
            return r
    return None


def _first_score(ws, row: int) -> Optional[int]:
    """First populated score column (F..M) on a row, cast to int."""
    for col in _LAYOUT["scoreColumns"]:
        v = _cell(ws, col, row)
        if v is None or v == "":
            continue
        try:
            return int(float(v))
        except (ValueError, TypeError):
            return None
    return None


def _option_text(ws, row: int, score: int) -> Optional[str]:
    col = _LAYOUT["optionColumns"].get(str(score))
    if not col:
        return None
    v = _cell(ws, col, row)
    return str(v).replace("\n", " ").strip() if v not in (None, "") else None


def _parse_header(ws, max_row: int, result: ParsedWorksheet) -> None:
    labels = _LAYOUT["headerLabels"]
    # Header fields use a label-above-value layout: value is one row below label.
    cr = _find_label_row(ws, labels["callsign"], max_row)
    if cr:
        result.callsign = str(_cell(ws, "A", cr + 1) or "").strip()
    acr = _find_label_row(ws, labels["aircraftCommander"], max_row)
    if acr:
        result.aircraft_commander = str(_cell(ws, "A", acr + 1) or "").strip()
        result.tail_number = str(_cell(ws, "B", acr + 1) or "").strip()
    ir = _find_label_row(ws, labels["itinerary"], max_row)
    if ir:
        # Itinerary value sits to the left of the label in the sample layout (B3).
        result.itinerary = str(_cell(ws, "B", ir) or "").strip()


def _parse_hazards(ws, max_row: int, result: ParsedWorksheet) -> None:
    categories = set(_LAYOUT["categoryLabels"])
    current = None
    total_label = _LAYOUT["totalRowLabel"]
    for r in range(1, max_row + 1):
        label = _cell(ws, "A", r)
        if not isinstance(label, str) or not label.strip():
            continue
        label = label.strip()
        if label == total_label:
            result.total_score = _first_score(ws, r) or 0
            break
        if label in categories:
            current = label
            continue
        if current is None:
            continue
        score = _first_score(ws, r)
        if score is None:
            continue
        result.hazards.append(
            ParsedHazard(
                category=current,
                name=label,
                score=score,
                option_text=_option_text(ws, r, score),
            )
        )


def _parse_approver(ws, max_row: int) -> str:
    label = _LAYOUT["approvalLabel"]
    for r in range(1, max_row + 1):
        for col in ("E", "D"):
            if _cell(ws, col, r) == label:
                # Approver initials sit one column right of the label.
                nxt = "F" if col == "E" else "E"
                v = _cell(ws, nxt, r)
                return str(v).strip() if v not in (None, "") else ""
    return ""


def _parse_crew(ws, max_row: int) -> list[ParsedCrew]:
    cb = _LAYOUT["crewBlock"]
    header_row = None
    for r in range(1, max_row + 1):
        if _cell(ws, cb["nameColumn"], r) == cb["headerLabel"]:
            header_row = r
            break
    crew: list[ParsedCrew] = []
    if header_row is None:
        return crew
    for r in range(header_row + 1, max_row + 1):
        name = _cell(ws, cb["nameColumn"], r)
        if name in (None, ""):
            continue
        score = _cell(ws, cb["scoreColumn"], r)
        try:
            score_int = int(float(score)) if score not in (None, "") else 0
        except (ValueError, TypeError):
            score_int = 0
        crew.append(
            ParsedCrew(
                name=str(name).strip(),
                score=score_int,
                level=str(_cell(ws, cb["levelColumn"], r) or "").strip(),
                show=str(_cell(ws, cb["showColumn"], r) or "").strip(),
            )
        )
    return crew


def _date_from_filename(path: Path) -> Optional[datetime]:
    # Matches "14 FEB 25" or "14 FEB 2025" anywhere in the filename.
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{2,4})", path.name)
    if not m:
        return None
    day, mon, yr = m.group(1), m.group(2).upper(), m.group(3)
    if mon not in _MONTHS:
        return None
    year = int(yr)
    if year < 100:
        year += 2000
    try:
        return datetime(year, _MONTHS[mon], int(day))
    except ValueError:
        return None


def _resolve_date(ws, path: Path, max_row: int) -> Optional[datetime]:
    d = _date_from_filename(path)
    if d:
        return d
    cell_label = _LAYOUT["headerLabels"]["dateAccomplished"]
    row = _find_label_row(ws, cell_label, max_row)
    if row:
        v = _cell(ws, "B", row) or _cell(ws, "A", row + 1)
        if isinstance(v, datetime):
            return v
    return datetime.fromtimestamp(path.stat().st_mtime)


def parse_worksheet(path) -> ParsedWorksheet:
    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["Sheet1"] if "Sheet1" in wb.sheetnames else wb[wb.sheetnames[0]]
    max_row = ws.max_row
    result = ParsedWorksheet()

    _parse_header(ws, max_row, result)
    _parse_hazards(ws, max_row, result)
    result.approver = _parse_approver(ws, max_row)
    result.crew = _parse_crew(ws, max_row)
    result.flight_date = _resolve_date(ws, path, max_row)
    return result
