"""Collection configuration, cancellation and partial results respect one budget."""

from __future__ import annotations

from dataclasses import replace

import pytest
from helpers.collection import DATASET_HTML, AcceptingPageClassifier, collect_record_page

from collector.budget import (
    CollectionBudgetExceeded,
    active_collection_budget,
    check_collection_budget,
    collection_budget,
)
from collector.collection.contracts import ResolvedPage
from collector.collection.service import (
    collect_repository_candidate_with_report,
)
from collector.config import CollectorConfig, configured_collection_budget_seconds
from collector.llm.voting import run_voters
from collector.models import DistributionCandidate, ValidationResult
from collector.network.fetch import FetchedPage


@pytest.fixture
def clock(monkeypatch):
    values = [100.0]
    monkeypatch.setattr("collector.budget.monotonic", lambda: values[0])
    return values


def page(name="one", links=1):
    return ResolvedPage(
        url=f"https://example.org/datasets/{name}",
        title="Health data",
        discovery_method="test",
        distributions=tuple(
            DistributionCandidate(
                f"https://example.org/files/{name}-{index}.csv",
                "CSV",
                0.9,
            )
            for index in range(links)
        ),
    )


def available(distribution):
    return ValidationResult(distribution.url, distribution.url, "CSV", True, 200)


def collect(pages, *, validate=available, classifier=None, config=None):
    return collect_record_page(
        pages[0],
        validate=validate,
        classifier=classifier or AcceptingPageClassifier(),
        config=config or CollectorConfig(collection_max_duration_seconds=5),
    )


def assert_expired(result):
    assert not result.report.verification_complete
    assert any(error.code == "collection_budget_exhausted" for error in result.report.errors)


@pytest.mark.parametrize("value", ["0", "-1", "3601", "nan", "inf", "bad"])
def test_budget_configuration_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("COLLECTION_MAX_DURATION_SECONDS", value)
    with pytest.raises(ValueError):
        configured_collection_budget_seconds()


def test_budget_configuration_supports_fractional_seconds(monkeypatch):
    monkeypatch.setenv("COLLECTION_MAX_DURATION_SECONDS", "12.5")
    assert configured_collection_budget_seconds() == 12.5
    assert (
        CollectorConfig(collection_max_duration_seconds=12.5).collection_max_duration_seconds
        == 12.5
    )
    with pytest.raises(ValueError):
        CollectorConfig(collection_max_duration_seconds=float("nan"))


def test_nested_collection_inherits_deadline_and_context_is_cleared(clock):
    with collection_budget(seconds=5) as original:
        with collection_budget(seconds=1000) as nested:
            assert original is nested
            clock[0] += 5
            with pytest.raises(CollectionBudgetExceeded):
                check_collection_budget()
    assert active_collection_budget() is None
    with collection_budget(seconds=5):
        check_collection_budget()


def test_cancelled_collection_does_not_start_body_read_without_a_time_budget():
    from unittest.mock import Mock

    from collector.budget import read_with_budget
    from collector.execution import ExecutionControl, ExecutionStopped, execution_control

    response = Mock()
    control = ExecutionControl()
    control.abort()
    token = execution_control.set(control)
    try:
        with pytest.raises(ExecutionStopped):
            read_with_budget(response, 1024)
    finally:
        execution_control.reset(token)
    response.read.assert_not_called()


def test_expiry_retains_valid_link_when_later_probe_is_interrupted(clock):
    calls = []

    def validate(distribution):
        calls.append(distribution.url)
        if len(calls) == 2:
            clock[0] += 5
            check_collection_budget()
        return available(distribution)

    result = collect(
        [page(links=3)],
        validate=validate,
        config=CollectorConfig(
            collection_max_duration_seconds=5,
            max_distributions_saved=3,
        ),
    )
    assert_expired(result)
    assert len(calls) == 2 and len(result.datasets) == 1
    assert len(result.datasets[0].distributions) == 1
    assert result.report.invalid_distribution_count == 0


def test_interrupted_page_preserves_previous_failed_validation_evidence(clock):
    calls = []

    def validate(distribution):
        calls.append(distribution.url)
        if len(calls) == 2:
            clock[0] += 5
            check_collection_budget()
        return replace(available(distribution), ok=False, status="unconfirmed")

    result = collect([page(links=3)], validate=validate)
    assert_expired(result)
    assert not result.datasets and result.report.rejected_count == 0
    assert result.report.invalid_distribution_count == len(result.report.validation_failures) == 1


def test_expired_fetch_does_not_start_classifier(clock):
    class NeverClassify:
        def classify(self, *_):
            pytest.fail("A classifier must not start after the fetch exhausted the budget")

    def fetch(url):
        clock[0] += 5
        return FetchedPage(url, url, DATASET_HTML, 200, "text/html")

    result = collect_repository_candidate_with_report(
        "https://example.org/datasets/one",
        fetch_html=fetch,
        classifier=NeverClassify(),
        config=CollectorConfig(collection_max_duration_seconds=5),
    )
    assert_expired(result)
    assert not result.datasets and result.report.rejected_count == 0


def test_each_voter_inherits_the_same_budget(clock):
    def classify(_):
        assert active_collection_budget() is budget
        check_collection_budget()

    with collection_budget(seconds=5) as budget:
        clock[0] += 5
        with pytest.raises(CollectionBudgetExceeded):
            run_voters(
                [("a", object()), ("b", object()), ("c", object())],
                classify=classify,
                make_vote=lambda *args: pytest.fail("No semantic vote"),
                handled_errors=(),
            )
