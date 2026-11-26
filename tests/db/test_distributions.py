"""PostgreSQL distributions contracts."""

from __future__ import annotations

import pytest
from helpers.inspection import stored_datasets
from helpers.persistence import _execute

from collector.models import (
    CollectedDataset,
    DistributionCandidate,
    ValidationResult,
)

pytestmark = pytest.mark.anyio


async def test_distribution_upsert_preserves_unseen_rows_and_seen_timestamps(database):
    await database.init_database()

    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/upsert",
        title="Upsert health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/current.csv",
                format="CSV",
                probability=0.9,
            ),
            DistributionCandidate(
                url="https://catalog.example.org/files/stale.csv",
                format="CSV",
                probability=0.7,
            ),
        ],
        validation_results=[
            ValidationResult(
                url="https://catalog.example.org/files/current.csv",
                final_url="https://catalog.example.org/files/current.csv",
                format="CSV",
                ok=True,
                http_status=200,
                mime_type="text/csv",
            )
        ],
    )
    await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    await _execute(
        database,
        """
        UPDATE collected_datasets
        SET first_seen_at = TIMESTAMPTZ '2000-01-01 00:00:00+00',
            last_seen_at = TIMESTAMPTZ '2000-01-01 00:00:00+00'
        WHERE dataset_url = %s
        """,
        (dataset.dataset_url,),
    )
    await _execute(
        database,
        """
        UPDATE collected_distributions
        SET first_seen_at = TIMESTAMPTZ '2000-01-01 00:00:00+00',
            last_seen_at = TIMESTAMPTZ '2000-01-01 00:00:00+00',
            last_checked_at = TIMESTAMPTZ '2000-01-01 00:00:00+00'
        WHERE url = %s
        """,
        ("https://catalog.example.org/files/current.csv",),
    )
    await _execute(
        database,
        """
        UPDATE collected_distributions
        SET first_seen_at = TIMESTAMPTZ '2001-01-01 00:00:00+00',
            last_seen_at = TIMESTAMPTZ '2001-01-01 00:00:00+00',
            last_checked_at = NULL
        WHERE url = %s
        """,
        ("https://catalog.example.org/files/stale.csv",),
    )

    updated_dataset = CollectedDataset(
        dataset_url=dataset.dataset_url,
        title="Upsert health dataset updated",
        description=dataset.description,
        publisher=dataset.publisher,
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/current.csv",
                format="CSV",
                probability=0.95,
            )
        ],
        validation_results=[
            ValidationResult(
                url="https://catalog.example.org/files/current.csv",
                final_url="https://catalog.example.org/files/current.csv",
                format="CSV",
                ok=True,
                http_status=204,
                mime_type="text/csv",
            )
        ],
    )
    await database.save_collected_datasets(
        "https://catalog.example.org/",
        [updated_dataset],
    )

    collected = (await stored_datasets(database))[0]
    distributions_by_url = {
        distribution.url: distribution for distribution in collected.distributions
    }

    assert collected.first_seen_at.startswith("2000-01-01T00:00:00")
    assert not collected.last_seen_at.startswith("2000-01-01T00:00:00")
    assert set(distributions_by_url) == {
        "https://catalog.example.org/files/current.csv",
        "https://catalog.example.org/files/stale.csv",
    }
    current_distribution = distributions_by_url[
        "https://catalog.example.org/files/current.csv"
    ]
    stale_distribution = distributions_by_url[
        "https://catalog.example.org/files/stale.csv"
    ]
    assert current_distribution.probability == 0.95
    assert current_distribution.first_seen_at.startswith("2000-01-01T00:00:00")
    assert not current_distribution.last_seen_at.startswith("2000-01-01T00:00:00")
    assert not current_distribution.last_checked_at.startswith("2000-01-01T00:00:00")
    assert stale_distribution.first_seen_at.startswith("2001-01-01T00:00:00")
    assert stale_distribution.last_seen_at.startswith("2001-01-01T00:00:00")
    assert stale_distribution.last_checked_at == ""

    validation_by_url = {
        validation.url: validation for validation in collected.validation_results
    }
    assert (
        validation_by_url["https://catalog.example.org/files/current.csv"].http_status
        == 204
    )

    checked_after_validation = current_distribution.last_checked_at
    unchecked_dataset = CollectedDataset(
        dataset_url=dataset.dataset_url,
        title="Upsert health dataset checked earlier",
        description=dataset.description,
        publisher=dataset.publisher,
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/current.csv",
                format="CSV",
                probability=0.99,
            )
        ],
        validation_results=[],
    )
    await database.save_collected_datasets(
        "https://catalog.example.org/",
        [unchecked_dataset],
    )

    collected = (await stored_datasets(database))[0]
    current_distribution = next(
        distribution
        for distribution in collected.distributions
        if distribution.url == "https://catalog.example.org/files/current.csv"
    )
    validation = next(
        validation
        for validation in collected.validation_results
        if validation.url == "https://catalog.example.org/files/current.csv"
    )
    assert current_distribution.probability == 0.99
    assert current_distribution.last_checked_at == checked_after_validation
    assert validation.http_status == 204


