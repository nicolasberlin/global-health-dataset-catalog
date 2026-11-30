"""Persistence retries retain ownership without repeating external execution."""

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from app.workers import runtime as workers
from app.workers import sql_retries
from app.workers.classification import worker as classification_worker
from app.workers.collection import worker as collection_worker
from helpers.workers import StubWorker, execute_worker
from psycopg import InterfaceError, OperationalError
from psycopg.errors import (
    DeadlockDetected,
    DiskFull,
    LockNotAvailable,
    QueryCanceled,
    SerializationFailure,
)
from psycopg_pool import PoolTimeout

from collector import observability
from collector.models import CollectionResult

pytestmark = pytest.mark.anyio
VERSION = datetime(2026, 9, 25, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "failure",
    [
        OperationalError,
        InterfaceError,
        PoolTimeout,
        SerializationFailure,
        DeadlockDetected,
        LockNotAvailable,
    ],
)
async def test_transient_persistence_retries_until_success(failure):
    operation = AsyncMock(side_effect=[failure("outage"), failure("outage"), "saved"])
    assert await sql_retries.persist_with_retry(operation, initial_delay=0) == "saved"
    assert operation.await_count == 3


@pytest.mark.parametrize("failure", [RuntimeError, ValueError, DiskFull, QueryCanceled])
async def test_permanent_errors_do_not_loop(failure):
    operation = AsyncMock(side_effect=failure("permanent"))
    with pytest.raises(failure):
        await sql_retries.persist_with_retry(operation, initial_delay=0)
    assert operation.await_count == 1


async def test_ownership_loss_is_never_retried_even_for_terminal_persistence():
    from app.db.execution.application_lock import ApplicationLockLost

    operation = AsyncMock(side_effect=ApplicationLockLost("Superseded runtime."))
    with pytest.raises(ApplicationLockLost):
        await sql_retries.persist_with_retry(operation, initial_delay=0, retry_unexpected=True)
    operation.assert_awaited_once()


async def test_persistence_backoff_is_capped(monkeypatch):
    pause = AsyncMock()
    monkeypatch.setattr(sql_retries.asyncio, "sleep", pause)
    jitter = Mock(side_effect=lambda low, high: high)
    monkeypatch.setattr(sql_retries.random, "uniform", jitter)
    operation = AsyncMock(side_effect=[OperationalError("offline")] * 7 + ["saved"])
    assert await sql_retries.persist_with_retry(operation) == "saved"
    delays = [call.args[0] for call in pause.await_args_list]
    assert delays == [1, 2, 4, 8, 16, 30, 30]
    assert [call.args for call in jitter.call_args_list] == [(d / 2, d) for d in delays]


async def test_persistence_wait_is_cancellable():
    attempted = asyncio.Event()

    async def unavailable():
        attempted.set()
        raise OperationalError("offline")

    task = asyncio.create_task(sql_retries.persist_with_retry(unavailable))
    await attempted.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_acquisition_logging_skips_idle_polls_but_reports_retries(monkeypatch):
    events = Mock()
    monkeypatch.setattr(sql_retries, "emit_event", events)
    await sql_retries.persist_with_retry(
        AsyncMock(return_value=None), log_operation=False, event_sink=events
    )
    events.assert_not_called()
    await sql_retries.persist_with_retry(
        AsyncMock(side_effect=[OperationalError("offline"), None]),
        initial_delay=0,
        log_operation=False,
        event_sink=events,
    )
    assert [call.args[0] for call in events.call_args_list] == ["persistence_retry"]


