from __future__ import annotations

import io
import json

import pytest
from helpers.classification import PAGE
from helpers.classification import distribution as _distribution
from helpers.classification import page as _page

from collector.classification.relevance.classifier import LLMRepositoryRelevanceClassifier
from collector.classification.relevance.ensemble import EnsembleRepositoryRelevanceClassifier
from collector.classification.relevance.factory import build_default_repository_result_classifier
from collector.classification.relevance.prompts import (
    _build_epfl_rcp_repository_relevance_request_body,
)
from collector.collection.eligibility.classifier import (
    MAX_DISTRIBUTIONS,
    MAX_HEADINGS,
    MAX_PAGE_DESCRIPTION_CHARS,
    MAX_PAGE_DISTRIBUTION_CONTEXT_CHARS,
    MAX_PAGE_FORMAT_CHARS,
    MAX_PAGE_METADATA_VALUE_CHARS,
    MAX_PAGE_SHORT_TEXT_CHARS,
    MAX_PAGE_TEXT_CHARS,
    MAX_PAGE_URL_CHARS,
    LLMPageClassifier,
)
from collector.collection.eligibility.ensemble import EnsemblePageClassifier
from collector.collection.eligibility.factory import build_default_page_classifier
from collector.collection.eligibility.prompts import _build_dataset_page_eligibility_request_body
from collector.diagnostics import Diagnostic, PipelineFailure
from collector.llm.client import HTTPJSONLLMClient, LLMProviderConfig
from collector.llm.errors import ClassificationError
from collector.llm.providers.epfl_rcp import (
    DEFAULT_DEEPSEEK_RCP_MODEL,
    EPFL_RCP_CHAT_COMPLETIONS_URL,
    epfl_rcp_chat_completions_provider_config,
)
from collector.metadata.dataset import DATASET_METADATA_KEYS
from collector.models import DistributionCandidate, PageSnapshot


def test_llm_page_classifier_returns_validated_classification():
    class FakeClient:
        def __init__(self):
            self.payload = {}

        def classify_payload(self, payload):
            self.payload = payload
            return _valid_llm_response()

    client = FakeClient()
    classifier = LLMPageClassifier(client)

    classification = classifier.classify(_page(), [_distribution()])

    assert client.payload["page"]["canonical_url"] == "https://example.org/datasets/mortality"
    assert "geography" not in client.payload["page"]
    assert "date_of_publication" not in client.payload["page"]
    assert "dataset_url" not in client.payload["page"]
    assert tuple(client.payload["page"]["metadata"]) == DATASET_METADATA_KEYS
    assert client.payload["page"]["metadata"] == {
        "Title": "Mortality health dataset",
        "Geography": "France",
        "Date of publication": "2025",
        "Dataset URL": "https://example.org/datasets/mortality",
        "Disease(s)": "malaria",
        "Size of dataset": "12,000 records",
        "Demographic information": "age, sex",
        "Sharing license": "CC-BY-4.0",
        "Modality of data": "tabular",
        "Description of dataset": "Official mortality and epidemiology data.",
    }
    assert client.payload["distributions"][0]["format"] == "CSV"
    assert classification.accepted is True
    assert classification.dataset_signals == {
        "reason": "The page describes an individual downloadable dataset.",
        "evidence": "The title and CSV distribution indicate dataset access.",
    }


