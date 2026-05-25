"""
PII Vault — stores HMAC-SHA-256 hashes of personally-identifying values that
have been scrubbed from the public flights / crew_members tables.

Privacy contract: this table is NEVER joined by /flights, /flights/{id},
/flights/{id}/history, /metrics/summary, or /risk-factors. Its purpose is
audit-only — a future ATO build with access to PII_HASH_PEPPER could replay
hashed values to recover an original PII if absolutely necessary, but the
public read paths must not be able to do so on accident.

To enforce that, NO SQLAlchemy relationship to Flight is declared here.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, String

from .base import Base


class PIIVault(Base):
    __tablename__ = "pii_vault"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    flight_id = Column(String, ForeignKey("flights.id"), nullable=False)
    # Logical field name on the source row, e.g. "aircraft_commander",
    # "tail_number", "crew_member_name".
    field_name = Column(String, nullable=False)
    # 64-hex HMAC-SHA-256(value, PII_HASH_PEPPER).
    hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("idx_pii_vault_flight_id", "flight_id"),
        Index("idx_pii_vault_field_name", "field_name"),
    )
