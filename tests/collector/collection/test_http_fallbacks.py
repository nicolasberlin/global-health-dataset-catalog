"""Collection continues to another resource after an unreadable error body."""

from __future__ import annotations

import io
from urllib.error import HTTPError

from helpers.collection import collect_record_page

from collector.collection.contracts import ResolvedPage
from collector.collection.eligibility.models import PageClassification
from collector.models import DistributionCandidate

DATA_URL = "https://data.example/health.csv"


def test_collection_tries_next_distribution_after_error_body_timeout(monkeypatch):
    alternative_url = "https://data.example/alternative.csv"
    requests = []
    failed_bodies = []

    class BrokenBody(io.BytesIO):
        def read1(self, size):
            raise TimeoutError("slow error body")

    class DataResponse(io.BytesIO):
        headers = {"Content-Type": "text/csv"}
        status = 200

        def geturl(self):
            return alternative_url

    def request(req, **kwargs):
        requests.append((req.full_url, req.get_method()))
        if req.full_url == DATA_URL:
            body = BrokenBody(b"error")
            failed_bodies.append(body)
            raise HTTPError(DATA_URL, 403, "Forbidden", {}, body)
        return DataResponse(b"country,cases\nCH,42\n")

    class Classifier:
        def classify(self, page, distributions):
            return PageClassification(accepted=True)

    monkeypatch.setattr(
        "collector.collection.validation.distributions.open_public_http_url",
        request,
    )
    result = collect_record_page(
        ResolvedPage(
            url="https://data.example/dataset",
            discovery_method="test",
            title="Health data",
            distributions=(
                DistributionCandidate(DATA_URL, "CSV", 1.0),
                DistributionCandidate(alternative_url, "CSV", 0.9),
            ),
        ),
        classifier=Classifier(),
    )
    assert requests == [
        (DATA_URL, "HEAD"),
        (DATA_URL, "GET"),
        (alternative_url, "HEAD"),
        (alternative_url, "GET"),
    ]
    assert len(result.datasets) == 1
    assert result.datasets[0].distributions[0].url == alternative_url
    assert result.report.validation_failures[0].status == "unconfirmed"
    assert result.report.verification_complete
    assert all(body.closed for body in failed_bodies)