async def test_consumer_keeps_slot_until_terminal_write_recovers(monkeypatch):
    stop, blocked, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    claims = 0
    writes = 0

    async def claim(*, claim_token):
        nonlocal claims
        claims += 1
        if claims == 1:
            return {
                "id": 1,
                "kind": "repository_candidate",
                "source_url": "https://example.org",
                "updated_at": VERSION.isoformat(),
            }
        stop.set()
        return None

    async def complete(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 1:
            raise OperationalError("offline")
        blocked.set()
        await release.wait()

    compute = Mock(return_value=CollectionResult())
    monkeypatch.setattr(collection_worker, "collect_repository_candidate_with_report", compute)
    monkeypatch.setattr(collection_worker, "build_default_page_classifier", Mock())
    monkeypatch.setattr(collection_worker, "PostgresVoteStore", Mock())
    monkeypatch.setattr(collection_worker, "complete_collection_job", complete)
    monkeypatch.setattr(
        collection_worker,
        "persist_with_retry",
        partial(sql_retries.persist_with_retry, initial_delay=0),
    )
    with ThreadPoolExecutor(1) as executor:
        task = asyncio.create_task(
            workers._consume(
                stop,
                executor,
                0.001,
                StubWorker(claim=claim, execute=collection_worker.CollectionWorker().execute),
            )
        )
        try:
            await asyncio.wait_for(blocked.wait(), 2)
            assert claims == 1
            release.set()
            await asyncio.wait_for(task, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    compute.assert_called_once()
    assert writes == 2
    assert claims == 2


@pytest.mark.parametrize("kind", ["collection", "classification"])
@pytest.mark.parametrize("stage", ["success", "execution_error", "permanent_finalization_error"])
async def test_workers_retry_only_persistence(monkeypatch, kind, stage, caplog):
    monkeypatch.setattr(observability.logger, "propagate", True)
    caplog.set_level(logging.INFO, logger="collector.operations")
    module = collection_worker if kind == "collection" else classification_worker
    monkeypatch.setattr(
        module, "persist_with_retry", partial(sql_retries.persist_with_retry, initial_delay=0)
    )
    monkeypatch.setattr(module, "PostgresVoteStore", Mock())

    def execute(*args, **kwargs):
        observability.emit_event("test_execution", outcome="success")
        if stage == "execution_error":
            raise RuntimeError("secret-execution-error")
        return CollectionResult() if kind == "collection" else object()

    compute = Mock(side_effect=execute)
    complete = AsyncMock(
        side_effect=(
            [OperationalError("offline"), None]
            if stage == "success"
            else RuntimeError("invalid result")
        )
    )
    fail = AsyncMock(side_effect=[PoolTimeout("offline"), OperationalError("offline"), None])
    if kind == "collection":
        monkeypatch.setattr(module, "build_default_page_classifier", Mock())
        monkeypatch.setattr(module, "collect_repository_candidate_with_report", compute)
        monkeypatch.setattr(module, "complete_collection_job", complete)
        monkeypatch.setattr(module, "mark_collection_job_error", fail)
        item = {
            "id": 1,
            "kind": "repository_candidate",
            "source_url": "https://example.org",
            "updated_at": VERSION.isoformat(),
        }
        run = partial(execute_worker, module)
    else:
        monkeypatch.setattr(module, "_classify", compute)
        monkeypatch.setattr(module, "complete_candidate_classification", complete)
        monkeypatch.setattr(module, "fail_candidate_classification", fail)
        item = {
            "id": UUID("00000000-0000-0000-0000-000000000001"),
            "owner_id": "alice",
            "updated_at": VERSION.isoformat(),
        }
        run = partial(execute_worker, module)
    with ThreadPoolExecutor(1) as executor:
        await run(item, executor)
    compute.assert_called_once()
    assert complete.await_count == (2 if stage == "success" else int(stage != "execution_error"))
    assert fail.await_count == (0 if stage == "success" else 3)
    for call in complete.await_args_list + fail.await_args_list:
        assert call.kwargs["expected_updated_at"] == VERSION

    records = [json.loads(r.message) for r in caplog.records if r.name == "collector.operations"]
    assert records[0]["event"] == f"{kind}_started"
    assert records[-1]["event"] == f"{kind}_finished"
    assert records[-1]["outcome"] == ("success" if stage == "success" else "failed")
    assert records[-1]["duration_seconds"] >= 0
    id_field = "job_id" if kind == "collection" else "candidate_id"
    expected_id = item["id"] if kind == "collection" else str(item["id"])
    assert all(r[id_field] == expected_id for r in records)
    assert "secret-execution-error" not in caplog.text


@pytest.mark.parametrize("kind", ["collection", "classification"])
async def test_logging_failure_cannot_fail_worker(monkeypatch, kind):
    module = collection_worker if kind == "collection" else classification_worker
    monkeypatch.setattr(observability.logger, "info", Mock(side_effect=RuntimeError("broken")))
    monkeypatch.setattr(module, "PostgresVoteStore", Mock())
    complete = AsyncMock()
    fail = AsyncMock()
    item = {
        "id": 1,
        "owner_id": "alice",
        "kind": "repository_candidate",
        "source_url": "https://example.org",
        "updated_at": VERSION.isoformat(),
    }
    if kind == "collection":
        monkeypatch.setattr(module, "build_default_page_classifier", Mock())
        monkeypatch.setattr(
            module,
            "collect_repository_candidate_with_report",
            Mock(return_value=CollectionResult()),
        )
        monkeypatch.setattr(module, "complete_collection_job", complete)
        monkeypatch.setattr(module, "mark_collection_job_error", fail)
        run = partial(execute_worker, module)
    else:
        monkeypatch.setattr(module, "_classify", Mock(return_value=object()))
        monkeypatch.setattr(module, "complete_candidate_classification", complete)
        monkeypatch.setattr(module, "fail_candidate_classification", fail)
        run = partial(execute_worker, module)
    with ThreadPoolExecutor(1) as executor:
        await run(item, executor)
    complete.assert_awaited_once()
    fail.assert_not_awaited()
