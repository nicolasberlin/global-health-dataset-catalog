"""Workers persist partial results and complete expired jobs without external calls."""

from __future__ import annotations

import asyncio
import threading

import pytest
from app.api.routes.searches import get_search_progress
from app.auth.security import APIPrincipal
from app.db.connection import _require_database_pool
from app.workers.collection import worker as collection_worker
from app.workers.runtime import persisted_workers
from fastapi import Response
from helpers.collection import AcceptingPageClassifier, collect_record_page
from helpers.workflows import candidate_for, decision, wait_until

from collector.collection.contracts import ResolvedPage
from collector.config import CollectorConfig
from collector.models import DistributionCandidate, ValidationResult


@pytest.fixture
def clock(monkeypatch):
    values = [100.0]
    monkeypatch.setattr("collector.budget.monotonic", lambda: values[0])
    return values


def page(name="one", links=1):
    return ResolvedPage(
        url=f"https://example.org/datasets/{name}",
        title="Health data",
        discovery_method="test",
        distributions=tuple(
            DistributionCandidate(
                f"https://example.org/files/{name}-{index}.csv",
                "CSV",
                0.9,
            )
            for index in range(links)
        ),
    )


def available(distribution):
    return ValidationResult(distribution.url, distribution.url, "CSV", True, 200)


def collect(pages, *, validate=available, classifier=None, config=None):
    return collect_record_page(
        pages[0],
        validate=validate,
        classifier=classifier or AcceptingPageClassifier(),
        config=config or CollectorConfig(collection_max_duration_seconds=5),
    )


@pytest.mark.anyio
async def test_worker_keeps_slot_and_persists_partial_result_after_expiration(
    database,
    monkeypatch,
    clock,
):
    await database.init_database()
    candidate = await candidate_for(database)
    await database.complete_search_session(candidate["search_session_id"], "alice", origin="online")
    result = await database.complete_candidate_classification(candidate["id"], "alice", decision())
    job_id = result.collection.job["id"]
    other = await database.create_record_job("https://example.org/another")
    entered, release = threading.Event(), threading.Event()

    def validate(distribution):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            clock[0] += 1000
        return available(distribution)

    def collect_owned(_url, *, classifier, **options):
        return collect(
            [page("one", links=2)],
            validate=validate,
            config=CollectorConfig(collection_max_duration_seconds=5, max_distributions_saved=2),
        )

    # Stop a second job without making a provider call if the worker claims it after release.
    monkeypatch.setattr(
        collection_worker,
        "collect_repository_candidate_with_report",
        collect_owned,
    )
    async with persisted_workers(
        collection_worker.CollectionWorker(), concurrency=1, poll_interval=0.01
    ):
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            assert (await database.get_collection_job(other["id"]))["status"] == "pending"
            assert (await database.get_collection_job(job_id))["status"] == "running"
        finally:
            release.set()

        async def completed():
            return (await database.get_collection_job(job_id))["status"] == "done"

        await wait_until(completed)
    job = await database.get_collection_job(job_id)
    assert job["saved_count"] == 1 and job["outcome"] == "incomplete"
    assert job["errors"][0]["code"] == "collection_budget_exhausted"
    progress = await get_search_progress(
        candidate["search_session_id"], APIPrincipal("alice"), Response()
    )
    assert not progress.polling_required and progress.outcome == "incomplete"
    assert len(progress.dataset_ids) == 1
    async with _require_database_pool().connection() as connection:
        cursor = await connection.execute(
            "SELECT retry_round FROM collection_jobs WHERE id = %s", (job_id,)
        )
        assert (await cursor.fetchone())["retry_round"] == 0


@pytest.mark.anyio
async def test_expired_job_concludes_without_any_external_call(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    await database.init_database()
    candidate = await candidate_for(database)
    await database.complete_candidate_classification(candidate["id"], "alice", decision())
    async with _require_database_pool().connection() as connection:
        await connection.execute(
            "UPDATE collection_jobs SET collection_deadline_at = NOW() - INTERVAL '1 second'"
        )
    job = await database.claim_pending_collection_job()
    monkeypatch.setattr(
        "collector.collection.workflows.record.fetch_public_html",
        lambda *a, **kw: pytest.fail("fetch"),
    )
    monkeypatch.setattr(
        "collector.llm.client.HTTPJSONLLMClient._classify_request",
        lambda *a, **kw: pytest.fail("LLM"),
    )
    with ThreadPoolExecutor(1) as executor:
        await collection_worker.CollectionWorker().execute(job, executor)
    finished = await database.get_collection_job(job["id"])
    assert finished["status"] == "done" and finished["outcome"] == "incomplete"
    assert finished["errors"][0]["code"] == "collection_budget_exhausted"
    assert finished["analyzed_count"] == 0