def test_llm_page_classifier_bounds_untrusted_payload():
    class FakeClient:
        def __init__(self):
            self.payload = {}

        def classify_payload(self, payload):
            self.payload = payload
            return _valid_llm_response()

    long_text = "x" * 25_000
    page = PageSnapshot(
        url=long_text,
        canonical_url=long_text,
        title=long_text,
        h1=long_text,
        meta_description=long_text,
        og_title=long_text,
        og_description=long_text,
        headings=tuple(long_text for _ in range(25)),
        publisher=long_text,
        hosting_platform=long_text,
        uploader=long_text,
        diseases=(long_text,),
        description_of_dataset=long_text,
        text=long_text,
    )
    distributions = [
        DistributionCandidate(
            url=long_text,
            format=long_text,
            probability=1.0,
            anchor=long_text,
            mime_type=long_text,
            nearby_text=long_text,
        )
        for _ in range(15)
    ]
    client = FakeClient()

    LLMPageClassifier(client).classify(page, distributions)

    page_payload = client.payload["page"]
    distribution_payload = client.payload["distributions"][0]
    assert len(page_payload["url"]) == MAX_PAGE_URL_CHARS
    assert len(page_payload["canonical_url"]) == MAX_PAGE_URL_CHARS
    assert len(page_payload["title"]) == MAX_PAGE_SHORT_TEXT_CHARS
    assert len(page_payload["meta_description"]) == MAX_PAGE_DESCRIPTION_CHARS
    assert len(page_payload["text"]) == MAX_PAGE_TEXT_CHARS
    assert len(page_payload["headings"]) == MAX_HEADINGS
    assert len(page_payload["headings"][0]) == MAX_PAGE_SHORT_TEXT_CHARS
    assert tuple(page_payload["metadata"]) == DATASET_METADATA_KEYS
    assert len(page_payload["metadata"]["Dataset URL"]) == MAX_PAGE_URL_CHARS
    assert len(page_payload["metadata"]["Disease(s)"]) == (MAX_PAGE_METADATA_VALUE_CHARS)
    assert len(page_payload["metadata"]["Description of dataset"]) == (MAX_PAGE_DESCRIPTION_CHARS)
    assert len(client.payload["distributions"]) == MAX_DISTRIBUTIONS
    assert len(distribution_payload["format"]) == MAX_PAGE_FORMAT_CHARS
    assert len(distribution_payload["nearby_text"]) == (MAX_PAGE_DISTRIBUTION_CONTEXT_CHARS)


def test_default_page_classifier_uses_three_epfl_rcp_voters():
    classifier = build_default_page_classifier()

    assert isinstance(classifier, EnsemblePageClassifier)
    assert classifier.voter_ids == (
        "epfl_rcp",
        "epfl_rcp_gemma_meditron",
        "epfl_rcp_apertus_meditron",
    )
    assert classifier.votes_required == 2
    assert classifier.minimum_successful_votes == 3


def test_default_repository_classifier_uses_three_epfl_rcp_voters():
    classifier = build_default_repository_result_classifier()

    assert isinstance(classifier, EnsembleRepositoryRelevanceClassifier)
    assert classifier.voter_ids == (
        "epfl_rcp",
        "epfl_rcp_gemma_meditron",
        "epfl_rcp_apertus_meditron",
    )
    assert classifier.votes_required == 2
    assert classifier.minimum_successful_votes == 3


def test_llm_page_classifier_uses_llm_accepted_decision_not_probability_thresholds():
    class FakeClient:
        def classify_payload(self, payload):
            response = _valid_llm_response()
            response["accepted"] = True
            return response

    classifier = LLMPageClassifier(FakeClient())

    classification = classifier.classify(_page(), [_distribution()])

    assert classification.accepted is True


def test_llm_page_classifier_rejects_missing_accepted_decision():
    class FakeClient:
        def classify_payload(self, payload):
            response = _valid_llm_response()
            del response["accepted"]
            return response

    classifier = LLMPageClassifier(FakeClient())

    with pytest.raises(ClassificationError, match="accepted"):
        classifier.classify(_page(), [_distribution()])


@pytest.mark.parametrize(
    ("field_name", "invalid_signals", "expected_error"),
    [
        ("dataset_signals", {"reason": 12, "evidence": "title"}, "reason"),
        ("dataset_signals", {"reason": "dataset", "evidence": []}, "evidence"),
        ("dataset_signals", {"reason": "dataset"}, "exactly reason and evidence"),
    ],
)
def test_llm_page_classifier_rejects_invalid_signal_contract(
    field_name,
    invalid_signals,
    expected_error,
):
    class FakeClient:
        def classify_payload(self, payload):
            response = _valid_llm_response()
            response[field_name] = invalid_signals
            return response

    classifier = LLMPageClassifier(FakeClient())

    with pytest.raises(ClassificationError, match=expected_error):
        classifier.classify(_page(), [_distribution()])


def test_llm_page_classifier_wraps_client_failures():
    class FailingClient:
        def classify_payload(self, payload):
            raise TimeoutError("timed out")

    classifier = LLMPageClassifier(FailingClient())

    with pytest.raises(ClassificationError, match="LLM page classification failed"):
        classifier.classify(_page(), [_distribution()])


