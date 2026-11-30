"""Shared SQL inspection and legacy candidate setup for persistence tests."""

from __future__ import annotations

from app.db import connection as db_connection
from app.db.classification.jobs import _complete_candidate_classification
from app.db.connection import _require_database_pool
from helpers.workflows import start_candidate as _start_candidate

from collector.classification.relevance.models import RepositoryClassification
from collector.search import RepositorySearchResult

TEST_OWNER_ID = "test-user"


async def _fetchall(database, sql: str, parameters=None):
    async with db_connection._require_database_pool().connection() as connection:
        return await db_connection._fetchall(connection, sql, parameters)


async def _execute(database, sql: str, parameters=None) -> None:
    async with db_connection._require_database_pool().connection() as connection:
        await connection.execute(sql, parameters)


async def _insert_minimal_dataset(database, suffix: str = "") -> int:
    async with db_connection._require_database_pool().connection() as connection:
        row = await db_connection._fetchone(
            connection,
            """
            INSERT INTO collected_datasets (dataset_url, title)
            VALUES (%s, %s)
            RETURNING id
            """,
            (
                f"https://catalog.example.org/dataset/valid{suffix}",
                "Valid dataset",
            ),
        )
    return int(row["id"])


async def _create_repository_candidate(
    database,
    *,
    query: str = "malaria mortality France",
    url: str = "https://repository.example.org/datasets/mortality",
    owner_id: str = TEST_OWNER_ID,
):
    session = await database.create_search_session(query, owner_id)
    candidates = await database.save_repository_candidates(
        session["id"],
        owner_id,
        [
            RepositorySearchResult(
                title="Malaria mortality estimates",
                description="Annual estimates by country.",
                url=url,
                source="DataCite",
                search_query=query,
                publisher="Health Institute",
                date="2025",
                doi="10.1234/example",
                keywords=["malaria", "mortality"],
                metadata={"Geography": "France"},
            )
        ],
    )
    await database.complete_search_session(session["id"], owner_id, origin="online")
    return session, candidates[0]


async def _accept_repository_candidate(database, candidate_id, owner_id=TEST_OWNER_ID):
    started = await _start_candidate(database, candidate_id, owner_id)
    assert started is not None
    # Arrange legacy accepted candidates to test reservation/read primitives in isolation.
    async with db_connection._require_database_pool().connection() as connection:
        async with connection.transaction():
            return await _complete_candidate_classification(
                connection,
                candidate_id,
                owner_id,
                RepositoryClassification(
                    relevance_label="relevant",
                    reason="The metadata matches the query.",
                    ensemble={},
                ),
            )


async def sql(statement, parameters=None):
    async with _require_database_pool().connection() as connection:
        cursor = await connection.execute(statement, parameters)
        return [dict(row) for row in await cursor.fetchall()] if cursor.description else []
