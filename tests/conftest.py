"""
Shared pytest fixtures for the ORM Dashboard API backend.

Each test gets a fresh in-memory SQLite database with all tables created via
Base.metadata.create_all. Session scope is per-function for full isolation.
"""

from __future__ import annotations

# ─── Test environment ────────────────────────────────────────────────────────
# Must be set BEFORE any `app.*` import so that pydantic-settings resolves
# to a safe local config. The production engine in app/database.py is built
# at module-import time; left to its default it would try to reach the dev
# Postgres URL from .env. Tests don't use the production engine (the `client`
# fixture overrides `get_db` to point at the per-test in-memory session) but
# the import-time `create_all` still runs against it.
import os
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("AUTH_ENABLED", "false")
os.environ.setdefault("ENVIRONMENT", "test")
# Deterministic pepper for HMAC-SHA-256 PII scrubbing during tests so the
# expected hash is reproducible across runs. Production sets this to a real
# secret via the Railway environment.
os.environ.setdefault("PII_HASH_PEPPER", "test-pepper-deterministic-7e8f2a")

import pytest
import pytest_asyncio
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


@pytest_asyncio.fixture
async def client(db_session):
    """Async ASGI test client with `get_db` overridden to use the per-test session.

    Uses httpx.AsyncClient + ASGITransport. starlette's sync TestClient is
    incompatible with httpx>=0.28 (the `app=` kwarg was removed), and
    ASGITransport only implements handle_async_request — so the integration
    layer is fundamentally async. Tests use `@pytest.mark.asyncio` + `await`.

    Importing `app.main` triggers create_all against the production engine;
    the env vars at module top make that a harmless in-memory SQLite, separate
    from this fixture's per-test engine. All API calls use the overridden
    session.
    """
    import httpx
    from app.main import app
    from app.database import get_db

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        try:
            yield c
        finally:
            app.dependency_overrides.pop(get_db, None)
