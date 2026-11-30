"""PostgreSQL schema contracts."""

from __future__ import annotations

import asyncio
import uuid

import psycopg
import pytest
from app.db import connection as db_connection
from app.db import schema as db_schema
from app.db.schema import CURRENT_SCHEMA_VERSION, validate_database_schema
from helpers.inspection import stored_datasets
from helpers.persistence import _execute, _fetchall, _insert_minimal_dataset, sql
from helpers.workflows import claimed
from psycopg import sql as pg_sql

pytestmark = pytest.mark.anyio


SCHEMA_TABLES = (
    "schema_migrations",
    "data_sources",
    "collected_datasets",
    "collected_distributions",
    "search_sessions",
    "api_rate_limits",
    "repository_candidates",
    "dataset_discovery_observations",
    "collection_jobs",
    "collection_job_candidates",
    "classification_runs",
    "classification_votes",
    "classification_vote_attempts",
    "api_commands",
    "worker_claims",
    "application_ownership",
    "search_local_results",
    "collection_method_attempts",
    "collection_resource_checks",
)


async def _schema_version(database) -> int:
    async with db_connection._require_database_pool().connection() as connection:
        return await db_schema._schema_version(connection)


async def _table_names(database) -> set[str]:
    async with db_connection._require_database_pool().connection() as connection:
        rows = await db_connection._fetchall(
            connection,
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
            """,
        )
    return {str(row["table_name"]) for row in rows}


async def _assert_schema_constraints_are_enforced(database, suffix: str = "") -> None:
    dataset_id = await _insert_minimal_dataset(database, suffix)
    invalid_statements = [
        (
            """
            INSERT INTO data_sources (
                source_key, name, description, theme, page_url
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            ("", "Empty source key", "", "General", "https://example.org/"),
        ),
        (
            """
            INSERT INTO data_sources (
                source_key, name, description, theme, page_url
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                "My HDX",
                "Invalid source key",
                "",
                "General",
                "https://example.org/",
            ),
        ),
        (
            """
            INSERT INTO data_sources (
                source_key, name, description, theme, page_url
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            ("empty_page_url", "Empty page URL", "", "General", ""),
        ),
        (
            """
            INSERT INTO collected_datasets (dataset_url, title)
            VALUES (%s, %s)
            """,
            ("   ", "Blank dataset URL"),
        ),
        (
            """
            INSERT INTO collected_datasets (
                dataset_url, title, dataset_signals
            )
            VALUES (%s, %s, '[]'::jsonb)
            """,
            (
                f"https://catalog.example.org/dataset/bad-dataset-signals{suffix}",
                "Bad dataset signals",
            ),
        ),
        (
            """
            INSERT INTO collected_datasets (
                dataset_url, title, geography
            )
            VALUES (%s, %s, '{}'::jsonb)
            """,
            (
                f"https://catalog.example.org/dataset/bad-origin-countries{suffix}",
                "Bad origin countries",
            ),
        ),
        (
            """
            INSERT INTO collected_distributions (
                dataset_id, url, format, probability
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                dataset_id,
                "   ",
                "CSV",
                0.9,
            ),
        ),
        (
            """
            INSERT INTO collected_distributions (
                dataset_id, url, format, probability
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                dataset_id,
                f"https://catalog.example.org/files/blank-format{suffix}.csv",
                "   ",
                0.9,
            ),
        ),
        (
            """
            INSERT INTO collected_distributions (
                dataset_id, url, format, probability, signals
            )
            VALUES (%s, %s, %s, %s, '[]'::jsonb)
            """,
            (
                dataset_id,
                f"https://catalog.example.org/files/bad-signals{suffix}.csv",
                "CSV",
                0.9,
            ),
        ),
        (
            """
            INSERT INTO collected_distributions (
                dataset_id, url, format, probability
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                999_999,
                f"https://catalog.example.org/files/bad-fk{suffix}.csv",
                "CSV",
                0.9,
            ),
        ),
        (
            """
            INSERT INTO collected_distributions (
                dataset_id, url, format, probability
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                dataset_id,
                f"https://catalog.example.org/files/bad-probability{suffix}.csv",
                "CSV",
                4.2,
            ),
        ),
        (
            """
            INSERT INTO collection_jobs (source_url)
            VALUES (%s)
            """,
            ("",),
        ),
        (
            """
            INSERT INTO collection_jobs (source_url, status)
            VALUES (%s, %s)
            """,
            (f"https://catalog.example.org/bad-status{suffix}", "banana"),
        ),
        (
            """
            INSERT INTO collection_jobs (source_url, saved_count)
            VALUES (%s, %s)
            """,
            (f"https://catalog.example.org/bad-saved-count{suffix}", -1),
        ),
    ]

    for statement, parameters in invalid_statements:
        with pytest.raises(psycopg.Error):
            await _execute(database, statement, parameters)


async def test_current_schema_rejects_obsolete_collected_dataset_columns(monkeypatch):
    async def fake_fetchall(connection, sql, parameters=None):
        assert "information_schema.columns" in sql
        return [
            {"column_name": "title"},
            {"column_name": "health_label"},
            {"column_name": "dataset_probability"},
        ]

    monkeypatch.setattr(db_schema, "_fetchall", fake_fetchall)

    with pytest.raises(RuntimeError, match="Recreate the local database") as error:
        await db_schema._assert_current_schema_has_no_obsolete_columns(object())

    assert "dataset_probability, health_label" in str(error.value)


async def test_reinitialization_preserves_sources_without_seeding(database):
    await database.init_database()
    assert await _fetchall(database, "SELECT * FROM data_sources") == []
    await _execute(
        database,
        """
        INSERT INTO data_sources (source_key, name, page_url)
        VALUES ('legacy', 'Existing source', 'https://example.org/legacy')
    """,
    )
    await database.init_database()
    sources = await _fetchall(database, "SELECT * FROM data_sources")
    assert len(sources) == 1
    assert sources[0]["name"] == "Existing source"
    assert sources[0]["page_url"] == "https://example.org/legacy"


async def test_init_database_creates_current_schema_with_integrity(database):
    await database.init_database()

    assert db_schema.CURRENT_SCHEMA_VERSION == 1
    assert await _fetchall(database, "SELECT version FROM schema_migrations") == [
        {"version": 1},
    ]
    assert set(SCHEMA_TABLES) == await _table_names(database)
    indexes = await _fetchall(
        database,
        """
        SELECT indexdef
        FROM pg_indexes
        WHERE schemaname = current_schema()
          AND indexname = 'collected_datasets_search_vector_idx'
        """,
    )
    assert len(indexes) == 1
    assert "USING gin" in str(indexes[0]["indexdef"])
    await _assert_schema_constraints_are_enforced(database, "-fresh")


async def test_table_exists_checks_current_schema_only(database):
    table_name = f"shadow_only_{uuid.uuid4().hex}"
    shadow_schema = f"shadow_{uuid.uuid4().hex}"

    async with db_connection._require_database_pool().connection() as connection:
        current_schema_row = await db_connection._fetchone(
            connection,
            "SELECT current_schema() AS schema_name",
        )
        current_schema = str(current_schema_row["schema_name"])

        try:
            await connection.execute(
                pg_sql.SQL("CREATE SCHEMA {}").format(pg_sql.Identifier(shadow_schema))
            )
            await connection.execute(
                pg_sql.SQL("CREATE TABLE {}.{} (id integer)").format(
                    pg_sql.Identifier(shadow_schema),
                    pg_sql.Identifier(table_name),
                )
            )
            await connection.execute(
                pg_sql.SQL("SET LOCAL search_path TO {}, {}").format(
                    pg_sql.Identifier(current_schema),
                    pg_sql.Identifier(shadow_schema),
                )
            )

            assert await db_schema._table_exists(connection, table_name) is False
        finally:
            await connection.execute(
                pg_sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    pg_sql.Identifier(shadow_schema)
                )
            )


