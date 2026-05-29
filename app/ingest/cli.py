"""CLI: bulk-ingest legacy EA-37B .xlsx worksheets.

Usage:
  python -m app.ingest <folder-or-file> --unit-id ea37b_55ecg [--dry-run] [--report out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..database import SessionLocal
from ..models import Unit
from .ingest_service import ingest_worksheet
from .parser import parse_worksheet
from .reconcile import reconcile

# app/ingest/cli.py -> parents: [0]=ingest [1]=app [2]=orm-dashboard-api [3]=repo root
_TEMPLATE = Path(__file__).resolve().parents[3] / "iORM" / "EA-37B-Template.json"


def _xlsx_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(p for p in target.glob("*.xlsx") if not p.name.startswith("~$"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ingest")
    parser.add_argument("target", type=Path, help="folder or single .xlsx file")
    parser.add_argument("--unit-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)

    files = _xlsx_files(args.target)
    if not files:
        print(f"No .xlsx files found at {args.target}", file=sys.stderr)
        return 2

    db = SessionLocal()
    results, errors, recon = [], [], []
    try:
        unit = db.query(Unit).filter(Unit.id == args.unit_id).first()
        if unit is None:
            print(f"Unknown unit_id {args.unit_id!r}", file=sys.stderr)
            return 2
        for f in files:
            try:
                parsed = parse_worksheet(f)
                if _TEMPLATE.exists():
                    recon.append({"file": f.name, **reconcile(parsed, _TEMPLATE)})
                if args.dry_run:
                    results.append({"file": f.name, "action": "dry-run", "callsign": parsed.callsign})
                    continue
                r = ingest_worksheet(db, f, unit)
                results.append({"file": f.name, **r})
            except Exception as exc:  # noqa: BLE001 — collect, don't abort batch
                errors.append({"file": f.name, "error": str(exc)})
    finally:
        db.close()

    print(f"\n{'DRY RUN' if args.dry_run else 'INGEST'}: {len(results)} ok, {len(errors)} errors")
    for r in results:
        print(f"  ✓ {r['file']}: {r.get('action')} {r.get('callsign', '')}".rstrip())
    for e in errors:
        print(f"  ✗ {e['file']}: {e['error']}")
    flagged = [m for blk in recon for m in blk.get("missing_from_template", [])]
    if flagged:
        print(f"\nReconciliation: {len(flagged)} scored rows not in template (see --report).")

    if args.report:
        args.report.write_text(json.dumps(
            {"results": results, "errors": errors, "reconciliation": recon}, indent=2
        ))
        print(f"Report written to {args.report}")

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
