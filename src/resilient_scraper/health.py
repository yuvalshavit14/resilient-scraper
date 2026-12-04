"""Detect when a site changed under us.

Scrapers rarely fail loudly. A renamed CSS class turns a price into None, a
new interstitial page returns 200 with no products, and the job keeps
"succeeding" with garbage. The monitor below looks at what was extracted and
flags a run when the numbers stop looking like a normal run.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class HealthPolicy:
    # Share of extracted items that may fail schema validation.
    max_invalid_ratio: float = 0.05
    # Share of items in which any single field may be missing or blank.
    max_empty_ratio: float = 0.10
    # Share of pages that may fail to fetch or parse.
    max_failed_page_ratio: float = 0.20
    # A run that extracts fewer items than this is unhealthy.
    min_items: int = 1
    # Per-field empty ratio limits, for fields that are legitimately sparse.
    empty_ratio_overrides: Mapping[str, float] = field(default_factory=dict)

    def empty_limit(self, name: str) -> float:
        return self.empty_ratio_overrides.get(name, self.max_empty_ratio)


@dataclass
class HealthReport:
    healthy: bool
    problems: list[str]
    items: int
    invalid_ratio: float
    failed_page_ratio: float
    empty_ratios: dict[str, float]


def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return not value
    return False


class HealthMonitor:
    """Accumulates per-field stats over the raw (pre-validation) items.

    A field counts as empty when the parser returned None or a blank value for
    it. A key the parser never returns is ignored unless the field is required,
    so optional fields filled in by schema defaults don't trip the check.
    """

    def __init__(
        self, fields: Iterable[str], policy: HealthPolicy, required: Iterable[str] = ()
    ) -> None:
        self.fields = tuple(fields)
        self.required = frozenset(required)
        self.policy = policy
        self.items = 0
        self.invalid = 0
        self._empty: Counter[str] = Counter()
        self._tracked: set[str] = set(self.required)

    @classmethod
    def for_model(cls, model: type[BaseModel], policy: HealthPolicy) -> HealthMonitor:
        fields = model.model_fields
        return cls(fields, policy, [name for name, f in fields.items() if f.is_required()])

    def record(self, raw: Mapping[str, Any], *, valid: bool) -> None:
        self.items += 1
        if not valid:
            self.invalid += 1
        for name in self.fields:
            if name in raw:
                self._tracked.add(name)
            elif name not in self.required:
                continue
            if is_empty(raw.get(name)):
                self._empty[name] += 1

    def evaluate(self, *, pages_ok: int, pages_failed: int) -> HealthReport:
        policy = self.policy
        problems: list[str] = []

        pages = pages_ok + pages_failed
        failed_page_ratio = pages_failed / pages if pages else 0.0
        if pages and failed_page_ratio > policy.max_failed_page_ratio:
            problems.append(
                f"{pages_failed} of {pages} pages failed ({failed_page_ratio:.1%}, "
                f"limit {policy.max_failed_page_ratio:.0%})"
            )

        if self.items < policy.min_items:
            problems.append(f"extracted {self.items} items, expected at least {policy.min_items}")

        invalid_ratio = self.invalid / self.items if self.items else 0.0
        if self.items and invalid_ratio > policy.max_invalid_ratio:
            problems.append(
                f"{self.invalid} of {self.items} items failed validation "
                f"({invalid_ratio:.1%}, limit {policy.max_invalid_ratio:.0%})"
            )

        empty_ratios = {
            name: (self._empty[name] / self.items if self.items else 0.0)
            for name in self.fields
            if name in self._tracked
        }
        for name, ratio in empty_ratios.items():
            limit = policy.empty_limit(name)
            if self.items and ratio > limit:
                problems.append(f"field '{name}' empty in {ratio:.1%} of items (limit {limit:.0%})")

        return HealthReport(
            healthy=not problems,
            problems=problems,
            items=self.items,
            invalid_ratio=invalid_ratio,
            failed_page_ratio=failed_page_ratio,
            empty_ratios=empty_ratios,
        )
