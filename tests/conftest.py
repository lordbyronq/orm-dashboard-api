"""
Shared pytest fixtures for the ORM Dashboard API backend.

Each test gets a fresh in-memory SQLite database with all tables created via
Base.metadata.create_all. Session scope is per-function for full isolation.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import bcrypt
from app.models import Base, Unit


@pytest.fixture(autouse=True)
def _fast_bcrypt(monkeypatch):
    """Speed up tests by using bcrypt rounds=4 (the minimum legal value).
    Production code calls bcrypt.gensalt() with the default rounds (12).
    Only the test process is patched; verification still uses real bcrypt internals."""
    real_gensalt = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda rounds=4: real_gensalt(rounds=4))


@pytest.fixture
def db_engine():
    """Fresh in-memory SQLite engine, schema created from Base.metadata."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(db_engine) -> Session:
    """Per-test database session bound to the in-memory engine."""
    TestSession = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    session = TestSession()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def sample_unit(db_session: Session) -> Unit:
    """A persisted Unit ready for foreign-key references."""
    unit = Unit(id="ea37b_55ecg", name="55th Electronic Combat Group")
    db_session.add(unit)
    db_session.commit()
    db_session.refresh(unit)
    return unit