async def test_seen_timestamps_default_to_postgres_timestamps(database):
    await database.init_database()

    dataset_id = await _insert_minimal_dataset(database, "-timestamps")
    await _execute(
        database,
        """
        INSERT INTO collected_distributions (
            dataset_id, url, format, probability
        )
        VALUES (%s, %s, %s, %s)
        """,
        (
            dataset_id,
            "https://catalog.example.org/files/default-timestamps.csv",
            "CSV",
            0.9,
        ),
    )
    dataset_rows = await _fetchall(
        database,
        """
        SELECT first_seen_at, last_seen_at
        FROM collected_datasets
        WHERE id = %s
        """,
        (dataset_id,),
    )
    distribution_rows = await _fetchall(
        database,
        """
        SELECT first_seen_at, last_seen_at, last_checked_at
        FROM collected_distributions
        WHERE dataset_id = %s
        """,
        (dataset_id,),
    )

    assert dataset_rows[0]["first_seen_at"] is not None
    assert dataset_rows[0]["last_seen_at"] is not None
    assert distribution_rows[0]["first_seen_at"] is not None
    assert distribution_rows[0]["last_seen_at"] is not None
    assert distribution_rows[0]["last_checked_at"] is None


async def test_init_database_preserves_unrelated_accounts_table(database):
    await _execute(
        database,
        """
        CREATE TABLE accounts (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            email TEXT NOT NULL
        )
        """,
    )
    await _execute(
        database,
        "INSERT INTO accounts (email) VALUES (%s)",
        ("admin@example.org",),
    )

    await database.init_database()

    account_rows = await _fetchall(database, "SELECT email FROM accounts")
    assert [row["email"] for row in account_rows] == ["admin@example.org"]
    assert set(SCHEMA_TABLES).issubset(await _table_names(database))


