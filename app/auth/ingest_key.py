"""
Per-Unit ingest key minting and verification.

Cleartext shape: "iuk_live_" + 32 URL-safe random characters.
Storage: bcrypt hash + a 13-char prefix for masked display. The cleartext
is shown to the caller exactly once by mint_ingest_key and never persisted.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Optional

import bcrypt
from sqlalchemy.orm import Session

from app.models import IngestKey, Unit

KEY_PREFIX = "iuk_live_"
KEY_RANDOM_LEN = 32
DISPLAY_PREFIX_LEN = 13  # len(KEY_PREFIX) + 4 chars of random part


def mint_ingest_key(db: Session, unit_id: str) -> tuple[IngestKey, str]:
    """Generate and persist a new ingest key for the given Unit.

    Any previously-active key for that Unit is revoked (kept in the table
    for audit, but marked is_active=False with a revoked_at timestamp).
    Returns the persisted IngestKey row and the cleartext. The cleartext is
    surfaced to the caller exactly once; only the bcrypt hash is stored.
    """
    # Revoke any existing active key for this Unit. Enforces one-active-per-Unit.
    now = datetime.utcnow()
    prior = (
        db.query(IngestKey)
        .filter(IngestKey.unit_id == unit_id, IngestKey.is_active == True)  # noqa: E712
        .all()
    )
    for key in prior:
        key.is_active = False
        key.revoked_at = now

    random_part = secrets.token_urlsafe(KEY_RANDOM_LEN)[:KEY_RANDOM_LEN]
    cleartext = f"{KEY_PREFIX}{random_part}"
    key_hash = bcrypt.hashpw(cleartext.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    record = IngestKey(
        unit_id=unit_id,
        key_prefix=cleartext[:DISPLAY_PREFIX_LEN],
        key_hash=key_hash,
        is_active=True,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record, cleartext


def verify_ingest_key(db: Session, plaintext: str) -> Optional[Unit]:
    """Resolve a plaintext key to its owning Unit, or None if no active key matches."""
    if not plaintext:
        return None

    plaintext_bytes = plaintext.encode("utf-8")
    active_keys = db.query(IngestKey).filter(IngestKey.is_active == True).all()  # noqa: E712

    for key in active_keys:
        if bcrypt.checkpw(plaintext_bytes, key.key_hash.encode("utf-8")):
            return key.unit
    return None
