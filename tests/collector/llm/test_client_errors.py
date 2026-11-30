"""Provider redirects and malformed responses use controlled, bounded handling."""

from __future__ import annotations

import io
import json
import sys
from email.message import Message
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, build_opener
from urllib.response import addinfourl

import pytest

from collector.budget import CollectionBudgetExceeded, collection_budget
from collector.llm.client import HTTPJSONLLMClient, LLMProviderConfig
from collector.llm.errors import ClassificationError

PROVIDER_URL = "https://llm.example/classify"


def client(request=None):
    return HTTPJSONLLMClient(
        provider=LLMProviderConfig(
            name="Test provider",
            endpoint_url=PROVIDER_URL,
            api_key_env_var="TEST_KEY",
            model_env_var="TEST_MODEL",
            default_model="test-model",
            request_body_builder=lambda payload, model: {"model": model, **payload},
            response_text_extractor=lambda body: body["text"],
        ),
        api_key="test-key",
        request=request,
    )


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("collector.budget.monotonic", lambda: now[0])
    return now


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("expired", [False, True])
def test_llm_redirect_never_forwards_credentials_and_closes_body(
    monkeypatch,
    clock,
    status,
    expired,
):
    requests = []
    responses = []

    class RedirectingTransport(HTTPSHandler):
        def https_open(self, request):
            requests.append(
                (request.full_url, request.get_method(), request.get_header("Authorization"))
            )
            headers = Message()
            headers["Location"] = "https://other.example/collect-key"
            response = addinfourl(io.BytesIO(b"redirect"), headers, request.full_url, status)
            response.msg = "Redirect"
            responses.append(response)
            if expired:
                clock[0] += 5
            return response

    # Exercise the default client's opener, redirect and HTTP error machinery,
    # replacing only the final HTTPS transport (no sockets/DNS/provider calls).
    monkeypatch.setattr(
        "collector.llm.client.build_opener",
        lambda *handlers: build_opener(RedirectingTransport(), *handlers),
    )
    expected = CollectionBudgetExceeded if expired else ClassificationError
    with collection_budget(seconds=5), pytest.raises(expected) as caught:
        client().classify_payload({})
    assert requests == [(PROVIDER_URL, "POST", "Bearer test-key")]
    assert len(responses) == 1
    assert responses[0].closed
    if not expired:
        assert caught.value.diagnostics[0].code == "llm_configuration_error"
        assert caught.value.diagnostics[0].recovery == "configuration_required"


@pytest.mark.parametrize("status", [400, 401, 429, 503])
def test_llm_http_errors_close_response_without_reading_it(status):
    class UnreadableBody(io.BytesIO):
        def read(self, *args):
            pytest.fail("An HTTP error body must not be drained")

    body = UnreadableBody(b"provider error")

    def request(*args, **kwargs):
        raise HTTPError(PROVIDER_URL, status, "Error", {"Retry-After": "30"}, body)

    with pytest.raises(ClassificationError) as caught:
        client(request).classify_payload({})
    assert body.closed
    assert caught.value.diagnostics[0].retry_at is not None


@pytest.mark.parametrize("stage", ["provider_envelope", "model_output"])
def test_deep_json_is_a_recoverable_invalid_llm_response(stage):
    levels = sys.getrecursionlimit() + 100
    nested_json = "[" * levels + "0" + "]" * levels
    payload = nested_json if stage == "provider_envelope" else json.dumps({"text": nested_json})
    body = io.BytesIO(payload.encode())
    with pytest.raises(ClassificationError) as caught:
        client(lambda *args, **kwargs: body).classify_payload({})
    assert caught.value.diagnostics[0].code == "llm_invalid_response"
    assert caught.value.diagnostics[0].recovery == "manual"
    assert body.closed