async def test_init_database_rejects_unversioned_managed_tables_without_data_loss(
    database,
):
    await _execute(
        database,
        """
        CREATE TABLE data_sources (
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            name TEXT NOT NULL
        )
        """,
    )
    await _execute(database, "INSERT INTO data_sources (name) VALUES (%s)", ("Legacy",))

    with pytest.raises(RuntimeError, match="unmanaged application tables"):
        await database.init_database()

    rows = await _fetchall(database, "SELECT name FROM data_sources")
    assert [row["name"] for row in rows] == ["Legacy"]
    assert "schema_migrations" not in await _table_names(database)
    assert "collected_datasets" not in await _table_names(database)
    assert await _schema_version(database) == 0


async def test_init_database_rejects_current_version_with_missing_managed_tables(
    database,
):
    async with db_connection._require_database_pool().connection() as connection:
        await connection.execute(db_schema.SCHEMA_MIGRATIONS_SCHEMA)
        await db_schema._set_schema_version(
            connection,
            db_schema.CURRENT_SCHEMA_VERSION,
        )

    with pytest.raises(RuntimeError, match="managed tables are missing") as error:
        await database.init_database()

    assert "data_sources" in str(error.value)
    assert "collection_jobs" in str(error.value)


async def test_init_database_rejects_missing_repository_persistence_index(database):
    await database.init_database()
    await _execute(
        database,
        "DROP INDEX collection_jobs_active_repository_url_idx",
    )

    with pytest.raises(RuntimeError, match="repository persistence contracts") as error:
        await database.init_database()

    assert "collection_jobs_active_repository_url_idx" in str(error.value)
    assert "Recreate the local database" in str(error.value)


async def test_init_database_rejects_current_version_with_obsolete_columns(database):
    await database.init_database()
    dataset_id = await _insert_minimal_dataset(database, "-obsolete-column")
    await _execute(
        database,
        """
        ALTER TABLE collected_datasets
        ADD COLUMN dataset_probability DOUBLE PRECISION NOT NULL DEFAULT 0
    """,
    )

    with pytest.raises(RuntimeError, match="Recreate the local database") as error:
        await database.init_database()

    assert "dataset_probability" in str(error.value)
    assert await _fetchall(database, "SELECT id FROM collected_datasets") == [{"id": dataset_id}]


