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
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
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


_BEARER_PREFIX = "Bearer "


async def require_ingest_key(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> Unit:
    """FastAPI dependency: verify an ingest key from ``Authorization: Bearer …``.

    Returns the Unit owning the verified key. Raises 401 if the header is
    missing, malformed, points at no active key, or points at a revoked key.
    """
    if not authorization or not authorization.startswith(_BEARER_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Ingest key required",
        )
    plaintext = authorization[len(_BEARER_PREFIX):].strip()
    if not plaintext:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Ingest key required",
        )
    unit = verify_ingest_key(db, plaintext)
    if unit is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid ingest key",
        )
    return unit
