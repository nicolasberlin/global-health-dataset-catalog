"""Shared resource-format exclusions and bounded validation/retention policy."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from collector.budget import CollectionBudgetExceeded, check_collection_budget
from collector.config import CollectorConfig
from collector.models import DistributionCandidate, ValidationResult
from collector.url_utils import normalize_http_url

EXCLUDED_RESOURCE_FORMATS = {"HTML", "HTM", "PDF", "PNG", "JPG", "JPEG", "GIF", "SVG"}


@dataclass
class ResourceCheckState:
    """Share the check count and failed results across collection methods.

    Track attempts by resource and validation context. API and HTML discovery
    can share one HTTP check, while the browser can check the same resource
    separately.
    """

    attempted: set[tuple[str, str]] = field(default_factory=set)
    checked: int = 0
    failures: list[ValidationResult] = field(default_factory=list)


@dataclass
class ResourceSelection:
    resources: list[DistributionCandidate] = field(default_factory=list)
    validations: list[ValidationResult] = field(default_factory=list)
    limited: bool = False
    budget_exhausted: bool = False


def retain_validated_resources(
    resources: list[DistributionCandidate],
    config: CollectorConfig,
    validate: Callable[[DistributionCandidate], ValidationResult],
    *,
    state: ResourceCheckState | None = None,
    context: str = "http",
    on_check: Callable[[DistributionCandidate, ValidationResult], None] | None = None,
) -> ResourceSelection:
    """Check the most likely downloads first and keep the ones that pass.

    Stop at the configured check or save limit. If the collection deadline
    expires, return the resources already validated in this call and set
    ``budget_exhausted``. If none passed, propagate ``CollectionBudgetExceeded``.
    """
    state = state if state is not None else ResourceCheckState()
    selection = ResourceSelection()
    for resource in sorted(resources, key=lambda item: item.probability, reverse=True):
        if state.checked >= config.max_distribution_attempts:
            selection.limited = True
            break
        url = normalize_http_url(resource.url)
        if url is None:
            continue
        key = (str(resource.signals.get("resource_key") or url), context)
        if key in state.attempted:
            continue
        try:
            check_collection_budget()
            state.attempted.add(key)
            state.checked += 1
            result = validate(resource)
        except CollectionBudgetExceeded:
            if not selection.resources:
                raise
            selection.budget_exhausted = selection.limited = True
            break
        if on_check is not None:
            on_check(resource, result)
        if not result.ok:
            state.failures.append(result)
            continue
        selection.resources.append(
            replace(resource, format=result.format, mime_type=result.mime_type)
        )
        selection.validations.append(result)
        if len(selection.resources) >= config.max_distributions_saved:
            selection.limited = len(resources) > len(selection.resources)
            break
    return selection
