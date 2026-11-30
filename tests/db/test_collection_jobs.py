"""PostgreSQL collection jobs contracts."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.db import connection as db_connection
from app.db import serialization as db_serialization
from helpers.collection import mortality_dataset as _mortality_dataset
from helpers.inspection import stored_datasets
from helpers.persistence import (
    TEST_OWNER_ID,
    _accept_repository_candidate,
    _create_repository_candidate,
    _fetchall,
)

from collector.collection.service import collect_repository_candidate_with_report
from collector.collection.validation.distributions import validate_distribution
from collector.config import CollectorConfig
from collector.models import (
    CollectedDataset,
    CollectionReport,
    CollectionResult,
)

pytestmark = pytest.mark.anyio


async def test_shared_job_access_requires_an_explicit_authorized_association(database):
    await database.init_database()
    _, first = await _create_repository_candidate(database, owner_id="alice")
    _, second = await _create_repository_candidate(database, owner_id="bob")
    await _accept_repository_candidate(database, first["id"], "alice")
    await _accept_repository_candidate(database, second["id"], "bob")

    reservation = await database.reserve_repository_candidate_collection_job(first["id"], "alice")
    job_id = int(reservation.job["id"])
    assert await database.get_collection_job_for_owner(job_id, "alice") is not None
    # Even an accepted candidate at the same URL does not itself grant access.
    assert await database.get_collection_job_for_owner(job_id, "bob") is None
    with pytest.raises(ValueError, match="not found"):
        await database.reserve_repository_candidate_collection_job(second["id"], "mallory")

    shared = await database.reserve_repository_candidate_collection_job(second["id"], "bob")
    repeated = await database.reserve_repository_candidate_collection_job(second["id"], "bob")
    assert shared.job["id"] == repeated.job["id"] == job_id
    assert not shared.created and not repeated.created
    assert await database.get_collection_job_for_owner(job_id, "bob") is not None
    assert await database.get_collection_job_for_owner(job_id, "mallory") is None
    assert await database.get_collection_job_for_owner(999999, "alice") is None
    await database.mark_collection_job_error(job_id, "test failure")
    assert (await database.get_collection_job_for_owner(job_id, "bob"))["status"] == "error"
    links = await _fetchall(database, "SELECT * FROM collection_job_candidates")
    assert len(links) == 2


async def test_shared_job_reservation_serializes_two_owners_on_separate_connections(database):
    await database.init_database()
    candidates = []
    candidate_url = f"https://repository.example.org/datasets/concurrent-{uuid.uuid4().hex}"
    for owner in ("alice", "bob"):
        _, candidate = await _create_repository_candidate(
            database,
            owner_id=owner,
            url=candidate_url,
        )
        await _accept_repository_candidate(database, candidate["id"], owner)
        candidates.append((candidate["id"], owner))

    tasks = []
    try:
        async with db_connection._require_database_pool().connection() as blocker:
            async with blocker.transaction():
                # Force both real reservation transactions to wait for the same URL lock.
                await blocker.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (candidate_url,),
                )
                tasks = [
                    asyncio.create_task(
                        database.reserve_repository_candidate_collection_job(candidate_id, owner),
                    )
                    for candidate_id, owner in candidates
                ]

                async def wait_for_both_reservations():
                    while True:
                        cursor = await blocker.execute(
                            """
                            SELECT waiting.pid FROM pg_locks AS waiting
                            JOIN pg_locks AS held
                              ON held.locktype = waiting.locktype
                             AND held.database = waiting.database
                             AND held.classid = waiting.classid
                             AND held.objid = waiting.objid
                             AND held.objsubid = waiting.objsubid
                            WHERE waiting.locktype = 'advisory' AND NOT waiting.granted
                              AND held.pid = pg_backend_pid() AND held.granted
                            """,
                        )
                        waiting = await cursor.fetchall()
                        if len({row["pid"] for row in waiting}) == 2:
                            break
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_for_both_reservations(), timeout=5)
                assert all(not task.done() for task in tasks)

        reservations = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    assert sum(result.created for result in reservations) == 1
    assert len({result.job["id"] for result in reservations}) == 1
    jobs = await _fetchall(database, "SELECT id FROM collection_jobs")
    links = await _fetchall(database, "SELECT job_id, candidate_id FROM collection_job_candidates")
    assert len(jobs) == 1
    assert {row["candidate_id"] for row in links} == {item[0] for item in candidates}
    assert {row["job_id"] for row in links} == {jobs[0]["id"]}


async def test_reinitialization_preserves_jobs_and_owner_associations(database):
    await database.init_database()
    _, first = await _create_repository_candidate(database, owner_id="alice")
    _, second = await _create_repository_candidate(database, owner_id="bob")
    await _accept_repository_candidate(database, first["id"], "alice")
    await _accept_repository_candidate(database, second["id"], "bob")
    reservation = await database.reserve_repository_candidate_collection_job(first["id"], "alice")
    job_id = int(reservation.job["id"])
    original = await database.get_collection_job(job_id)

    await database.init_database()
    await database.init_database()

    assert await database.get_collection_job(job_id) == original
    assert (await database.get_collection_job_for_owner(job_id, "alice"))["status"] == "pending"
    assert await database.get_collection_job_for_owner(job_id, "bob") is None
    assert len(await _fetchall(database, "SELECT * FROM collection_jobs")) == 1
    assert len(await _fetchall(database, "SELECT * FROM repository_candidates")) == 2
    links = await _fetchall(database, "SELECT job_id, candidate_id FROM collection_job_candidates")
    assert [(row["job_id"], str(row["candidate_id"])) for row in links] == [
        (job_id, str(first["id"])),
    ]
    assert await _fetchall(database, "SELECT version FROM schema_migrations") == [
        {"version": 1},
    ]


async def test_collection_job_lifecycle(database):
    await database.init_database()

    job = await database.create_legacy_source_job("https://catalog.example.org/")

    assert job["id"] == 1
    assert job["source_url"] == "https://catalog.example.org/"
    assert job["status"] == "pending"
    assert job["saved_count"] == 0
    assert job["discovered_count"] == 0
    assert job["discovery_methods"] == []
    assert job["message"] == "Collection pending."

    running = await database.mark_collection_job_running(int(job["id"]))
    assert running["status"] == "running"
    assert running["message"] == "Collection in progress."

    done = await database.mark_collection_job_done(
        int(job["id"]),
        3,
        CollectionReport(
            discovered_count=20,
            analyzed_count=5,
            accepted_count=3,
            rejected_count=2,
            invalid_distribution_count=1,
            discovery_methods=("ckan", "sitemap"),
        ),
    )
    assert done["status"] == "done"
    assert done["saved_count"] == 3
    assert done["discovered_count"] == 20
    assert done["analyzed_count"] == 5
    assert done["accepted_count"] == 3
    assert done["rejected_count"] == 2
    assert done["invalid_distribution_count"] == 1
    assert done["discovery_methods"] == ["ckan", "sitemap"]
    assert done["message"] == "3 dataset(s) saved."
    assert done["finished_at"] != ""

    fetched = await database.get_collection_job(int(job["id"]))
    assert fetched == done


async def test_automatic_collection_reservation_reuses_active_job_and_saved_result(
    database,
):
    await database.init_database()
    _, candidate = await _create_repository_candidate(database)
    accepted = await _accept_repository_candidate(database, candidate["id"])

    reservations = await asyncio.gather(
        *(
            database.reserve_repository_candidate_collection_job(
                accepted["id"],
                TEST_OWNER_ID,
            )
            for _ in range(4)
        )
    )
    first = next(reservation for reservation in reservations if reservation.created)
    duplicate_pending = next(reservation for reservation in reservations if not reservation.created)

    assert sum(reservation.created for reservation in reservations) == 1
    assert {reservation.job["id"] for reservation in reservations} == {first.job["id"]}
    assert first.created is True
    assert first.already_collected is False
    assert first.job is not None
    assert duplicate_pending.created is False
    assert duplicate_pending.job == first.job

    job_id = int(first.job["id"])
    await database.mark_collection_job_running(job_id)
    duplicate_running = await database.reserve_repository_candidate_collection_job(
        accepted["id"],
        TEST_OWNER_ID,
    )

    assert duplicate_running.created is False
    assert duplicate_running.job is not None
    assert duplicate_running.job["id"] == job_id
    assert duplicate_running.job["status"] == "running"

    completed = await database.complete_collection_job(
        job_id,
        CollectionResult(datasets=[_mortality_dataset()]),
    )
    already_saved = await database.reserve_repository_candidate_collection_job(
        accepted["id"],
        TEST_OWNER_ID,
    )

    assert completed["status"] == "done"
    assert completed["saved_count"] == 1
    assert already_saved.already_collected is True
    assert already_saved.created is False
    assert already_saved.job is None

    jobs = await _fetchall(
        database,
        "SELECT id FROM collection_jobs WHERE repository_candidate_id = %s",
        (accepted["id"],),
    )
    assert len(jobs) == 1


async def test_repository_candidate_collection_uses_persisted_url(
    database,
):
    await database.init_database()
    _, candidate = await _create_repository_candidate(
        database,
        url="https://repository.example.org/datasets/mortality?id=1&utm_source=a",
    )
    accepted = await _accept_repository_candidate(database, candidate["id"])

    reservation = await database.reserve_repository_candidate_collection_job(
        accepted["id"],
        TEST_OWNER_ID,
    )

    assert reservation.created is True
    assert reservation.job["source_url"] == (
        "https://repository.example.org/datasets/mortality?id=1"
    )
    assert reservation.job["kind"] == "repository_candidate"
    assert reservation.job["repository_candidate_id"] == accepted["id"]


async def test_repository_collection_deduplicates_url_across_searches(database):
    await database.init_database()
    candidate_url = "https://repository.example.org/datasets/shared"
    _, first_candidate = await _create_repository_candidate(
        database,
        query="first query",
        url=candidate_url,
    )
    _, second_candidate = await _create_repository_candidate(
        database,
        query="second query",
        url=candidate_url,
    )
    first = await _accept_repository_candidate(database, first_candidate["id"])
    second = await _accept_repository_candidate(database, second_candidate["id"])

    reservations = await asyncio.gather(
        database.reserve_repository_candidate_collection_job(first["id"], TEST_OWNER_ID),
        database.reserve_repository_candidate_collection_job(second["id"], TEST_OWNER_ID),
    )

    assert sum(reservation.created for reservation in reservations) == 1
    assert {reservation.job["id"] for reservation in reservations} == {reservations[0].job["id"]}


async def test_restart_preserves_pending_and_fails_only_running_jobs(database):
    await database.init_database()
    pending = await database.create_legacy_source_job("https://repository.example.org/pending")
    running = await database.create_legacy_source_job("https://repository.example.org/running")
    await database.mark_collection_job_running(int(running["id"]))

    assert await database.mark_interrupted_collection_jobs_error() == 1
    assert await database.mark_interrupted_collection_jobs_error() == 0
    queued = await database.get_collection_job(pending["id"])
    interrupted = await database.get_collection_job(running["id"])
    assert queued["status"] == "pending"
    assert queued["finished_at"] == ""
    assert interrupted["status"] == "error"
    assert interrupted["error"] == "Collection interrupted by application restart."
    assert interrupted["finished_at"] != ""


@pytest.mark.parametrize("terminal_state", ["empty", "error"])
async def test_automatic_collection_reservation_retries_after_terminal_job(
    database,
    terminal_state,
):
    await database.init_database()
    candidate_url = f"https://repository.example.org/datasets/{terminal_state}"
    _, candidate = await _create_repository_candidate(database, url=candidate_url)
    accepted = await _accept_repository_candidate(database, candidate["id"])
    first = await database.reserve_repository_candidate_collection_job(
        accepted["id"],
        TEST_OWNER_ID,
    )
    assert first.job is not None
    first_job_id = int(first.job["id"])

    if terminal_state == "empty":
        await database.mark_collection_job_running(first_job_id)
        completed = await database.complete_collection_job(
            first_job_id,
            CollectionResult(),
        )
        assert completed["status"] == "done"
        assert completed["saved_count"] == 0
    else:
        failed = await database.mark_collection_job_error(
            first_job_id,
            "network failure",
        )
        assert failed["status"] == "error"

    retry = await database.reserve_repository_candidate_collection_job(
        accepted["id"],
        TEST_OWNER_ID,
    )

    assert retry.created is True
    assert retry.job is not None
    assert retry.job["id"] != first_job_id
    assert retry.job["status"] == "pending"

    attempts = await _fetchall(
        database,
        """
        SELECT id, status, saved_count, error
        FROM collection_jobs
        WHERE repository_candidate_id = %s
        ORDER BY id
        """,
        (accepted["id"],),
    )
    assert len(attempts) == 2
    assert attempts[0]["id"] == first_job_id
    assert attempts[0]["status"] == ("done" if terminal_state == "empty" else "error")
    assert attempts[0]["saved_count"] == 0
    assert attempts[0]["error"] == ("" if terminal_state == "empty" else "network failure")
    assert attempts[1]["id"] == retry.job["id"]
    assert attempts[1]["status"] == "pending"


async def test_complete_collection_job_saves_refined_distribution_formats(database):
    from collector.collection.eligibility.models import PageClassification
    from collector.models import HTTPProbe
    from collector.network.fetch import FetchedPage

    await database.init_database()
    candidate_url = "https://catalog.example.org/datasets/mortality"
    resource_url = "https://catalog.example.org/api/mortality"

    class AcceptingClassifier:
        def classify(self, page, distributions):
            assert {item.format for item in distributions} == {"API", "JSON"}
            return PageClassification(accepted=True, dataset_signals={"source": "test"})

    def fake_fetch_html(url):
        return FetchedPage(
            url=url,
            final_url=url,
            status_code=200,
            content_type="text/html",
            html=f"""
                <html><head><title>Mortality health data</title>
                <script type="application/ld+json">
                {{"@type": "Dataset", "distribution": {{
                    "contentUrl": "{resource_url}", "encodingFormat": "application/json"
                }}}}
                </script></head><body>
                <a href="{resource_url}">API export</a>
                </body></html>
            """,
        )

    def fake_probe(url, **kwargs):
        return HTTPProbe(
            url=url,
            final_url=url,
            status_code=200,
            headers={"content-type": "application/json"},
            body_sample=b'{"data": [{"value": 10}]}',
        )

    collection_result = collect_repository_candidate_with_report(
        candidate_url,
        config=CollectorConfig(max_distributions_saved=2),
        fetch_html=fake_fetch_html,
        validate=lambda candidate: validate_distribution(candidate, probe=fake_probe),
        classifier=AcceptingClassifier(),
    )
    job = await database.create_legacy_source_job(candidate_url)
    await database.mark_collection_job_running(job["id"])
    completed = await database.complete_collection_job(job["id"], collection_result)

    assert completed["status"] == "done"
    assert completed["saved_count"] == 1
    saved = (await stored_datasets(database))[0]
    assert len(saved.distributions) == len(saved.validation_results) == 1
    assert saved.distributions[0].format == saved.validation_results[0].format == "JSON"
    assert saved.distributions[0].url == saved.validation_results[0].url == resource_url
    assert saved.validation_results[0].ok is True
    assert saved.distributions[0].last_checked_at


async def test_complete_collection_job_rolls_back_datasets_when_one_save_fails(database):
    await database.init_database()

    source_url = "https://catalog.example.org/"
    job = await database.create_legacy_source_job(source_url)
    job_id = int(job["id"])
    await database.mark_collection_job_running(job_id)

    valid_dataset = _mortality_dataset()
    invalid_dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/invalid-signals",
        title="Invalid signals dataset",
        description="Dataset with non-serializable signals.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={"invalid": object()},
        distributions=[],
    )

    with pytest.raises(db_serialization.StoredJSONError):
        await database.complete_collection_job(
            job_id,
            CollectionResult(
                datasets=[valid_dataset, invalid_dataset],
                report=CollectionReport(discovered_count=2, analyzed_count=2),
            ),
        )

    assert await stored_datasets(database) == []
    assert (await database.get_collection_job(job_id))["status"] == "running"


async def test_complete_collection_job_uses_source_url_from_job(database):
    await database.init_database()

    source_url = "https://job-source.example.org/"
    job = await database.create_legacy_source_job(source_url)
    job_id = int(job["id"])
    await database.mark_collection_job_running(job_id)

    completed = await database.complete_collection_job(
        job_id,
        CollectionResult(datasets=[_mortality_dataset()]),
    )

    collected = (await stored_datasets(database))[0]
    observations = await database.list_dataset_discovery_observations(collected.database_id)
    assert completed["status"] == "done"
    assert collected.source_url == source_url
    assert observations[0]["source_url"] == source_url
    assert observations[0]["collection_job_id"] == job_id


async def test_collection_job_status_transitions_are_guarded(database):
    await database.init_database()

    job = await database.create_legacy_source_job("https://catalog.example.org/")
    job_id = int(job["id"])

    assert await database.mark_collection_job_done(job_id, 1) is None
    assert (await database.get_collection_job(job_id))["status"] == "pending"

    running = await database.mark_collection_job_running(job_id)
    assert running["status"] == "running"

    done = await database.mark_collection_job_done(job_id, 1)
    assert done["status"] == "done"

    assert await database.mark_collection_job_running(job_id) is None
    assert await database.mark_collection_job_error(job_id, "late failure") is None
    assert (await database.get_collection_job(job_id))["status"] == "done"

    failed_job = await database.create_legacy_source_job("https://catalog.example.org/fail")
    failed_job_id = int(failed_job["id"])

    failed = await database.mark_collection_job_error(failed_job_id, "startup failure")
    assert failed["status"] == "error"

    assert await database.mark_collection_job_running(failed_job_id) is None
    assert await database.mark_collection_job_done(failed_job_id, 1) is None
    assert (await database.get_collection_job(failed_job_id))["status"] == "error"


async def test_collection_job_records_errors(database):
    await database.init_database()

    job = await database.create_legacy_source_job("https://catalog.example.org/")
    failed = await database.mark_collection_job_error(int(job["id"]), "network timeout")

    assert failed["status"] == "error"
    assert failed["message"] == "Collection failed."
    assert failed["error"] == "network timeout"
    assert failed["finished_at"] != ""
