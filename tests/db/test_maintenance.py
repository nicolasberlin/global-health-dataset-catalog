"""PostgreSQL maintenance regressions."""

import pytest
from app.db.classification.voting.runs import prepare_vote_run
from app.db.classification.voting.votes import claim_vote, finish_vote
from app.db.collection.traces.writing import write_collection_trace
from app.db.maintenance import RetentionPolicy, maintain_database
from helpers.persistence import sql
from helpers.workflows import claimed, observation

pytestmark = pytest.mark.anyio


def test_command_retention_requires_explicit_replay_window():
    with pytest.raises(ValueError, match="explicit idempotency window"):
        RetentionPolicy(command_days=30)
    with pytest.raises(ValueError, match="explicit idempotency window"):
        RetentionPolicy(command_days=7, idempotency_window_days=30)
    assert RetentionPolicy().command_days is None
    assert RetentionPolicy().worker_claim_days is None


async def test_maintenance_dry_run_preserves_receipts_and_protects_active_history(database):
    job, version = await claimed(database)
    await write_collection_trace(job["id"], version, 0, observation())
    await sql("UPDATE collection_method_attempts SET created_at=NOW()-INTERVAL '120 days'")
    await sql("""INSERT INTO api_rate_limits
        (owner_id,operation,window_started_at,request_count,updated_at)
        VALUES ('old-owner','session',NOW()-INTERVAL '20 days',1,NOW()-INTERVAL '20 days')""")
    await sql(
        """INSERT INTO api_commands(owner_id,command_key,operation,fingerprint,result,created_at)
        VALUES ('alice','old-receipt','collection_retry','fingerprint',
            jsonb_build_object('job_id',%s),
            NOW()-INTERVAL '120 days')""",
        (job["id"],),
    )
    await sql("UPDATE worker_claims SET claim_version=NOW()-INTERVAL '120 days'")
    report = await maintain_database()
    assert report["dry_run"] and report["tables"]["quota_counters"]["eligible"] == 1
    assert report["tables"]["collection_traces"]["eligible"] == 0
    assert report["tables"]["command_receipts"]["retention_days"] is None
    assert report["tables"]["worker_receipts"]["retention_days"] is None
    assert len(await sql("SELECT * FROM api_rate_limits")) == 1
    assert len(await sql("SELECT * FROM collection_method_attempts")) == 1
    assert len(await sql("SELECT * FROM api_commands")) == 1
    policy = RetentionPolicy(command_days=90, worker_claim_days=90, idempotency_window_days=30)
    report = await maintain_database(policy)
    assert report["tables"]["command_receipts"]["eligible"] == 0
    assert report["tables"]["worker_receipts"]["eligible"] == 0
    await database.mark_collection_job_error(job["id"], "old failure")
    report = await maintain_database(policy)
    assert report["tables"]["collection_traces"]["eligible"] == 1
    assert report["tables"]["command_receipts"]["eligible"] == 1
    assert report["tables"]["worker_receipts"]["eligible"] == 2


async def test_maintenance_apply_only_deletes_selected_terminal_history(database):
    job, version = await claimed(database)
    await write_collection_trace(job["id"], version, 0, observation())
    await sql("UPDATE collection_method_attempts SET created_at=NOW()-INTERVAL '120 days'")
    await database.mark_collection_job_error(job["id"], "old failure")
    report = await maintain_database(apply=True)
    assert not report["dry_run"] and report["tables"]["collection_traces"]["deleted"] == 1
    assert await sql("SELECT * FROM collection_resource_checks") == []
    assert (await database.get_collection_job(job["id"]))["status"] == "error"
    assert len(await sql("SELECT * FROM worker_claims")) == 2


async def test_maintenance_keeps_replay_targets_and_respects_explicit_window(database):
    await database.init_database()
    old = await database.create_search_session("old search", "alice")
    recent_receipt = await database.create_search_session("still replayable", "alice")
    active = await database.create_search_session("queued work", "alice")
    for search in (old, recent_receipt):
        await database.complete_search_session(search["id"], "alice", origin="database")
    await sql("UPDATE search_sessions SET updated_at=NOW()-INTERVAL '120 days'")
    for key, search_id, days in (
        ("old-key", old["id"], 120),
        ("recent-key", recent_receipt["id"], 2),
        ("active-key", active["id"], 120),
    ):
        await sql(
            """INSERT INTO api_commands
            (owner_id,command_key,operation,fingerprint,result,created_at)
            VALUES ('alice',%s,'search_create','fingerprint',
                jsonb_build_object('search_id',%s::text),
                NOW()-%s*INTERVAL '1 day')""",
            (key, search_id, days),
        )
    policy = RetentionPolicy(search_days=90, command_days=45, idempotency_window_days=30)
    report = await maintain_database(policy, apply=True)
    assert report["tables"]["command_receipts"]["deleted"] == 1
    assert report["tables"]["search_history"]["deleted"] == 1
    assert {row["command_key"] for row in await sql("SELECT command_key FROM api_commands")} == {
        "recent-key",
        "active-key",
    }
    assert {row["id"] for row in await sql("SELECT id FROM search_sessions")} == {
        recent_receipt["id"],
        active["id"],
    }


async def test_maintenance_apply_refuses_live_api_ownership(database):
    from app.db.execution.application_lock import ApplicationAlreadyRunning, application_lock

    await database.init_database()
    async with application_lock():
        with pytest.raises(ApplicationAlreadyRunning):
            await maintain_database(apply=True)


async def test_vote_history_retention_preserves_current_vote_cache(database):
    job, version = await claimed(database)
    scope = {"job_id": job["id"], "expected_updated_at": version}
    run = await prepare_vote_run({"configuration": [{"voter_id": "a"}]}, **scope)
    vote = await claim_vote(run, "a", **scope)
    await finish_vote(run, "a", vote["attempt_token"], response={"accepted": True}, **scope)
    await sql("UPDATE classification_vote_attempts SET finished_at=NOW()-INTERVAL '120 days'")
    report = await maintain_database(apply=True)
    assert report["tables"]["vote_history"]["deleted"] == 0  # Parent still running.
    await database.mark_collection_job_error(job["id"], "old failure")
    report = await maintain_database(apply=True)
    assert report["tables"]["vote_history"]["deleted"] == 1
    assert await sql("SELECT * FROM classification_vote_attempts") == []
    assert len(await sql("SELECT * FROM classification_runs")) == 1
    assert (await sql("SELECT response FROM classification_votes"))[0]["response"] == {
        "accepted": True
    }


def test_maintenance_cli_failure_does_not_print_connection_details(monkeypatch, capsys):
    from app.db import connection, maintenance

    async def noop():
        pass

    async def fail(*args, **kwargs):
        raise RuntimeError("postgresql://user:PRIVATE@host/db")

    monkeypatch.setattr(connection, "open_database_pool", noop)
    monkeypatch.setattr(connection, "close_database_pool", noop)
    monkeypatch.setattr(maintenance, "maintain_database", fail)
    monkeypatch.setattr("sys.argv", ["maintenance"])
    with pytest.raises(SystemExit) as exited:
        maintenance.main()
    assert exited.value.code == 1
    output = capsys.readouterr()
    assert "database_maintenance_failed" in output.err
    assert "PRIVATE" not in output.err and "Traceback" not in output.err