async def test_reinitialization_does_not_overwrite_existing_sources(database):
    await database.init_database()
    await _execute(
        database,
        """
        INSERT INTO data_sources (source_key, name, description, theme, page_url)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            "who_gho_life_expectancy",
            "Custom life expectancy source",
            "Already at current schema.",
            "Custom",
            "https://example.org/current-collision",
        ),
    )

    await database.init_database()

    rows = await _fetchall(
        database,
        """
        SELECT name, page_url
        FROM data_sources
        WHERE source_key = %s
        """,
        ("who_gho_life_expectancy",),
    )
    assert rows == [
        {
            "name": "Custom life expectancy source",
            "page_url": "https://example.org/current-collision",
        }
    ]


@pytest.mark.parametrize("unsupported_version", [2, 15, 99])
async def test_init_database_rejects_unsupported_versions_without_data_loss(
    database,
    unsupported_version,
):
    await database.init_database()
    dataset_id = await _insert_minimal_dataset(database, "-unsupported-version")
    await _execute(
        database,
        "INSERT INTO schema_migrations (version) VALUES (%s)",
        (unsupported_version,),
    )
    original_tables = await _table_names(database)

    with pytest.raises(RuntimeError, match="newer than supported"):
        await database.init_database()

    assert await _table_names(database) == original_tables
    assert await _fetchall(database, "SELECT id FROM collected_datasets") == [{"id": dataset_id}]
    assert await _schema_version(database) == unsupported_version


async def test_failed_initialization_rolls_back_schema_and_allows_retry(database, monkeypatch):
    migration = db_schema._migration_for_version(0)

    async def fail_after_creating_schema(connection):
        await migration(connection)
        await connection.execute("""
            INSERT INTO collected_datasets (dataset_url, title)
            VALUES ('https://example.org/rolled-back', 'Incomplete initialization')
        """)
        raise RuntimeError("Initialization interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(
            db_schema,
            "_migration_for_version",
            lambda version: fail_after_creating_schema,
        )
        with pytest.raises(RuntimeError, match="Initialization interrupted"):
            await database.init_database()

    assert await _table_names(database) == set()
    assert await _schema_version(database) == 0
    with pytest.raises(RuntimeError, match="Run init_database"):
        await stored_datasets(database)

    await database.init_database()
    assert set(SCHEMA_TABLES) == await _table_names(database)
    assert await stored_datasets(database) == []
    assert await _fetchall(database, "SELECT version FROM schema_migrations") == [
        {"version": 1},
    ]


async def test_reinitialization_preserves_searches_and_receipts(database):
    await database.init_database()
    async with db_connection._require_database_pool().connection() as connection:
        for mode in (None, "local", "public"):
            await connection.execute(
                """INSERT INTO search_sessions (id, owner_id, query, access_mode, client_key)
                   VALUES (%s, %s, %s, %s, %s)""",
                (uuid.uuid4(), "alice", "health", mode, "ip-hash" if mode == "public" else None),
            )
        await connection.execute("""
            INSERT INTO api_commands (owner_id, command_key, operation, fingerprint, result)
            VALUES ('alice', 'saved-command', 'search_create', 'saved-fingerprint', '{}')
        """)
    dataset_id = await _insert_minimal_dataset(database, "-upgrade")
    searches = await _fetchall(database, "SELECT * FROM search_sessions ORDER BY id")
    receipts = await _fetchall(database, "SELECT * FROM api_commands")

    await database.init_database()
    await database.init_database()
    assert await _schema_version(database) == 1
    assert await _fetchall(database, "SELECT * FROM search_sessions ORDER BY id") == searches
    assert await _fetchall(database, "SELECT * FROM api_commands") == receipts
    assert await _fetchall(database, "SELECT id FROM collected_datasets") == [{"id": dataset_id}]
    with pytest.raises(psycopg.errors.CheckViolation):
        await _execute(database, "UPDATE search_sessions SET access_mode = 'unknown'")
    assert await _fetchall(database, "SELECT * FROM search_sessions ORDER BY id") == searches


@pytest.mark.parametrize("access_mode", ["token", "unknown"])
async def test_current_database_rejects_unsupported_access_modes(database, access_mode):
    await database.init_database()
    with pytest.raises(psycopg.errors.CheckViolation):
        await _execute(
            database,
            """INSERT INTO search_sessions (id, owner_id, query, access_mode)
               VALUES (%s, 'alice', 'health', %s)""",
            (uuid.uuid4(), access_mode),
        )
    assert not await _fetchall(database, "SELECT * FROM search_sessions")


async def test_concurrent_fresh_initialization_creates_one_complete_baseline(database):
    await asyncio.wait_for(
        asyncio.gather(database.init_database(), database.init_database()),
        timeout=10,
    )

    assert set(SCHEMA_TABLES) == await _table_names(database)
    assert await _fetchall(database, "SELECT version FROM schema_migrations") == [
        {"version": 1},
    ]
    await _assert_schema_constraints_are_enforced(database, "-concurrent")


async def test_validate_database_schema_does_not_initialize_an_empty_database(database):
    with pytest.raises(RuntimeError, match="explicit migration"):
        await database.validate_database_schema()

    assert await _table_names(database) == set()
    with pytest.raises(RuntimeError, match="Run init_database"):
        await stored_datasets(database)


async def test_validate_database_schema_only_reads_and_preserves_data(database, monkeypatch):
    await database.init_database()
    dataset_id = await _insert_minimal_dataset(database, "-check-only")
    await database.close_database_pool()
    await database.open_database_pool()
    original_execute = psycopg.AsyncConnection.execute

    async def read_only_execute(connection, query, parameters=None, **kwargs):
        assert isinstance(query, str) and query.lstrip().upper().startswith("SELECT"), query
        return await original_execute(connection, query, parameters, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.AsyncConnection, "execute", read_only_execute)
        await database.validate_database_schema()

    assert (await stored_datasets(database))[0].database_id == dataset_id
    assert await _fetchall(database, "SELECT version FROM schema_migrations") == [
        {"version": 1},
    ]


async def test_business_operations_do_not_apply_schema_migrations(database):
    with pytest.raises(RuntimeError, match="Run init_database"):
        await stored_datasets(database)

    assert await _table_names(database) == set()
    assert await _schema_version(database) == 0


async def test_schema_migration_rechecks_version_after_acquiring_lock(database):
    await database.init_database()

    async def fail_if_called(_connection):
        raise AssertionError("stale migration should not run")

    async with db_connection._require_database_pool().connection() as connection:
        await db_schema._run_schema_migration(connection, 0, 1, fail_if_called)

    assert await _schema_version(database) == db_schema.CURRENT_SCHEMA_VERSION


async def test_business_operations_do_not_reread_schema_version(database, monkeypatch):
    await database.init_database()

    async def unexpected_schema_query(*args):
        raise AssertionError("Business operations must use the initialized pool state.")

    monkeypatch.setattr(db_schema, "_schema_version", unexpected_schema_query)
    assert await stored_datasets(database) == []
    await database.create_search_session("mortality", "alice")
    await database.create_legacy_source_job("https://example.org/data")
    assert (await database.claim_pending_collection_job())["status"] == "running"


async def test_reopened_pool_requires_schema_validation(database):
    await database.init_database()
    await database.close_database_pool()
    await database.open_database_pool()
    with pytest.raises(RuntimeError, match="Run init_database"):
        await stored_datasets(database)
    await database.init_database()
    assert await stored_datasets(database) == []


async def test_failed_schema_validation_clears_initialized_state(database):
    await database.init_database()
    await _execute(
        database,
        "INSERT INTO schema_migrations (version) VALUES (%s)",
        (db_schema.CURRENT_SCHEMA_VERSION + 1,),
    )
    with pytest.raises(RuntimeError, match="newer than supported"):
        await database.init_database()
    with pytest.raises(RuntimeError, match="Run init_database"):
        await stored_datasets(database)
    await _execute(
        database,
        "DELETE FROM schema_migrations WHERE version = %s",
        (db_schema.CURRENT_SCHEMA_VERSION + 1,),
    )
    await database.init_database()
    assert await stored_datasets(database) == []


async def test_baseline_indexes_and_running_jobs_survive_reinitialization(database):
    job, _ = await claimed(database)
    await database.init_database()
    assert (await database.get_collection_job(job["id"]))["status"] == "running"
    rows = await sql("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
    assert {
        "dataset_discovery_observations_source_idx",
        "collection_job_candidates_candidate_latest_idx",
        "collection_method_claim_page_idx",
    } <= {row["indexname"] for row in rows}
    assert (await sql("SELECT max(version) AS version FROM schema_migrations"))[0][
        "version"
    ] == CURRENT_SCHEMA_VERSION


async def test_schema_validation_does_not_create_or_migrate_tables(database):
    with pytest.raises(RuntimeError, match="explicit migration"):
        await validate_database_schema()
    assert await sql("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()") == []
    await database.init_database()
    await validate_database_schema()
