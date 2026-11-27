"""``Facts``: the computed financial picture of one company.

``fundamentals.build_facts(company)`` produces it once; valuation, scoring, risk and the peer comparison
all read from it, so every module agrees on what "TTM revenue", "net debt" or "ROIC" means. It is the
interface between the analysis modules — the registry of fact ids lives in ``fundamentals/catalog.py``.

A fact that could not be computed is still present, with ``value=None`` and a ``reason``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

import pandas as pd

from nrscanner import fmt
from nrscanner.datatypes import finite
from nrscanner.models import CompositeScore, Metric


@dataclass
class Fact:
    id: str
    name: str
    value: Optional[float] = None
    unit: str = "ratio"                    # pct | x | ratio | money | per_share | count | days | score | text
    period: Optional[str] = None           # "TTM", "MRQ", "FY2025", "3y CAGR", ...
    formula: Optional[str] = None          # in words
    reason: Optional[str] = None           # why value is None
    currency: Optional[str] = None         # for money / per_share facts
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.value = finite(self.value)

    @property
    def available(self) -> bool:
        return self.value is not None

    @property
    def display(self) -> str:
        return fmt.by_unit(self.value, self.unit, self.currency)

    def to_metric(self, *, score: Optional[float] = None, weight: float = 0.0,
                  interpretation: Optional[str] = None, tone: Optional[str] = None,
                  name: Optional[str] = None, **context: Any) -> Metric:
        """The fact as a displayable ``Metric`` (optionally with a sub-score and weight attached)."""
        return Metric(
            id=self.id, name=name or self.name, value=self.value, display=self.display, unit=self.unit,
            period=self.period, formula=self.formula, score=score, weight=weight,
            interpretation=interpretation, reason=self.reason if self.value is None else None,
            tone=tone, context={**self.context, **context},
        )


@dataclass
class Facts:
    symbol: str
    currency: str                          # trading currency (per-share facts, prices)
    financial_currency: str                # reporting currency (aggregate money facts)
    template: str = "general"              # scoring template id
    template_label: str = "General"
    overlays: list[str] = field(default_factory=list)
    ttm_basis: str = ""                    # how TTM figures were built
    items: dict[str, Fact] = field(default_factory=dict)
    # Per-concept history in the financial currency, index = period-end Timestamp, OLDEST first.
    annual: dict[str, pd.Series] = field(default_factory=dict)
    quarterly: dict[str, pd.Series] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    composites: list[CompositeScore] = field(default_factory=list)   # Piotroski, Altman, Beneish ...

    # ---------------------------------------------------------------- writing
    def put(self, fact: Fact) -> Fact:
        self.items[fact.id] = fact
        return fact

    def set(self, id: str, name: str, value: Any, unit: str = "ratio", *, period: Optional[str] = None,
            formula: Optional[str] = None, reason: Optional[str] = None, currency: Optional[str] = None,
            **context: Any) -> Fact:
        """Create and store a fact. A None/NaN value with no ``reason`` gets reason 'not available'."""
        value = finite(value)
        if value is None and not reason:
            reason = "not available"
        if currency is None and unit in ("money", "per_share"):
            currency = self.financial_currency if unit == "money" else self.currency
        return self.put(Fact(id=id, name=name, value=value, unit=unit, period=period, formula=formula,
                             reason=reason if value is None else None, currency=currency, context=dict(context)))

    # ---------------------------------------------------------------- reading
    def get(self, id: str, default: Optional[float] = None) -> Optional[float]:
        """Value of a fact, or ``default`` when the fact is missing or not available."""
        fact = self.items.get(id)
        return fact.value if fact is not None and fact.value is not None else default

    def fact(self, id: str) -> Fact:
        """The fact, or a placeholder (value None, reason 'not computed') if no module produced it."""
        found = self.items.get(id)
        return found if found is not None else Fact(id=id, name=id.replace("_", " ").title(),
                                                    reason="not computed for this company")

    def has(self, id: str) -> bool:
        fact = self.items.get(id)
        return fact is not None and fact.value is not None

    def history(self, concept: str, freq: str = "annual") -> Optional[pd.Series]:
        """History of a concept (oldest first, NaNs dropped) or None if absent / empty."""
        table = self.annual if freq == "annual" else self.quarterly
        series = table.get(concept)
        if series is None:
            return None
        series = series.dropna()
        return series if len(series) else None

    def __contains__(self, id: str) -> bool:
        return id in self.items

    def __iter__(self) -> Iterator[Fact]:
        return iter(self.items.values())

    def __len__(self) -> int:
        return len(self.items)
