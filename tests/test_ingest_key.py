"""
Tests for the per-Unit ingest key model and verification helpers.

Specification: PRD-INTEGRATION D-3, ADR-0002, Kanban BE-1.
"""

from __future__ import annotations

import io
import sys

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.auth.ingest_key import mint_ingest_key, verify_ingest_key
from app.models import Unit


def test_verify_returns_unit_for_active_key(db_session: Session, sample_unit: Unit):
    """A freshly minted key verifies to its owning Unit."""
    _record, cleartext = mint_ingest_key(db_session, unit_id=sample_unit.id)

    resolved = verify_ingest_key(db_session, cleartext)

    assert resolved is not None
    assert resolved.id == sample_unit.id


def test_verify_returns_none_for_unknown_plaintext(db_session: Session, sample_unit: Unit):
    """An unrelated plaintext that was never minted does not verify."""
    mint_ingest_key(db_session, unit_id=sample_unit.id)

    resolved = verify_ingest_key(db_session, "iuk_live_thisWasNeverMinted0000000000000000")

    assert resolved is None


def test_verify_returns_none_for_empty_plaintext(db_session: Session, sample_unit: Unit):
    """Empty or whitespace plaintext never resolves to a Unit."""
    mint_ingest_key(db_session, unit_id=sample_unit.id)

    assert verify_ingest_key(db_session, "") is None


def test_minting_a_new_key_revokes_the_prior_active_key(db_session: Session, sample_unit: Unit):
    """A Unit may have only one active key at a time; minting a new one revokes the old."""
    _r1, old_cleartext = mint_ingest_key(db_session, unit_id=sample_unit.id)
    _r2, new_cleartext = mint_ingest_key(db_session, unit_id=sample_unit.id)

    # Old key no longer verifies; new key does.
    assert verify_ingest_key(db_session, old_cleartext) is None
    assert verify_ingest_key(db_session, new_cleartext) is not None


def test_verify_resolves_correct_unit_across_multiple_active_keys(db_session: Session, sample_unit: Unit):
    """When multiple Units each have an active key, verify resolves each to the right Unit.
    This exercises iteration across stored active hashes."""
    second_unit = Unit(id="ec130h_55ecg", name="55th ECG EC-130H")
    db_session.add(second_unit)
    db_session.commit()

    _, key_for_first = mint_ingest_key(db_session, unit_id=sample_unit.id)
    _, key_for_second = mint_ingest_key(db_session, unit_id=second_unit.id)

    resolved_first = verify_ingest_key(db_session, key_for_first)
    resolved_second = verify_ingest_key(db_session, key_for_second)

    assert resolved_first is not None and resolved_first.id == sample_unit.id
    assert resolved_second is not None and resolved_second.id == second_unit.id


def test_persisted_record_does_not_store_cleartext(db_session: Session, sample_unit: Unit):
    """The cleartext is never persisted; only a bcrypt hash + a 13-char display prefix."""
    record, cleartext = mint_ingest_key(db_session, unit_id=sample_unit.id)

    # The hash column must not be the cleartext.
    assert record.key_hash != cleartext
    # bcrypt hashes have a recognizable shape.
    assert record.key_hash.startswith("$2")
    # The display prefix is short and is the literal first 13 chars of the cleartext.
    assert len(record.key_prefix) == 13
    assert cleartext.startswith(record.key_prefix)
    # The full cleartext cannot be reconstructed from the prefix alone.
    assert len(cleartext) > len(record.key_prefix)


def test_cli_mint_key_round_trips_with_verify(db_engine, sample_unit: Unit, monkeypatch, capsys):
    """`python -m app.scripts.mint_key <unit_id>` prints a cleartext that verifies."""
    from app.scripts import mint_key as cli_module

    test_session_factory = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(cli_module, "SessionLocal", test_session_factory)

    exit_code = cli_module.main(["mint_key", sample_unit.id])
    assert exit_code == 0

    captured = capsys.readouterr()
    # The cleartext is on stdout (its own line, for piping).
    cleartext = captured.out.strip().splitlines()[-1]
    assert cleartext.startswith("iuk_live_")

    # And it verifies via a fresh session bound to the same engine.
    verifier_session = test_session_factory()
    try:
        resolved = verify_ingest_key(verifier_session, cleartext)
        assert resolved is not None
        assert resolved.id == sample_unit.id
    finally:
        verifier_session.close()


def test_cli_mint_key_rejects_unknown_unit(db_engine, monkeypatch, capsys):
    """The CLI exits non-zero if the Unit does not exist."""
    from app.scripts import mint_key as cli_module

    test_session_factory = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(cli_module, "SessionLocal", test_session_factory)

    exit_code = cli_module.main(["mint_key", "nonexistent_unit"])
    assert exit_code == 3
