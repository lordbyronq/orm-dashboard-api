"""
IngestKey model: per-Unit bearer keys used by iPad devices to authenticate
their POST /api/v1/orm/submit calls. See ADR-0002.

One Unit may have many IngestKey rows over time, but only one with
is_active=True at any moment. Revoked keys are retained for audit.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String
from sqlalchemy.orm import relationship

from .base import Base


class IngestKey(Base):
    __tablename__ = "ingest_keys"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    unit_id = Column(String, ForeignKey("units.id"), nullable=False, index=True)

    # First 13 chars of the cleartext (e.g. "iuk_live_a1b2") for masked display.
    # Never enough to reconstruct the key.
    key_prefix = Column(String, nullable=False)

    # bcrypt hash of the full cleartext. Cleartext itself is never persisted.
    key_hash = Column(String, nullable=False)

    is_active = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    revoked_at = Column(DateTime, nullable=True)

    unit = relationship("Unit")