def test_http_json_llm_client_uses_provider_config():
    captured = {}
    response = io.BytesIO(
        json.dumps(
            {
                "output_text": json.dumps(_valid_llm_response()),
            }
        ).encode("utf-8")
    )

    def fake_request(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return response

    provider = LLMProviderConfig(
        name="FakeProvider",
        endpoint_url="https://llm.example.org/classify",
        api_key_env_var="FAKE_LLM_API_KEY",
        model_env_var="FAKE_LLM_MODEL",
        default_model="fake-default-model",
        request_body_builder=_fake_request_body,
        response_text_extractor=_fake_response_text,
        extra_headers={"X-Provider-Version": "2026-01-01"},
    )
    client = HTTPJSONLLMClient(
        provider=provider,
        api_key="test-key",
        model="test-model",
        timeout_seconds=12.0,
        request=fake_request,
    )

    result = client.classify_payload({"page": {"title": "Mortality dataset"}})

    body = json.loads(captured["request"].data.decode("utf-8"))
    assert result["accepted"] is True
    assert 0 < captured["timeout"] <= 12.0
    assert captured["timeout"] == pytest.approx(12.0, abs=0.5)
    assert captured["request"].get_header("Authorization") == "Bearer test-key"
    assert captured["request"].get_header("X-provider-version") == "2026-01-01"
    assert captured["request"].full_url == "https://llm.example.org/classify"
    assert body["model"] == "test-model"
    assert body["classification_payload"] == {"page": {"title": "Mortality dataset"}}
    assert response.closed


def test_epfl_rcp_provider_config_builds_chat_completions_request():
    provider = epfl_rcp_chat_completions_provider_config(
        name="EPFL RCP",
        model_env_var="RCP_DEEPSEEK_MODEL",
        default_model=DEFAULT_DEEPSEEK_RCP_MODEL,
        api_key_env_var="RCP_DEEPSEEK_API_KEY",
        request_body_builder=_build_dataset_page_eligibility_request_body,
    )

    payload = {"page": {"title": "Mortality dataset"}}
    body = provider.request_body_builder(payload, "deepseek-test-model")

    assert provider.name == "EPFL RCP"
    assert provider.endpoint_url == EPFL_RCP_CHAT_COMPLETIONS_URL
    assert provider.api_key_env_var == "RCP_DEEPSEEK_API_KEY"
    assert provider.model_env_var == "RCP_DEEPSEEK_MODEL"
    assert provider.default_model == DEFAULT_DEEPSEEK_RCP_MODEL
    assert body["model"] == "deepseek-test-model"
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert "metadata object as the primary evidence" in body["messages"][0]["content"]
    assert '"accepted"' in body["messages"][0]["content"]
    assert json.loads(body["messages"][1]["content"]) == payload
    assert (
        provider.response_text_extractor(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"accepted": true}',
                        }
                    }
                ]
            }
        )
        == '{"accepted": true}'
    )


def test_repository_relevance_classifier_returns_repository_classification():
    class FakeClient:
        def __init__(self):
            self.payload = {}

        def classify_payload(self, payload):
            self.payload = payload
            return {
                "label": "somewhat_relevant",
                "reason": "The metadata matches the topic but not every query constraint.",
                "missing_information": [],
            }

    client = FakeClient()
    classifier = LLMRepositoryRelevanceClassifier(client)

    classification = classifier.classify(_repository_page())

    assert client.payload["search_query"] == "malaria mortality France"
    assert client.payload["dataset_metadata"]["Title"] == "Mortality health dataset"
    assert classification.accepted is True
    assert classification.relevance_label == "somewhat_relevant"
    assert classification.reason == (
        "The metadata matches the topic but not every query constraint."
    )
    assert classification.missing_information == []


def test_repository_relevance_classifier_rejects_non_health_query_result():
    class FakeClient:
        def classify_payload(self, payload):
            assert payload["search_query"] == "rainfall Africa datasets"
            return {
                "label": "not_relevant",
                "reason": "The metadata describes rainfall data, not a health dataset.",
                "missing_information": [],
            }

    page = PageSnapshot(
        url="https://example.org/rainfall",
        canonical_url="https://example.org/rainfall",
        search_query="rainfall Africa datasets",
        title="Rainfall observations in Africa",
        description_of_dataset="Climate rainfall measurements.",
        text="rainfall climate dataset",
    )
    classifier = LLMRepositoryRelevanceClassifier(FakeClient())

    classification = classifier.classify(page)

    assert classification.accepted is False
    assert classification.relevance_label == "not_relevant"
    assert classification.reason == "The metadata describes rainfall data, not a health dataset."


def test_repository_relevance_classifier_rejects_missing_query():
    classifier = LLMRepositoryRelevanceClassifier(FakeUnusedClient())

    with pytest.raises(ClassificationError, match="Search query is required"):
        classifier.classify(_page())


def test_repository_relevance_classifier_requires_missing_information_details():
    class FakeClient:
        def classify_payload(self, payload):
            return {
                "label": "insufficient_information",
                "reason": "The requested geography is not specified.",
                "missing_information": [],
            }

    classifier = LLMRepositoryRelevanceClassifier(FakeClient())

    with pytest.raises(ClassificationError, match="missing_information"):
        classifier.classify(_repository_page())


