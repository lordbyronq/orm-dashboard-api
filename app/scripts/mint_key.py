"""
CLI for minting a per-Unit ingest key.

Usage:
    python -m app.scripts.mint_key <unit_id>

Prints the cleartext key exactly once. Any previously-active key for the same
Unit is revoked. The cleartext is never persisted; only its bcrypt hash is.
"""

from __future__ import annotations

import sys

from app.database import SessionLocal
from app.auth.ingest_key import mint_ingest_key
from app.models import Unit


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    if len(args) != 2:
        print("Usage: python -m app.scripts.mint_key <unit_id>", file=sys.stderr)
        return 2

    unit_id = args[1].strip()
    if not unit_id:
        print("Error: <unit_id> must not be empty.", file=sys.stderr)
        return 2

    db = SessionLocal()
    try:
        unit = db.query(Unit).filter(Unit.id == unit_id).first()
        if unit is None:
            print(f"Error: no Unit with id '{unit_id}'.", file=sys.stderr)
            return 3

        record, cleartext = mint_ingest_key(db, unit_id=unit_id)

        # Snapshot the values we need to print BEFORE the session closes,
        # otherwise SQLAlchemy raises DetachedInstanceError on lazy attribute access.
        unit_name = unit.name
        key_id = record.id
        key_mask = record.key_prefix
        key_created_at = record.created_at.isoformat()
    finally:
        db.close()

    # Stdout: machine-readable cleartext on its own line.
    # Stderr: human-readable context.
    print(f"Minted ingest key for Unit '{unit_id}' ({unit_name}).", file=sys.stderr)
    print(f"  Key ID:   {key_id}", file=sys.stderr)
    print(f"  Mask:     {key_mask}…", file=sys.stderr)
    print(f"  Created:  {key_created_at}", file=sys.stderr)
    print("", file=sys.stderr)
    print("Cleartext (shown ONCE; provision to iPad now):", file=sys.stderr)
    print(cleartext)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
