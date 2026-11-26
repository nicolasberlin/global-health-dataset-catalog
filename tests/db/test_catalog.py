"""PostgreSQL catalog contracts."""

from __future__ import annotations

import pytest
from helpers.collection import mortality_dataset as _mortality_dataset
from helpers.inspection import stored_datasets

from collector.models import (
    CollectedDataset,
    DistributionCandidate,
    ValidationResult,
)

pytestmark = pytest.mark.anyio


async def test_save_and_list_collected_datasets(database):
    await database.init_database()

    dataset = _mortality_dataset()
    saved = await database.save_collected_datasets(
        "https://catalog.example.org/",
        [dataset],
    )

    assert len(saved) == 1
    assert saved[0].database_id is not None
    assert saved[0].source_url == "https://catalog.example.org/"

    collected = await stored_datasets(database)
    assert len(collected) == 1
    assert collected[0].dataset_url == "https://catalog.example.org/dataset/mortality"
    assert collected[0].geography == ("France",)
    assert collected[0].dataset_signals == {"schema_dataset": True}
    assert collected[0].distributions[0].format == "CSV"
    assert collected[0].distributions[0].signals == {"ckan_resource": True}
    assert collected[0].validation_results[0].ok is True
    assert collected[0].validation_results[0].size_bytes == 123

    updated_dataset = CollectedDataset(
        dataset_url=dataset.dataset_url,
        title="Updated mortality health dataset",
        description=dataset.description,
        publisher=dataset.publisher,
        hosting_platform="",
        uploader="",
        geography=("Germany", "France"),
        dataset_signals=dataset.dataset_signals,
        distributions=[
            DistributionCandidate(
                url="https://catalog.example.org/files/mortality.json",
                format="JSON",
                probability=0.95,
                mime_type="application/json",
            )
        ],
        discovery_method="ckan",
        validation_results=[
            ValidationResult(
                url="https://catalog.example.org/files/mortality.json",
                final_url="https://catalog.example.org/files/mortality.json",
                format="JSON",
                ok=True,
                http_status=200,
                mime_type="application/json",
            )
        ],
    )

    await database.save_collected_datasets(
        "https://catalog.example.org/",
        [updated_dataset],
    )

    collected = await stored_datasets(database)
    assert len(collected) == 1
    assert collected[0].title == "Updated mortality health dataset"
    assert collected[0].geography == ("Germany", "France")
    assert {distribution.format for distribution in collected[0].distributions} == {
        "CSV",
        "JSON",
    }


async def test_save_preserves_every_dataset_discovery_observation(database):
    await database.init_database()

    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/mortality",
        title="Mortality health dataset",
        description="Official mortality health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={"schema_dataset": True},
        distributions=[],
        discovery_method="ckan",
    )

    saved = await database.save_collected_datasets(
        "https://catalog.example.org/",
        [dataset],
    )
    await database.save_collected_datasets("https://catalog.example.org/", [dataset])
    updated_dataset = CollectedDataset(
        dataset_url=dataset.dataset_url,
        title="Mortality health dataset from sitemap",
        description=dataset.description,
        publisher=dataset.publisher,
        hosting_platform="",
        uploader="",
        dataset_signals=dataset.dataset_signals,
        distributions=[],
        discovery_method="sitemap",
    )
    await database.save_collected_datasets(
        "https://www.who.int/data/",
        [updated_dataset],
    )

    collected = (await stored_datasets(database))[0]
    observations = await database.list_dataset_discovery_observations(
        saved[0].database_id
    )

    assert collected.source_url == "https://www.who.int/data/"
    assert collected.discovery_method == "sitemap"
    observation_keys = [
        (
            observation["source_url"],
            observation["discovery_method"],
            observation["collection_job_id"],
        )
        for observation in observations
    ]
    assert len(observations) == 3
    assert observation_keys.count(("https://catalog.example.org/", "ckan", None)) == 2
    assert observation_keys.count(("https://www.who.int/data/", "sitemap", None)) == 1
    assert all(observation["observed_at"] for observation in observations)


async def test_save_does_not_replace_known_metadata_with_empty_values(database):
    await database.init_database()

    dataset_url = "https://catalog.example.org/dataset/mortality"
    complete_dataset = CollectedDataset(
        dataset_url=dataset_url,
        title="Mortality health dataset",
        description="Official mortality health data.",
        publisher="National Health Agency",
        hosting_platform="CKAN",
        uploader="Health team",
        geography=("France",),
        dataset_signals={"source": "first crawl"},
        distributions=[],
        discovery_method="ckan",
    )
    incomplete_dataset = CollectedDataset(
        dataset_url=dataset_url,
        title="",
        description="",
        publisher="",
        hosting_platform="",
        uploader="",
        geography=(),
        dataset_signals={"source": "second crawl"},
        distributions=[],
        discovery_method="",
    )

    await database.save_collected_datasets(
        "https://catalog.example.org/",
        [complete_dataset],
    )
    await database.save_collected_datasets(
        "https://catalog.example.org/",
        [incomplete_dataset],
    )

    collected = (await stored_datasets(database))[0]

    assert collected.title == "Mortality health dataset"
    assert collected.description == "Official mortality health data."
    assert collected.publisher == "National Health Agency"
    assert collected.hosting_platform == "CKAN"
    assert collected.uploader == "Health team"
    assert collected.geography == ("France",)
    assert collected.discovery_method == "ckan"
    assert collected.dataset_signals == {"source": "second crawl"}


async def test_save_links_dataset_discovery_observation_to_collection_job(database):
    await database.init_database()
    job = await database.create_legacy_source_job("https://catalog.example.org/")
    dataset = CollectedDataset(
        dataset_url="https://catalog.example.org/dataset/mortality",
        title="Mortality health dataset",
        description="Official mortality health data.",
        publisher="National Health Agency",
        hosting_platform="",
        uploader="",
        dataset_signals={"schema_dataset": True},
        distributions=[],
        discovery_method="ckan",
    )

    saved = await database.save_collected_datasets(
        "https://catalog.example.org/",
        [dataset],
        collection_job_id=int(job["id"]),
    )

    observations = await database.list_dataset_discovery_observations(
        saved[0].database_id
    )

    assert len(observations) == 1
    assert observations[0]["collection_job_id"] == job["id"]
    assert observations[0]["source_url"] == "https://catalog.example.org/"
    assert observations[0]["discovery_method"] == "ckan"