def test_repository_relevance_classifier_rejects_unexpected_missing_information():
    class FakeClient:
        def classify_payload(self, payload):
            return {
                "label": "somewhat_relevant",
                "reason": "The topic matches but geography is missing.",
                "missing_information": ["geography"],
            }

    classifier = LLMRepositoryRelevanceClassifier(FakeClient())

    with pytest.raises(ClassificationError, match="must be empty"):
        classifier.classify(_repository_page())


def test_repository_relevance_classifier_bounds_untrusted_payload():
    class FakeClient:
        def __init__(self):
            self.payload = {}

        def classify_payload(self, payload):
            self.payload = payload
            return {
                "label": "relevant",
                "reason": "The bounded metadata describes a health dataset.",
                "missing_information": [],
            }

    client = FakeClient()
    classifier = LLMRepositoryRelevanceClassifier(client)
    page = PageSnapshot(
        url="https://example.org/dataset",
        canonical_url="https://example.org/dataset",
        search_query="q" * 1_000,
        title="t" * 1_000,
        description_of_dataset="d" * 25_000,
        publisher="p" * 1_000,
        diseases=("m" * 5_000,),
        text="x" * 25_000,
    )

    classifier.classify(page)

    assert len(client.payload["search_query"]) == 300
    assert len(client.payload["dataset_metadata"]["Title"]) == 500
    assert len(client.payload["dataset_metadata"]["Disease(s)"]) == 1_500
    assert len(client.payload["dataset_metadata"]["Description of dataset"]) == 6_000
    assert len(client.payload["repository_result"]["description"]) == 6_000
    assert len(client.payload["repository_result"]["publisher"]) == 500
    assert len(client.payload["repository_result"]["text"]) == 4_000


def test_epfl_rcp_repository_provider_uses_relevance_prompt_and_schema():
    provider = epfl_rcp_chat_completions_provider_config(
        name="EPFL RCP",
        model_env_var="RCP_DEEPSEEK_MODEL",
        default_model=DEFAULT_DEEPSEEK_RCP_MODEL,
        api_key_env_var="RCP_DEEPSEEK_API_KEY",
        request_body_builder=_build_epfl_rcp_repository_relevance_request_body,
    )

    payload = {
        "search_query": "diabetes datasets in Africa",
        "dataset_metadata": {"Title": "Diabetes survey"},
    }
    body = provider.request_body_builder(payload, "deepseek-test-model")

    system_prompt = body["messages"][0]["content"]
    assert body["model"] == "deepseek-test-model"
    assert body["response_format"] == {"type": "json_object"}
    assert "You are a relevance classifier for a dataset search system." in system_prompt
    assert '"missing_information"' in system_prompt
    assert json.loads(body["messages"][1]["content"]) == payload


@pytest.mark.parametrize("extra_bytes", [0, 1, 100_000])
def test_http_json_llm_client_bounds_response_before_parsing(extra_bytes):
    from collector.llm.client import MAX_LLM_RESPONSE_BYTES

    body = json.dumps({"output_text": json.dumps(_valid_llm_response())}).encode()
    body += b" " * (MAX_LLM_RESPONSE_BYTES - len(body) + extra_bytes)
    reads = []

    class Response(io.BytesIO):
        def read1(self, size=-1):
            chunk = super().read1(size)
            reads.append((size, len(chunk)))
            return chunk

    response = Response(body)
    client = HTTPJSONLLMClient(
        provider=LLMProviderConfig(
            name="Test",
            endpoint_url="https://llm.example.org/classify",
            api_key_env_var="TEST_KEY",
            model_env_var="TEST_MODEL",
            default_model="test",
            request_body_builder=_fake_request_body,
            response_text_extractor=_fake_response_text,
        ),
        api_key="test",
        request=lambda *args, **kwargs: response,
    )
    if extra_bytes:
        with pytest.raises(
            ClassificationError,
            match="Provider response is too large",
        ) as caught:
            client.classify_payload({})
        assert caught.value.diagnostics[0].code == "llm_response_too_large"
    else:
        assert client.classify_payload({}) == _valid_llm_response()
    assert reads and all(0 < requested <= MAX_LLM_RESPONSE_BYTES + 1 for requested, _ in reads)
    assert sum(requested for requested, _ in reads) <= MAX_LLM_RESPONSE_BYTES + 1
    assert sum(received for _, received in reads) == min(len(body), MAX_LLM_RESPONSE_BYTES + 1)
    assert response.closed


