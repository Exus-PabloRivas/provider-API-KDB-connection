"""Cell model: what every source produces and the writer consumes.

Moved verbatim from legacy/market_loader.py (milestone 1).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from provider_kdb.core.catalog import NPT_LABEL, NPT_SUFFIX


@dataclass(frozen=True)
class Metric:
    curtailment_basis: str
    negative_price_treatment: str
    qualifier: str | None

    @property
    def code(self) -> str:
        q = f"_{self.qualifier.lower()}" if self.qualifier else ""
        return (f"capture_price_{self.curtailment_basis.replace('/', '')}"
                f"{NPT_SUFFIX[self.negative_price_treatment]}{q}")

    @property
    def label(self) -> str:
        parts = ["Capture price", self.curtailment_basis.replace("_", " "),
                 NPT_LABEL[self.negative_price_treatment], self.qualifier]
        return " - ".join(p for p in parts if p)


@dataclass(frozen=True)
class Release:
    source_code: str
    region_code: str
    label: str
    year: int
    quarter: int
    release_date: dt.date | None


@dataclass(frozen=True)
class Cell:
    release: Release
    scenario: str
    zone_code: str
    target_kind: str          # 'tech' | 'group'
    target_name: str
    metric: Metric
    currency: str
    vintage: int
    year: int
    value: str                # decimal text, exact as read
    raw_tech: str             # Technology view without PUN prefix / incl. suffix

    @property
    def grain(self):
        return (self.release, self.scenario, self.zone_code, self.target_kind,
                self.target_name, self.metric, self.currency, self.vintage, self.year)


@dataclass(frozen=True)
class PriceCell:
    """A market price (fact_market_price): no technology, no metric."""
    release: Release
    scenario: str
    zone_code: str
    variable_code: str
    currency: str
    vintage: int
    year: int
    value: str

    @property
    def grain(self):
        return (self.release, self.scenario, self.zone_code, self.variable_code,
                self.currency, self.vintage, self.year)


@dataclass(frozen=True)
class IndicatorCell:
    """A market indicator (fact_market_indicator): no technology, no currency."""
    release: Release
    scenario: str
    zone_code: str
    indicator_code: str
    resolution: str
    year: int
    value: str | None         # None when the source cell is not a number
    flag: str | None

    @property
    def grain(self):
        return (self.release, self.scenario, self.zone_code, self.indicator_code,
                self.resolution, self.year)


@dataclass(frozen=True)
class Assumptions:
    base_year: int
    fx: dict                  # currency -> (units_per_eur text, as_of date, source text)
    vintage_by_release: dict  # release label -> IMF vintage
    inflation: list           # (region_code, vintage, year, pct text)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
