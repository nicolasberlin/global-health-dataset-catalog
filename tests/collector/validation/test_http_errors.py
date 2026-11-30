"""HTTP probes retain evidence and close error bodies within their budget."""

from __future__ import annotations

import io
from contextlib import nullcontext
from urllib.error import HTTPError, URLError

import pytest

from collector.budget import CollectionBudgetExceeded, collection_budget
from collector.collection.validation.distributions import probe_url

DATA_URL = "https://data.example/health.csv"


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("collector.budget.monotonic", lambda: now[0])
    return now


@pytest.mark.parametrize(
    "failure", [TimeoutError("slow body"), URLError("body disconnected"), OSError("reset")]
)
@pytest.mark.parametrize("budgeted", [False, True])
def test_http_error_body_read_failure_is_unconfirmed_and_closed(
    monkeypatch,
    failure,
    budgeted,
):
    class BrokenBody(io.BytesIO):
        def read(self, *args):
            raise failure

        read1 = read

    body = BrokenBody(b"error")

    def request(*args, **kwargs):
        raise HTTPError(DATA_URL, 403, "Forbidden", {}, body)

    monkeypatch.setattr(
        "collector.collection.validation.distributions.open_public_http_url",
        request,
    )
    with collection_budget(seconds=5) if budgeted else nullcontext():
        result = probe_url(DATA_URL, "GET", 1, 100)
    assert result.status_code is None
    assert result.error == str(failure)
    assert body.closed


@pytest.mark.parametrize("method,max_bytes", [("HEAD", 0), ("GET", 100)])
@pytest.mark.parametrize("headers", [None, {"Content-Type": "text/html"}])
@pytest.mark.parametrize("budgeted", [False, True])
def test_bodyless_http_error_retains_probe_metadata(
    monkeypatch,
    method,
    max_bytes,
    headers,
    budgeted,
):
    final_url = "https://data.example/permission"

    def request(*args, **kwargs):
        raise HTTPError(final_url, 403, "Forbidden", headers, None)

    monkeypatch.setattr(
        "collector.collection.validation.distributions.open_public_http_url",
        request,
    )
    with collection_budget(seconds=5) if budgeted else nullcontext():
        result = probe_url(DATA_URL, method, 1, max_bytes)
    assert result.url == DATA_URL
    assert result.final_url == final_url
    assert result.status_code == 403
    assert result.headers == ({"content-type": "text/html"} if headers else {})
    assert result.body_sample == b""
    assert result.error == "HTTP Error 403: Forbidden"


def test_http_error_read_timeout_at_deadline_preserves_budget_failure(monkeypatch, clock):
    class SlowBody(io.BytesIO):
        def read1(self, size):
            clock[0] += 5
            raise TimeoutError("read timeout")

    body = SlowBody(b"error")

    def request(*args, **kwargs):
        raise HTTPError(DATA_URL, 403, "Forbidden", {}, body)

    monkeypatch.setattr(
        "collector.collection.validation.distributions.open_public_http_url",
        request,
    )
    with collection_budget(seconds=5), pytest.raises(CollectionBudgetExceeded):
        probe_url(DATA_URL, "GET", 10, 100)
    assert body.closed
