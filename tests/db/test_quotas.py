"""PostgreSQL quotas contracts."""

from __future__ import annotations

import asyncio

import pytest
from helpers.persistence import TEST_OWNER_ID

pytestmark = pytest.mark.anyio


async def test_api_rate_limit_is_atomic_and_scoped_by_owner_and_operation(database):
    await database.init_database()

    decisions = await asyncio.gather(
        *(
            database.consume_api_quota(
                TEST_OWNER_ID,
                "repository_classification",
                limit=2,
            )
            for _ in range(6)
        )
    )

    assert sum(decision.allowed for decision in decisions) == 2
    assert all(decision.retry_after_seconds >= 1 for decision in decisions)
    assert (
        await database.consume_api_quota(
            "different-user",
            "repository_classification",
            limit=2,
        )
    ).allowed
    assert (
        await database.consume_api_quota(
            TEST_OWNER_ID,
            "repository_search",
            limit=2,
        )
    ).allowed