def test_http_json_llm_client_requires_configured_api_key(monkeypatch):
    monkeypatch.delenv("FAKE_LLM_API_KEY", raising=False)
    client = HTTPJSONLLMClient(
        provider=LLMProviderConfig(
            name="FakeProvider",
            endpoint_url="https://llm.example.org/classify",
            api_key_env_var="FAKE_LLM_API_KEY",
            model_env_var="FAKE_LLM_MODEL",
            default_model="fake-default-model",
            request_body_builder=_fake_request_body,
            response_text_extractor=_fake_response_text,
        ),
        api_key="",
    )

    with pytest.raises(ClassificationError, match="FAKE_LLM_API_KEY"):
        client.classify_payload({"page": {"title": "Mortality dataset"}})


def _repository_page() -> PageSnapshot:
    return PageSnapshot(
        url="https://example.org/datasets/mortality",
        canonical_url="https://example.org/datasets/mortality",
        search_query="malaria mortality France",
        title="Mortality health dataset",
        meta_description="Official mortality and epidemiology data.",
        publisher="National Health Agency",
        text="malaria mortality health dataset",
        geography=("France",),
        date_of_publication="2025",
        dataset_url="https://example.org/datasets/mortality",
        diseases=("malaria",),
        size_of_dataset="12,000 records",
        demographic_information=("age", "sex"),
        sharing_license="CC-BY-4.0",
        modality_of_data=("tabular",),
        description_of_dataset="Official mortality and epidemiology data.",
    )


def _valid_llm_response() -> dict[str, object]:
    return {
        "accepted": True,
        "dataset_signals": {
            "reason": "The page describes an individual downloadable dataset.",
            "evidence": "The title and CSV distribution indicate dataset access.",
        },
    }


def _fake_request_body(payload: dict[str, object], model: str) -> dict[str, object]:
    return {
        "model": model,
        "classification_payload": payload,
    }


def _fake_response_text(response_payload: object) -> str:
    if not isinstance(response_payload, dict):
        raise ClassificationError("FakeProvider response must be a JSON object.")
    output_text = response_payload.get("output_text")
    if not isinstance(output_text, str):
        raise ClassificationError("FakeProvider response did not include output_text.")
    return output_text


class FakeUnusedClient:
    def classify_payload(self, payload):
        raise AssertionError("Client should not be called.")


@pytest.mark.parametrize("kind", ["page", "repository"])
@pytest.mark.parametrize("error_type", [PipelineFailure, ClassificationError])
def test_feature_classifiers_preserve_known_client_failure_identity(kind, error_type):
    failure = error_type(
        "retry later",
        diagnostics=[Diagnostic("llm_timeout", "classification", recovery="automatic")],
    )

    class Client:
        def classify_payload(self, payload):
            raise failure

    classifier, args = _feature_classifier(kind, Client())
    with pytest.raises(error_type) as caught:
        classifier.classify(*args)
    assert caught.value is failure
    assert caught.value.diagnostics == failure.diagnostics


@pytest.mark.parametrize("kind", ["page", "repository"])
def test_feature_classifiers_wrap_unexpected_client_failures_with_original_cause(kind):
    failure = RuntimeError("unexpected client failure")

    class Client:
        def classify_payload(self, payload):
            raise failure

    classifier, args = _feature_classifier(kind, Client())
    with pytest.raises(ClassificationError) as caught:
        classifier.classify(*args)
    expected = (
        "LLM page classification failed."
        if kind == "page"
        else "LLM repository relevance classification failed."
    )
    assert str(caught.value) == expected
    assert caught.value.__cause__ is failure
    assert caught.value.diagnostics[0].code == "processing_failed"


@pytest.mark.parametrize("kind", ["page", "repository"])
def test_feature_classifiers_do_not_wrap_parser_failures_as_client_failures(kind, monkeypatch):
    failure = ValueError("parser failure")

    class Client:
        def classify_payload(self, payload):
            return {}

    def fail_to_parse(response):
        raise failure

    classifier, args = _feature_classifier(kind, Client())
    monkeypatch.setattr(classifier, "_parse_response", fail_to_parse)
    with pytest.raises(ValueError) as caught:
        classifier.classify(*args)
    assert caught.value is failure


def _feature_classifier(kind, client):
    if kind == "page":
        return LLMPageClassifier(client), (PAGE, [_distribution()])
    return LLMRepositoryRelevanceClassifier(client), (PAGE,)
