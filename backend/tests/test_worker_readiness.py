"""Worker preflight and activation tests; never call a real provider."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app import ingestion_worker as worker


def fake_engine(revisions):
    connection = Mock()
    connection.execute.return_value.scalars.return_value.all.return_value = revisions
    engine = Mock()
    engine.connect.return_value = nullcontext(connection)
    return engine, connection


@pytest.mark.parametrize("revision", ["0016_fault_hardening", "0017_future"])
def test_preflight_checks_schema_without_claiming_jobs(monkeypatch, revision):
    monkeypatch.setattr(worker, "require_facebook_setup", lambda settings: None)
    engine, conn = fake_engine([revision])
    worker.check_worker_ready(engine, SimpleNamespace())
    assert conn.execute.call_count == 25
    assert str(conn.execute.call_args_list[0].args[0]) == "SELECT version_num FROM alembic_version"
    for call in conn.execute.call_args_list[1:]:
        assert str(call.args[0]).startswith("SELECT")
        assert "LIMIT" in str(call.args[0])


@pytest.mark.parametrize("revisions", [[], ["0001_baseline"], ["0002_comment_ingestion"], ["0003_comment_attachments"], ["0004_comment_versions"], ["0005_comment_filter_index"], ["0006_security_lifecycle"], ["0007_author_metadata"], ["0008_meta_rate_buckets"], ["0009_reconciliation"], ["0010_batch_foundation"], ["0011_webhook_inbox"], ["0012_private_media"], ["0013_processing_queue"], ["0014_analysis_runs"], ["0015_progress_statistics"], ["a", "b"]])
def test_preflight_rejects_old_or_invalid_revision(monkeypatch, revisions):
    monkeypatch.setattr(worker, "require_facebook_setup", lambda settings: None)
    engine, _ = fake_engine(revisions)
    with pytest.raises(RuntimeError, match="schema is incompatible"):
        worker.check_worker_ready(engine, SimpleNamespace())


def test_preflight_redacts_connection_errors(monkeypatch):
    monkeypatch.setattr(worker, "require_facebook_setup", lambda settings: None)
    engine = Mock()
    engine.connect.side_effect = RuntimeError("secret database URL")
    with pytest.raises(RuntimeError) as exc:
        worker.check_worker_ready(engine, SimpleNamespace())
    assert "secret" not in str(exc.value)


def test_check_mode_allowed_when_disabled_and_does_not_run_queue(monkeypatch):
    settings = SimpleNamespace(comment_ingestion_enabled=False)
    engine = Mock()
    check = Mock()
    process = Mock(side_effect=AssertionError("Must not claim"))
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "get_engine", lambda: engine)
    monkeypatch.setattr(worker, "check_worker_ready", check)
    monkeypatch.setattr(worker, "process_one_page", process)
    worker.run_worker(check_only=True)
    check.assert_called_once_with(engine, settings)
    process.assert_not_called()
    with pytest.raises(SystemExit, match="COMMENT_INGESTION_ENABLED"):
        worker.run_worker()
    assert check.call_count == 1


def test_invalid_provider_configuration_fails_cleanly(monkeypatch):
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(comment_ingestion_enabled=True))
    monkeypatch.setattr(worker, "get_engine", Mock())
    monkeypatch.setattr(worker, "check_worker_ready", Mock(side_effect=HTTPException(503, "sensitive")))
    with pytest.raises(SystemExit, match="Facebook backend configuration") as exc:
        worker.run_worker(check_only=True)
    assert "sensitive" not in str(exc.value)
