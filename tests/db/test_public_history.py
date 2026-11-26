"""PostgreSQL public history regressions."""

import pytest
from app.db.classification.voting.history import read_collection_vote_history
from app.db.classification.voting.runs import prepare_vote_run
from app.db.classification.voting.votes import claim_vote, finish_vote
from app.db.collection.traces.reading import read_collection_trace
from app.db.collection.traces.writing import write_collection_trace
from app.db.public_history import HistoryPage, PublicVoteAttempt
from helpers.persistence import sql
from helpers.workflows import claimed, observation

pytestmark = pytest.mark.anyio


def test_public_attempt_rebuilds_unsafe_legacy_values():
    attempt = PublicVoteAttempt.from_row(
        {
            "run_id": "not-a-uuid",
            "voter_id": {"secret": "PRIVATE"},
            "attempt": True,
            "retry_cycle": "PRIVATE",
            "model": "https://user:PRIVATE@provider.test/path",
            "status": {"secret": "PRIVATE"},
            "error": "Bearer PRIVATE",
            "errors": [
                {
                    "code": "PRIVATE",
                    "stage": [],
                    "message": "PRIVATE",
                    "recovery": {"secret": "PRIVATE"},
                    "retry_at": "PRIVATE",
                    "voter_id": "PRIVATE\n",
                }
            ],
            "evidence": "PRIVATE",
            "started_at": "PRIVATE",
            "finished_at": None,
        }
    ).to_dict()
    assert "PRIVATE" not in str(attempt)
    assert "error" not in attempt
    assert attempt["errors"][0]["code"] == "processing_failed"
    assert attempt["status"] == "error" and attempt["model"] == ""


@pytest.mark.parametrize("limit,offset", [(0, 0), (201, 0), (True, 0), (1, -1), (1, 10001)])
def test_history_page_rejects_unbounded_values(limit, offset):
    with pytest.raises(ValueError):
        HistoryPage(limit, offset)


async def test_trace_pages_and_vote_history_do_not_export_raw_provider_errors(database):
    job, version = await claimed(database)
    for sequence in range(5):
        assert await write_collection_trace(job["id"], version, sequence, observation())
    first = await read_collection_trace(job["id"], "alice", limit=2)
    second = await read_collection_trace(job["id"], "alice", limit=2, offset=first["next_offset"])
    assert [row["sequence"] for row in first["method_attempts"]] == [3, 4]
    assert [row["sequence"] for row in second["method_attempts"]] == [1, 2]
    assert first["history_truncated"] and second["next_offset"] == 4
    assert all(len(row["checks"]) == 1 for row in first["method_attempts"])
    assert await read_collection_trace(job["id"], "bob", limit=2) is None
    scope = {"job_id": job["id"], "expected_updated_at": version}
    run = await prepare_vote_run(
        {"configuration": [{"voter_id": "a", "body": {"model": "test-model"}}]}, **scope
    )
    vote = await claim_vote(run, "a", **scope)
    await finish_vote(
        run,
        "a",
        vote["attempt_token"],
        error="Bearer PRIVATE",
        errors=[
            {
                "code": "llm_timeout",
                "stage": "classification",
                "message": "Bearer PRIVATE",
                "recovery": "manual",
                "retry_at": "PRIVATE",
                "voter_id": "https://PRIVATE.test",
            }
        ],
        **scope,
    )
    exported = await read_collection_vote_history(job["id"], "alice", limit=1)
    attempt = exported["attempts"][0]
    assert "PRIVATE" not in str(exported) and "error" not in attempt
    assert attempt["errors"][0]["code"] == "llm_timeout"
    assert attempt["model"] == "test-model"
    assert (await sql("SELECT error FROM classification_vote_attempts WHERE run_id = %s", (run,)))[
        0
    ]["error"] == "Bearer PRIVATE"


async def test_legacy_trace_fields_are_filtered_again_on_read(database):
    job, version = await claimed(database)
    await write_collection_trace(job["id"], version, 0, observation())
    await sql(
        """UPDATE collection_method_attempts SET observation = '{
        "method":"browser","status":"succeeded","code":"PRIVATE","reason":"PRIVATE",
        "http_status":"PRIVATE","started_at":"PRIVATE","html":"PRIVATE",
        "requested_url":"https://user:PRIVATE@example.org/data?token=PRIVATE",
        "final_url":"http://example.org:broken/PRIVATE"}'::jsonb WHERE job_id = %s""",
        (job["id"],),
    )
    await sql("""UPDATE collection_resource_checks SET observation = '{
        "status":"PRIVATE","format":{"secret":"PRIVATE"},"error":"PRIVATE",
        "url":"https://user:PRIVATE@example.org/file?token=PRIVATE"}'::jsonb""")
    await sql(
        """UPDATE collection_jobs SET collection_coverage =
            '{"checked":1,"secret":"PRIVATE"}'::jsonb WHERE id=%s""",
        (job["id"],),
    )
    trace = await read_collection_trace(job["id"], "alice")
    assert "PRIVATE" not in str(trace)
    assert trace["coverage"] == {"checked": 1}
