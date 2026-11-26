"""PostgreSQL serialization contracts."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from app.db import serialization as db_serialization
from helpers.inspection import stored_datasets
from helpers.persistence import _execute

from collector.models import (
    CollectedDataset,
    DistributionCandidate,
)

pytestmark = pytest.mark.anyio


async def test_signal_json_errors_are_explicit():
    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON in stored signals field collected_datasets.dataset_signals",
    ):
        db_serialization._deserialize_signals(
            "{malformed",
            "collected_datasets.dataset_signals",
        )

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON type in stored signals field collected_datasets.dataset_signals",
    ):
        db_serialization._deserialize_signals(
            [],
            "collected_datasets.dataset_signals",
        )


async def test_corrupted_stored_signals_fail_when_listing_datasets(database):
    await database.init_database()
    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/corrupted-signals",
        title="Corrupted signals health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[],
    )
    await database.save_collected_datasets("https://catalog.example.org/", [dataset])
    await _execute(
        database,
        """
        ALTER TABLE collected_datasets
        DROP CONSTRAINT collected_datasets_dataset_signals_check
        """,
    )
    await _execute(
        database,
        """
        UPDATE collected_datasets
        SET dataset_signals = '[]'::jsonb
        WHERE dataset_url = %s
        """,
        (dataset.dataset_url,),
    )

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="collected_datasets.dataset_signals",
    ):
        await stored_datasets(database)


async def test_discovery_methods_json_errors_are_explicit():
    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON in stored discovery methods field",
    ):
        db_serialization._deserialize_discovery_methods("{malformed")

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON type in stored discovery methods field",
    ):
        db_serialization._deserialize_discovery_methods('"bonjour"')

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON items in stored discovery methods field",
    ):
        db_serialization._deserialize_discovery_methods(["google", 42, "bing"])

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="expected list, got dict",
    ):
        db_serialization._deserialize_discovery_methods({"method": "api"})

    assert db_serialization._deserialize_discovery_methods(["google", "bing"]) == [
        "google",
        "bing",
    ]

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid discovery method items before storage",
    ):
        db_serialization._serialize_discovery_methods(("google", 42, "bing"))

    assert db_serialization._deserialize_geography(
        [" France ", "Germany", "France"]
    ) == ["France", "Germany"]

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON type in stored geography field",
    ):
        db_serialization._deserialize_geography({"country": "France"})

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid JSON items in stored geography field",
    ):
        db_serialization._deserialize_geography(["France", 42])

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid geography items before storage",
    ):
        db_serialization._serialize_geography(("France", " "))

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid signal keys before storage",
    ):
        db_serialization._serialize_signals({1: "score"})

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid signals before storage",
    ):
        db_serialization._serialize_signals([])

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Value is not JSON serializable for storage",
    ):
        db_serialization._serialize_signals({"bad": object()})

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Invalid signal keys before storage",
    ):
        db_serialization._serialize_signals({"nested": {1: "score"}})

    with pytest.raises(
        db_serialization.StoredJSONError,
        match="Value is not JSON serializable for storage",
    ):
        db_serialization._serialize_signals({"bad": float("nan")})


async def test_timestamp_formatting_errors_are_explicit():
    assert (
        db_serialization._format_timestamp(
            datetime(2026, 8, 25, 12, 30, tzinfo=timezone.utc)
        )
        == "2026-08-25T12:30:00+00:00"
    )
    assert db_serialization._format_optional_timestamp(None) == ""

    with pytest.raises(
        db_serialization.StoredTimestampError,
        match="expected datetime, got str",
    ):
        db_serialization._format_timestamp("2026-08-25T12:30:00+00:00")

    with pytest.raises(
        db_serialization.StoredTimestampError,
        match="expected timezone-aware datetime",
    ):
        db_serialization._format_timestamp(datetime(2026, 8, 25, 12, 30))


async def test_non_json_serializable_signals_do_not_leave_partial_rows(database):
    await database.init_database()
    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/bad-signals",
        title="Bad signals health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/bad-signals.csv",
                format="CSV",
                probability=0.9,
                signals={"bad": object()},
            )
        ],
    )

    with pytest.raises(db_serialization.StoredJSONError):
        await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    assert await stored_datasets(database) == []
    assert await database.list_dataset_discovery_observations() == []
