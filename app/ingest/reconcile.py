"""Diff a parsed worksheet's hazard names against EA-37B-Template.json.

The worksheet is treated as the authoritative source. Any scored row that does
not map to a template question (after alias normalization) is reported so the
template can be reconciled on our end rather than silently dropped.
"""
from __future__ import annotations

import json
from pathlib import Path

from .parser import ParsedWorksheet

_LAYOUT = json.loads((Path(__file__).parent / "worksheet_layout.json").read_text())


def _template_hazard_names(template_path) -> set[str]:
    data = json.loads(Path(template_path).read_text())
    names: set[str] = set()
    for cat in data.get("flightQuestions", []):
        for q in cat.get("questions", []):
            t = q.get("text") or q.get("label")
            if t:
                names.add(t.strip())
    return names


def reconcile(parsed: ParsedWorksheet, template_path) -> dict:
    template_names = _template_hazard_names(template_path)
    hazard_aliases = _LAYOUT["hazardAliases"]
    category_aliases = _LAYOUT["categoryAliases"]

    missing = []
    aliased = []
    for h in parsed.hazards:
        canonical = hazard_aliases.get(h.name, h.name)
        if canonical != h.name:
            aliased.append({"from": h.name, "to": canonical, "kind": "hazard"})
        if canonical not in template_names:
            missing.append({"hazard": h.name, "category": h.category, "score": h.score})

    seen_cats = {h.category for h in parsed.hazards}
    for cat in seen_cats:
        if cat in category_aliases:
            aliased.append({"from": cat, "to": category_aliases[cat], "kind": "category"})

    return {
        "missing_from_template": missing,
        "aliased": aliased,
        "hazard_count": len(parsed.hazards),
    }
