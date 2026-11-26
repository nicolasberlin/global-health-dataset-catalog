"""PostgreSQL search sessions contracts."""

from __future__ import annotations

import pytest
from helpers.inspection import stored_candidate
from helpers.persistence import TEST_OWNER_ID, _create_repository_candidate, _fetchall

pytestmark = pytest.mark.anyio


async def test_repository_search_session_persists_original_query_and_candidates(database):
    await database.init_database()

    session, candidate = await _create_repository_candidate(database)
    stored = await stored_candidate(candidate["id"], TEST_OWNER_ID)

    assert session["status"] == "running"
    assert candidate["search_session_id"] == session["id"]
    assert stored == candidate
    assert stored["search_query"] == "malaria mortality France"
    assert stored["metadata"] == {"Geography": "France"}
    assert stored["classification_status"] == "pending"

    session_rows = await _fetchall(
        database,
        "SELECT origin, status, finished_at FROM search_sessions WHERE id = %s",
        (session["id"],),
    )
    assert session_rows[0]["origin"] == "online"
    assert session_rows[0]["status"] == "completed"
    assert session_rows[0]["finished_at"] is not None


async def test_interrupted_search_session_is_closed_on_recovery(database):
    await database.init_database()
    session = await database.create_search_session("malaria mortality", TEST_OWNER_ID)

    recovered_count = await database.mark_interrupted_search_sessions_error()
    rows = await _fetchall(
        database,
        "SELECT status, error, finished_at FROM search_sessions WHERE id = %s",
        (session["id"],),
    )

    assert recovered_count == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["error"] == "Search interrupted by application restart."
    assert rows[0]["finished_at"] is not None
