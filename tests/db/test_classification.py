"""PostgreSQL classification contracts."""

from __future__ import annotations

import pytest
from app.db import serialization as db_serialization
from helpers.inspection import stored_candidate
from helpers.persistence import TEST_OWNER_ID, _create_repository_candidate, _fetchall
from helpers.workflows import start_candidate as _start_candidate

from collector.search import RepositorySearchResult

pytestmark = pytest.mark.anyio


async def test_repository_candidate_batch_rolls_back_on_invalid_metadata(database):
    await database.init_database()
    session = await database.create_search_session("malaria mortality", TEST_OWNER_ID)

    with pytest.raises(db_serialization.StoredJSONError):
        await database.complete_search_session_with_repository_candidates(
            session["id"],
            TEST_OWNER_ID,
            [
                RepositorySearchResult(
                    title="Valid candidate",
                    url="https://example.org/valid",
                    source="DataCite",
                ),
                RepositorySearchResult(
                    title="Invalid candidate",
                    url="https://example.org/invalid",
                    source="DataCite",
                    metadata={"invalid": object()},
                ),
            ],
            status="completed",
        )

    rows = await _fetchall(
        database,
        "SELECT id FROM repository_candidates WHERE search_session_id = %s",
        (session["id"],),
    )
    session_rows = await _fetchall(
        database,
        "SELECT status FROM search_sessions WHERE id = %s",
        (session["id"],),
    )
    assert rows == []
    assert session_rows[0]["status"] == "running"


async def test_interrupted_candidate_classification_is_made_retryable(database):
    await database.init_database()
    _, candidate = await _create_repository_candidate(database)
    await _start_candidate(database, candidate["id"], TEST_OWNER_ID)

    recovered_count = await database.mark_interrupted_candidate_classifications_error()
    recovered = await stored_candidate(candidate["id"], TEST_OWNER_ID)

    assert recovered_count == 1
    assert recovered["classification_status"] == "error"
    assert recovered["error"] == "Classification interrupted by application restart."