async def test_validation_results_match_distribution_by_url_and_format(database):
    await database.init_database()

    shared_url = "https://catalog.example.org/files/shared"
    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/shared-formats",
        title="Shared URL health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(url=shared_url, format="CSV", probability=0.9),
            DistributionCandidate(url=shared_url, format="JSON", probability=0.8),
        ],
        validation_results=[
            ValidationResult(
                url=shared_url,
                final_url=f"{shared_url}?format=csv",
                format="CSV",
                ok=True,
                http_status=201,
            ),
            ValidationResult(
                url=shared_url,
                final_url=f"{shared_url}?format=json",
                format="JSON",
                ok=True,
                http_status=202,
            ),
        ],
    )

    await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    validation_by_format = {
        validation.format: validation
        for validation in (await stored_datasets(database))[0].validation_results
    }
    assert validation_by_format["CSV"].http_status == 201
    assert validation_by_format["CSV"].final_url == f"{shared_url}?format=csv"
    assert validation_by_format["JSON"].http_status == 202
    assert validation_by_format["JSON"].final_url == f"{shared_url}?format=json"


async def test_duplicate_validation_results_fail_clearly(database):
    await database.init_database()

    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/duplicate-validation",
        title="Duplicate validation health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/duplicate.csv",
                format="CSV",
                probability=0.9,
            )
        ],
        validation_results=[
            ValidationResult(
                url="https://catalog.example.org/files/duplicate.csv",
                final_url="https://catalog.example.org/files/duplicate.csv",
                format="CSV",
                ok=True,
                http_status=200,
            ),
            ValidationResult(
                url="https://catalog.example.org/files/duplicate.csv",
                final_url="https://catalog.example.org/files/duplicate.csv",
                format="CSV",
                ok=True,
                http_status=204,
            ),
        ],
    )

    with pytest.raises(ValueError, match="Duplicate validation result"):
        await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    assert await stored_datasets(database) == []


async def test_orphan_validation_result_fails_clearly(database):
    await database.init_database()

    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/orphan-validation",
        title="Orphan validation health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/current.csv",
                format="CSV",
                probability=0.9,
            )
        ],
        validation_results=[
            ValidationResult(
                url="https://catalog.example.org/files/orphan.csv",
                final_url="https://catalog.example.org/files/orphan.csv",
                format="CSV",
                ok=True,
                http_status=200,
            )
        ],
    )

    with pytest.raises(ValueError, match="does not match any distribution"):
        await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    assert await stored_datasets(database) == []


async def test_save_collected_distribution_without_validation_result(database):
    await database.init_database()

    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/unvalidated",
        title="Unvalidated health dataset",
        description="Official health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={},
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/unvalidated.csv",
                format="CSV",
                probability=0.9,
            )
        ],
        validation_results=[],
    )

    await database.save_collected_datasets("https://catalog.example.org/", [dataset])

    collected = await stored_datasets(database)
    assert len(collected) == 1
    assert [distribution.url for distribution in collected[0].distributions] == [
        "https://catalog.example.org/files/unvalidated.csv"
    ]
    assert collected[0].validation_results == []
