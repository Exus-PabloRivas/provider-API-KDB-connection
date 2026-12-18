"""
scripts/market_tracker_load.py — load the price tracker workbook
(Tracker_precios.xlsx, sheet "Forecast (raw)") into the `market` schema.

This is the operator channel the market migrations point to (V502, V503):
dimensions, aliases, zones and facts are DATA, not schema, so they go in by
DML, not by Flyway. No permissions are granted here.

Scope (decided 2026-11-06, extended 2026-11-11): Scope = 'Capture' rows go to
fact_technology / fact_technology_aggregated; Scope = 'Baseload' rows go to
fact_market_price with variable 'baseload' in dim_market_variable (V515).
Commodity rows are still counted and reported as skipped.

Extended 2026-11-19 (V575), only when V575 is deployed:
  - sheet "Negative prices_prct" -> dim_market_indicator / fact_market_indicator
    (% of hours with price < 0, = 0 or <= 0; see NEG_UNITS), one slice per
    release with its own hash and source_ref;
  - sheet "Assumptions" -> fact_inflation (inflation by country and IMF
    vintage), dim_release.inflation_vintage (release -> IMF vintage table),
    normalization_setting.real_base_year (C10) and the FX of every currency:
    the most recent row of the FX table, with fx_as_of. The views turn this
    into value_eur_real / value_eur_nominal.

Baseload is a market price, not a technology: every run soft-deletes any live
'baseload' row left in the technology catalog (dim_aggregated_technology,
dim_technology, dim_technology_alias, dim_technology_metric) together with the
live facts that point to it, and reports what it retired.

Mapping rules worth knowing before touching the constants below:
  - Every raw value must be in a mapping constant; an unknown one aborts the
    run with the full list (the dim_technology_alias comment demands it).
  - Values the source publishes already aggregated ('Solar PV',
    'Offshore wind') go to fact_technology_aggregated as published and are
    never recomputed from fact_technology (V503).
  - negative_price_treatment is derived PER RELEASE (source, country, label):
      * release with a 'Curtailed below zero' series: those 'excluded', the
        rest of the release 'included';
      * release with '(incl. negat. prices)' series: those 'included', the
        rest of the release 'excluded';
      * otherwise 'n/a' (the release makes no distinction).
    A '(incl. negat. prices)' series with curtailment 'Unknown' is loaded as
    'uncurtailed' (Baringa: it clearly is).
  - 'PUN ...' series (Baringa, Italy) carry qualifier 'PUN' on the metric so
    they don't collide with the zonal value on the same grain.
    Out of the first MVP (decided 2026-11-11): with LOAD_PUN = False they are
    counted and skipped, and every run soft-deletes the live PUN metrics
    (qualifier 'PUN') and their facts.

Idempotent per slice (source, country, release): one etl_load row per slice,
with file_hash = sha256(MAPPING_VERSION + canonical cells). A slice whose hash
already has an 'ok' load is skipped. A changed slice is upserted on the fact
grain, its cells no longer in the sheet are soft-deleted, and its previous
load goes to 'rolled_back'. Bump MAPPING_VERSION when a mapping changes, or an
unchanged sheet would be skipped.

Target: PostgreSQL via the standard PG* env vars (PGHOST/PGPORT/PGDATABASE/
PGUSER/PGPASSWORD — for Azure use an Entra token as PGPASSWORD and
PGSSLMODE=require). created_by/updated_by are session_user.

Dry-run by default (one transaction, rolled back); --confirm to commit.
--parse-only reads and maps the workbook without connecting.

    python scripts/market_tracker_load.py <xlsx> [--sheet "Forecast (raw)"]
                                          [--parse-only] [--confirm]
"""
from __future__ import annotations

import argparse
import calendar
import collections
import datetime as dt
import decimal
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import openpyxl

MAPPING_VERSION = "2026-11-11.1"

HEADER_ROW = 6
DIM_HEADERS = ["Ref.", "Country", "Source", "Release year", "Release Month/quarter",
               "Release date", "Scenario", "Curtailed/uncurtailed", "Scope",
               "Technology view", "Currency", "Year of the real currency"]
LOADED_SCOPES = {"Capture", "Baseload"}
KNOWN_SCOPES = {"Capture", "Baseload", "Commodity"}

# Scope -> market variable (dim_market_variable, V515). Rows of these scopes
# carry no technology and no curtailment: both columns must be 'N/A'.
MARKET_VARIABLES = {
    "Baseload": dict(code="baseload", label="Baseload power price", family="power_price",
                     unit="currency/MWh",
                     description="Average power price over all hours of the year, as published "
                                 "by the source (Scope = Baseload in the price tracker)."),
}
# technology-catalog rows whose name matches this are baseload leftovers
BASELOAD_LIKE = "%baseload%"

# Excel source -> (source_code, source_label)
SOURCES = {
    "Aurora": ("aurora", "Aurora Energy Research"),
    "Baringa": ("baringa", "Baringa Partners"),
    "LSEG": ("lseg", "LSEG"),
    "AFRY": ("afry", "AFRY"),
    "Poyry": ("poyry", "Pöyry"),
    "Aleasoft": ("aleasoft", "AleaSoft"),
}

# region_code -> country_name. Codes are Aurora's (Scenario Explorer regions).
COUNTRIES = {
    "esp": "Spain", "pol": "Poland", "prt": "Portugal", "fra": "France",
    "deu": "Germany", "ita": "Italy", "gbr": "Great Britain", "irx": "All Ireland",
}

# Excel country -> (region_code, zone_code). zone_code == region_code is the
# national zone. Italian zones come spelled two ways across releases.
COUNTRY_ZONES = {
    "Spain": ("esp", "esp"), "Poland": ("pol", "pol"), "Portugal": ("prt", "prt"),
    "France": ("fra", "fra"), "Germany": ("deu", "deu"), "Italy": ("ita", "ita"),
    "GB": ("gbr", "gbr"), "Ireland": ("irx", "irx"),
    "Italy North": ("ita", "ita_nor"), "Italy - North": ("ita", "ita_nor"),
    "Italy Central North": ("ita", "ita_cnor"), "Italy - C. North": ("ita", "ita_cnor"),
    "Italy Central South": ("ita", "ita_csud"), "Italy - C. South": ("ita", "ita_csud"),
    "Italy South": ("ita", "ita_sud"), "Italy - South": ("ita", "ita_sud"),
    "Italy Calabria": ("ita", "ita_cal"), "Italy - Calabria": ("ita", "ita_cal"),
    "Italy Sicily": ("ita", "ita_sic"), "Italy - Sicily": ("ita", "ita_sic"),
    "Italy Sardinia": ("ita", "ita_sar"), "Italy - Sardinia": ("ita", "ita_sar"),
}

ZONE_LABELS = {
    "ita_nor": "Italy North", "ita_cnor": "Italy Central North",
    "ita_csud": "Italy Central South", "ita_sud": "Italy South",
    "ita_cal": "Italy Calabria", "ita_sic": "Italy Sicily", "ita_sar": "Italy Sardinia",
}

# FX to EUR, stored in dim_currency_vintage.fx_units_per_eur (V519) and
# fx_as_of (V575) for visualisation only: facts keep the published currency.
# One rate per currency, overwritten with the most recent one (decided
# 2026-11-19): the last release row of the FX table in the Assumptions sheet,
# which the tracker owner keeps up to date. Stored as units per 1 EUR (ECB
# convention); value in EUR = observed_value / fx_units_per_eur.
ASSUMPTIONS_SHEET = "Assumptions"
FX_HEADER = "Aurora release"
FX_COLUMNS = {"GBP": "EUR per GBP", "PLN": "EUR per PLN"}   # EUR per 1 unit
FX_CURRENCIES = {"EUR", *FX_COLUMNS}

# Assumptions sheet: inflation by country and IMF vintage (V575 fact_inflation),
# the release -> IMF vintage table and the real base year.
VINTAGE_HEADERS = ("Prices date (Aurora, Baringa, etc.)", "Inflation date (IMF forecast)")
INFLATION_HEADER = "IMF Inflation rate, average consumer prices"   # over the vintage column
INFLATION_VARIABLE = "Inflation (annual % change)"
INFLATION_SKIP_COUNTRIES = {"World"}       # no market in the KDB
BASE_YEAR_LABEL = "Index to real ---"      # column B; the base year is in column C
INFLATION_SOURCE = "IMF WEO {vintage} (Tracker_precios.xlsx, Assumptions)"
INFLATION_MAPPING_VERSION = "2026-11-19.1"
INFLATION_SOURCE_REF = f"{ASSUMPTIONS_SHEET}|inflation"

# "Negative prices_prct" sheet -> fact_market_indicator (V575). The sheet has
# no technology: % of hours of the year with a price < 0, = 0 or <= 0.
NEG_SHEET = "Negative prices_prct"
NEG_HEADER_ROW = 6
NEG_DIM_HEADERS = ["Ref.", "Country", "Source", "Release year", "Release Month/quarter",
                   "Release date", "Scenario", "Units"]
NEG_COUNTRY_ALIASES = {"UK": "GB"}
NEG_MAPPING_VERSION = "2026-11-19.1"
# (source, Units) -> indicator_code. Aurora publishes one share of hours with a
# price <= 0, labelled '% hours <0' (Central) or '% hours' (High/Low, and every
# scenario since 2025): confirmed as <= 0 on 2026-11-19. Baringa splits < 0
# and = 0.
NEG_UNITS = {
    ("Aurora", "% hours <0"): "share_hours_le_0",
    ("Aurora", "% hours"): "share_hours_le_0",
    ("Baringa", "% hours <0"): "share_hours_lt_0",
    ("Baringa", "% hours =0"): "share_hours_eq_0",
}
NEG_UNITS_SKIPPED = {"% hours ≤0.5"}       # 4 Baringa rows, out of the first MVP
# Baringa publishes each scenario hourly and at 15 min since 2026-Q1: the
# suffix goes to time_resolution, the scenario keeps its name.
NEG_RESOLUTION_SUFFIXES = {" - hourly": "hourly", " - 15 min": "15min"}
# Rows whose release year is a typo in the sheet (measured 2026-11-19): they sit
# in the 2026 blocks and collide with the real 2025 rows. Keyed by Ref., with
# the values the row must still have, so a fixed sheet makes the run abort here.
NEG_ROW_FIXES = {
    170: (("Germany", "Aurora", "2025-Jan", "Low"), (2026, "Jan")),
    194: (("Germany", "Aurora", "2025-Apr", "Low"), (2026, "Apr")),
}
MARKET_INDICATORS = {
    "share_hours_le_0": dict(label="Share of hours with price <= 0", condition="le_0"),
    "share_hours_lt_0": dict(label="Share of hours with price < 0", condition="lt_0"),
    "share_hours_eq_0": dict(label="Share of hours with price = 0", condition="eq_0"),
}
INDICATOR_FAMILY = "price_occurrence"
INDICATOR_UNIT = "% of hours"

SCENARIO_FIXES = {"Low commodities": "Low Commodities"}
SCENARIO_FAMILIES = {"Central": "central", "Low": "low", "High": "high"}

CURTAILMENT = {
    "Uncurtailed": "uncurtailed", "Curtailed": "curtailed",
    "Curtailed below zero": "curtailed_below_zero", "Unknown": "unknown", "N/A": "n/a",
}

PUN_PREFIX = "PUN "
LOAD_PUN = False   # PUN series are out of the first MVP
INCL_NEG_SUFFIX = " (incl. negat. prices)"

# technology_name -> aggregated_group (every live technology has a group, V503)
TECHNOLOGIES = {
    "Onshore wind": "Onshore wind",
    "Fixed offshore wind": "Offshore wind",
    "Floating offshore wind": "Offshore wind",
    "Fixed solar PV": "Solar PV",
    "Tracking solar PV": "Solar PV",
}

# raw Technology view (without PUN prefix / incl. negat. suffix) ->
# ("tech", technology_name) or ("group", aggregated_group)
ALIASES = {
    "Onshore wind": ("tech", "Onshore wind"),
    "Fixed offshore wind": ("tech", "Fixed offshore wind"),
    "Floating offshore wind": ("tech", "Floating offshore wind"),
    "Fixed solar PV": ("tech", "Fixed solar PV"),
    "Tracking solar PV": ("tech", "Tracking solar PV"),
    "Solar PV Fixed Tilt": ("tech", "Fixed solar PV"),
    "Solar PV 1-axis": ("tech", "Tracking solar PV"),
    "Solar PV": ("group", "Solar PV"),
    "Offshore wind": ("group", "Offshore wind"),
}

NPT_SUFFIX = {"included": "_neg_incl", "excluded": "_neg_excl", "n/a": ""}
NPT_LABEL = {"included": "negative prices included",
             "excluded": "negative prices excluded", "n/a": None}

MONTHS = {calendar.month_abbr[m]: m for m in range(1, 13)}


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


def clean(v):
    return v.strip() if isinstance(v, str) else v


def make_release(src, cz, d, excel_row, unknown):
    """Release from the 'Release year' / 'Release Month/quarter' / 'Release date'
    columns, or None (and the problem recorded in `unknown`)."""
    label, ryear, mq = d["Release date"], d["Release year"], d["Release Month/quarter"]
    if label != f"{ryear}-{mq}":
        unknown["Release date (inconsistent with year/month)"].add(f"row {excel_row}: {label}")
        return None
    if mq in MONTHS:
        quarter, rdate = (MONTHS[mq] - 1) // 3 + 1, dt.date(int(ryear), MONTHS[mq], 1)
    elif re.fullmatch(r"Q[1-4]", str(mq)):
        quarter, rdate = int(mq[1]), None
    else:
        unknown["Release Month/quarter"].add(mq)
        return None
    if src is None or cz is None:
        return None
    return Release(src[0], cz[0], label, int(ryear), quarter, rdate)


def label_date(label: str) -> dt.date | None:
    """'2026-Oct' -> 2026-10-01, '2026-Q3' -> 2026-07-01, anything else -> None."""
    m = re.fullmatch(r"(\d{4})-(\w{3}|Q[1-4])", str(label or ""))
    if not m:
        return None
    y, p = int(m[1]), m[2]
    if p in MONTHS:
        return dt.date(y, MONTHS[p], 1)
    if p.startswith("Q"):
        return dt.date(y, 3 * int(p[1]) - 2, 1)
    return None


# ---------------------------------------------------------------------------
# 1. Read and map the workbook (no DB)
# ---------------------------------------------------------------------------

def parse(xlsx: Path, sheet: str):
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb[sheet]
    rows = ws.iter_rows(min_row=HEADER_ROW, values_only=True)
    header = [clean(h) for h in next(rows)]
    col = {}
    for name in DIM_HEADERS:
        if name not in header:
            sys.exit(f"ABORT: header {name!r} not found in row {HEADER_ROW}")
        col[name] = header.index(name)
    year_cols = {i: int(h) for i, h in enumerate(header)
                 if h is not None and str(h).isdigit()}

    unknown = collections.defaultdict(set)
    stats = collections.Counter()
    raw = []        # capture: (release, row dict, zone, curtailment, incl, qualifier, target, ...)
    price_raw = []  # market price: (release, row dict, zone, variable_code, row, excel_row)
    for excel_row, r in enumerate(rows, start=HEADER_ROW + 1):
        d = {n: clean(r[i]) for n, i in col.items()}
        if all(d[n] is None for n in DIM_HEADERS):
            continue
        stats["rows_read"] += 1
        scope = d["Scope"]
        if scope not in KNOWN_SCOPES:
            unknown["Scope"].add(scope)
            continue
        if scope not in LOADED_SCOPES:
            stats[f"skipped_scope:{scope}"] += 1
            continue
        stats[f"rows_{scope.lower()}"] += 1
        is_price = scope in MARKET_VARIABLES

        src = SOURCES.get(d["Source"])
        cz = COUNTRY_ZONES.get(d["Country"])
        curt = CURTAILMENT.get(d["Curtailed/uncurtailed"])
        for name, ok in (("Source", src), ("Country", cz), ("Curtailed/uncurtailed", curt)):
            if ok is None:
                unknown[name].add(d[name])

        tech = d["Technology view"] or ""
        qualifier = target = None
        incl = False
        if is_price:
            # a market price has no technology and no curtailment
            for name in ("Technology view", "Curtailed/uncurtailed"):
                if d[name] != "N/A":
                    unknown[f"{name} (must be N/A for Scope={scope})"].add(
                        f"row {excel_row}: {d[name]}")
            target = ("price", MARKET_VARIABLES[scope]["code"])
        else:
            if tech.startswith(PUN_PREFIX):
                if not LOAD_PUN:
                    stats["skipped_pun"] += 1
                    continue
                qualifier, tech = "PUN", tech[len(PUN_PREFIX):]
            incl = tech.endswith(INCL_NEG_SUFFIX)
            if incl:
                tech = tech[: -len(INCL_NEG_SUFFIX)]
            target = ALIASES.get(tech)
            if target is None:
                unknown["Technology view"].add(d["Technology view"])

        release = make_release(src, cz, d, excel_row, unknown)
        if None in (src, cz, curt, target, release):
            continue

        if is_price:
            price_raw.append((release, d, cz[1], target[1], r, excel_row))
        else:
            raw.append((release, d, cz[1], curt, incl, qualifier, target, tech, r, excel_row))

    if unknown:
        lines = [f"  {k}: {sorted(map(str, v))}" for k, v in unknown.items()]
        sys.exit("ABORT: unmapped values (add them to the constants):\n" + "\n".join(lines))

    # negative_price_treatment is decided per release
    by_release = collections.defaultdict(list)
    for item in raw:
        by_release[item[0]].append(item)
    npt_case = {}
    for rel, items in by_release.items():
        has_bz = any(i[3] == "curtailed_below_zero" for i in items)
        has_incl = any(i[4] for i in items)
        if has_bz and has_incl:
            sys.exit(f"ABORT: release {rel.source_code}/{rel.region_code}/{rel.label} has both "
                     "'Curtailed below zero' and '(incl. negat. prices)' series")
        npt_case[rel] = "below_zero" if has_bz else "incl_neg" if has_incl else "none"

    cells, non_numeric, seen = [], [], {}
    for rel, d, zone, curt, incl, qualifier, target, tech, r, excel_row in raw:
        case = npt_case[rel]
        if case == "below_zero":
            npt = "excluded" if curt == "curtailed_below_zero" else "included"
        elif case == "incl_neg":
            npt = "included" if incl else "excluded"
        else:
            npt = "n/a"
        if incl and curt == "unknown":
            curt = "uncurtailed"
        metric = Metric(curt, npt, qualifier)
        scenario = SCENARIO_FIXES.get(d["Scenario"], d["Scenario"])
        for i, year in year_cols.items():
            v = r[i]
            if v is None or (isinstance(v, str) and v.strip() == "-"):
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                non_numeric.append(f"row {excel_row} year {year}: {v!r}")
                continue
            c = Cell(rel, scenario, zone, target[0], target[1], metric,
                     d["Currency"], int(d["Year of the real currency"]), year, repr(v), tech)
            if c.grain in seen:
                sys.exit(f"ABORT: grain collision rows {seen[c.grain]} and {excel_row} "
                         f"({rel.label}, {scenario}, {zone}, {target[1]}, {metric.code}, {year})")
            seen[c.grain] = excel_row
            cells.append(c)

    price_cells = []
    for rel, d, zone, variable, r, excel_row in price_raw:
        scenario = SCENARIO_FIXES.get(d["Scenario"], d["Scenario"])
        for i, year in year_cols.items():
            v = r[i]
            if v is None or (isinstance(v, str) and v.strip() == "-"):
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                non_numeric.append(f"row {excel_row} year {year}: {v!r}")
                continue
            c = PriceCell(rel, scenario, zone, variable, d["Currency"],
                          int(d["Year of the real currency"]), year, repr(v))
            if c.grain in seen:
                sys.exit(f"ABORT: grain collision rows {seen[c.grain]} and {excel_row} "
                         f"({rel.label}, {scenario}, {zone}, {variable}, {year})")
            seen[c.grain] = excel_row
            price_cells.append(c)

    if non_numeric:
        sys.exit("ABORT: non-numeric values:\n  " + "\n  ".join(non_numeric[:50]))

    stats["cells"] = len(cells)
    stats["price_cells"] = len(price_cells)
    stats["releases"] = len({c.release for c in cells} | {c.release for c in price_cells})
    for case, n in collections.Counter(npt_case.values()).items():
        stats[f"releases_npt:{case}"] = n
    return cells, price_cells, stats


def parse_negative(xlsx: Path):
    """Read the negative-prices sheet into IndicatorCell rows (no DB)."""
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb[NEG_SHEET]
    rows = ws.iter_rows(min_row=NEG_HEADER_ROW, values_only=True)
    header = [clean(h) for h in next(rows)]
    col = {}
    for name in NEG_DIM_HEADERS:
        if name not in header:
            sys.exit(f"ABORT: header {name!r} not found in row {NEG_HEADER_ROW} of {NEG_SHEET!r}")
        col[name] = header.index(name)
    year_cols = {i: int(h) for i, h in enumerate(header)
                 if h is not None and str(h).isdigit()}

    unknown = collections.defaultdict(set)
    stats = collections.Counter()
    out, seen, fixes_seen = [], {}, set()
    for excel_row, r in enumerate(rows, start=NEG_HEADER_ROW + 1):
        d = {n: clean(r[i]) for n, i in col.items()}
        if all(d[n] is None for n in NEG_DIM_HEADERS):
            continue
        stats["neg_rows_read"] += 1
        ref = d["Ref."]
        if ref in NEG_ROW_FIXES:
            expect, (fix_year, fix_mq) = NEG_ROW_FIXES[ref]
            got = (d["Country"], d["Source"], d["Release date"], d["Scenario"])
            if got != expect:
                sys.exit(f"ABORT: {NEG_SHEET} Ref. {ref} (row {excel_row}) is {got}, NEG_ROW_FIXES "
                         f"expects {expect}: the sheet changed, review the fix")
            d["Release year"], d["Release Month/quarter"] = fix_year, fix_mq
            d["Release date"] = f"{fix_year}-{fix_mq}"
            fixes_seen.add(ref)
            stats["neg_rows_release_fixed"] += 1

        units = d["Units"]
        if units in NEG_UNITS_SKIPPED:
            stats[f"neg_skipped_units:{units}"] += 1
            continue
        src = SOURCES.get(d["Source"])
        cz = COUNTRY_ZONES.get(NEG_COUNTRY_ALIASES.get(d["Country"], d["Country"]))
        indicator = NEG_UNITS.get((d["Source"], units))
        for name, ok in (("Source", src), ("Country", cz)):
            if ok is None:
                unknown[f"{NEG_SHEET} {name}"].add(d[name])
        if indicator is None:
            unknown[f"{NEG_SHEET} (Source, Units)"].add((d["Source"], units))
        release = make_release(src, cz, d, excel_row, unknown)
        if None in (src, cz, indicator, release):
            continue

        scenario, resolution = d["Scenario"], "n/a"
        for suffix, res in NEG_RESOLUTION_SUFFIXES.items():
            if scenario.endswith(suffix):
                scenario, resolution = scenario[: -len(suffix)], res
        scenario = SCENARIO_FIXES.get(scenario, scenario)

        for i, year in year_cols.items():
            v = r[i]
            if v is None or (isinstance(v, str) and v.strip() == "-"):
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                value, flag = None, "non_numeric_source"
                stats["neg_cells_non_numeric"] += 1
            else:
                value, flag = repr(v), None
            c = IndicatorCell(release, scenario, cz[1], indicator, resolution, year, value, flag)
            if c.grain in seen:
                sys.exit(f"ABORT: {NEG_SHEET} grain collision rows {seen[c.grain]} and {excel_row} "
                         f"({release.source_code}, {release.region_code}, {release.label}, "
                         f"{scenario}, {resolution}, {indicator}, {year})")
            seen[c.grain] = excel_row
            out.append(c)

    if unknown:
        lines = [f"  {k}: {sorted(map(str, v))}" for k, v in unknown.items()]
        sys.exit("ABORT: unmapped values (add them to the constants):\n" + "\n".join(lines))
    missing_fixes = set(NEG_ROW_FIXES) - fixes_seen
    if missing_fixes:
        sys.exit(f"ABORT: NEG_ROW_FIXES refs not found in {NEG_SHEET}: {sorted(missing_fixes)} "
                 "(the sheet was fixed? remove them from the constant)")
    stats["neg_cells"] = len(out)
    stats["neg_releases"] = len({c.release for c in out})
    return out, stats


def parse_assumptions(xlsx: Path) -> Assumptions:
    """Read FX, base year, release -> IMF vintage and inflation from Assumptions."""
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    rows = [[clean(v) for v in r] for r in wb[ASSUMPTIONS_SHEET].iter_rows(values_only=True)]

    base_year = next((r[2] for r in rows if len(r) > 2 and r[1] == BASE_YEAR_LABEL), None)
    if not isinstance(base_year, int) or not 2000 <= base_year <= 2100:
        sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: no base year next to {BASE_YEAR_LABEL!r} (got {base_year!r})")

    hdr_i = next((i for i, r in enumerate(rows) if FX_HEADER in r), None)
    if hdr_i is None:
        sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: header {FX_HEADER!r} not found")
    hdr = rows[hdr_i]
    need = [FX_HEADER, *FX_COLUMNS.values(), *VINTAGE_HEADERS, INFLATION_HEADER]
    missing = [h for h in need if h not in hdr]
    if missing:
        sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: headers not found in row {hdr_i + 1}: {missing}")
    ix = {h: hdr.index(h) for h in need}
    body = rows[hdr_i + 1:]

    # FX: the most recent release row of the table
    fx_rows = []
    for n, r in enumerate(body):
        label = r[ix[FX_HEADER]]
        if label is None:
            continue
        when = label_date(label)
        rates = {cur: r[ix[h]] for cur, h in FX_COLUMNS.items()}
        if when is None or not all(isinstance(v, (int, float)) and v > 0 for v in rates.values()):
            sys.exit(f"ABORT: {ASSUMPTIONS_SHEET} FX row {hdr_i + n + 2}: {label!r} {rates}")
        fx_rows.append((when, n, label, rates))
    if not fx_rows:
        sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: FX table is empty")
    when, _, label, rates = max(fx_rows)
    fx = {"EUR": ("1", when, f"EUR (Tracker_precios.xlsx {ASSUMPTIONS_SHEET}, row {label})")}
    for cur, eur_per_unit in rates.items():
        units = (decimal.Decimal(1) / decimal.Decimal(repr(eur_per_unit))).quantize(decimal.Decimal("1e-8"))
        fx[cur] = (str(units), when,
                   f"{FX_COLUMNS[cur]} {eur_per_unit} (Tracker_precios.xlsx {ASSUMPTIONS_SHEET}, row {label})")

    # release label -> IMF vintage
    vintage_by_release = {}
    for r in body:
        rel, vin = r[ix[VINTAGE_HEADERS[0]]], r[ix[VINTAGE_HEADERS[1]]]
        if rel is None and vin is None:
            continue
        if rel is None or vin is None or label_date(vin) is None:
            sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: bad release -> IMF vintage row {rel!r} -> {vin!r}")
        if vintage_by_release.get(rel, vin) != vin:
            sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: release {rel!r} mapped to two IMF vintages")
        vintage_by_release[rel] = vin

    # inflation: vintage, country and variable columns, then one column per year
    c_vin = ix[INFLATION_HEADER]
    c_cty, c_var = c_vin + 1, c_vin + 2
    year_cols = {i: h for i, h in enumerate(hdr)
                 if i > c_var and isinstance(h, int) and 2000 <= h <= 2100}
    inflation, seen, unknown = [], set(), set()
    series = collections.defaultdict(list)
    for r in body:
        if len(r) <= c_var or r[c_var] != INFLATION_VARIABLE:
            continue
        vin, country = r[c_vin], r[c_cty]
        if country in INFLATION_SKIP_COUNTRIES:
            continue
        cz = COUNTRY_ZONES.get(country)
        if cz is None or cz[0] != cz[1]:
            unknown.add(country)
            continue
        for i, year in year_cols.items():
            v = r[i] if i < len(r) else None
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= -100:
                sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: inflation {country} {vin} {year} is {v!r}")
            key = (cz[0], vin, year)
            if key in seen:
                sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: inflation {key} appears twice")
            seen.add(key)
            inflation.append((cz[0], vin, year, repr(v)))
            series[(cz[0], vin)].append(year)
    if unknown:
        sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: inflation countries not mapped: {sorted(map(str, unknown))}")
    for key, years in series.items():
        if sorted(years) != list(range(min(years), max(years) + 1)):
            sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: inflation series {key} has missing years")
        if not min(years) <= base_year <= max(years):
            sys.exit(f"ABORT: {ASSUMPTIONS_SHEET}: inflation series {key} does not cover base year {base_year}")
    return Assumptions(base_year, fx, vintage_by_release, inflation)


def print_extra_summary(neg_cells, neg_stats, assumptions):
    for k in sorted(neg_stats):
        print(f"  {k}: {neg_stats[k]}")
    by = collections.Counter((c.release.source_code, c.indicator_code, c.resolution) for c in neg_cells)
    print("  indicator cells by source/indicator/resolution:")
    for k, n in sorted(by.items()):
        print(f"    {k[0]:8} {k[1]:18} {k[2]:7} {n}")
    a = assumptions
    print(f"  real base year: {a.base_year}")
    for cur, (rate, when, _) in sorted(a.fx.items()):
        print(f"  fx {cur}: {rate} per EUR (as of {when})")
    print(f"  release -> IMF vintage rows: {len(a.vintage_by_release)}")
    by = collections.Counter((reg, vin) for reg, vin, _, _ in a.inflation)
    print(f"  inflation series: {len(by)}, cells: {len(a.inflation)}, vintages: "
          f"{sorted({v for _, v in by})}")


def slices(cells):
    out = collections.defaultdict(list)
    for c in cells:
        out[c.release].append(c)
    return out


def slice_hash(cells) -> str:
    canon = sorted(
        [c.scenario, c.zone_code, "price", c.variable_code, "",
         c.currency, c.vintage, c.year, c.value] if isinstance(c, PriceCell) else
        [c.scenario, c.zone_code, c.target_kind, c.target_name, c.metric.code,
         c.currency, c.vintage, c.year, c.value] for c in cells)
    payload = json.dumps([MAPPING_VERSION, canon], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def print_parse_summary(cells, price_cells, stats):
    for k in sorted(stats):
        print(f"  {k}: {stats[k]}")
    by = collections.Counter((c.release.source_code, c.release.region_code) for c in cells)
    print("  cells by source/country:")
    for k, n in sorted(by.items()):
        print(f"    {k[0]:8} {k[1]:4} {n}")
    print("  metrics:")
    for m, n in sorted(collections.Counter(c.metric for c in cells).items(),
                       key=lambda x: x[0].code):
        print(f"    {m.code:45} {n}")
    print("  aggregated (as published) cells:",
          sum(1 for c in cells if c.target_kind == "group"))
    by = collections.Counter((c.release.source_code, c.variable_code) for c in price_cells)
    print("  market price cells by source/variable:")
    for k, n in sorted(by.items()):
        print(f"    {k[0]:8} {k[1]:12} {n}")


# ---------------------------------------------------------------------------
# 2. Write to the DB (one transaction)
# ---------------------------------------------------------------------------

WRITE_TABLES = ["dim_source", "dim_country", "dim_zone", "dim_release", "dim_scenario",
                "dim_currency_vintage", "dim_aggregated_technology", "dim_technology",
                "dim_technology_alias", "dim_technology_metric", "dim_market_variable",
                "etl_load", "fact_technology", "fact_technology_aggregated",
                "fact_market_price"]


def lookup(cur, sql, params=()):
    cur.execute(sql, params)
    return {tuple(r[:-1]) if len(r) > 2 else r[0]: r[-1] for r in cur.fetchall()}


def require(mapping, keys, what):
    missing = [k for k in keys if k not in mapping]
    if missing:
        sys.exit(f"ABORT: {what} not found alive after insert (soft-deleted row blocking "
                 f"the natural key?): {missing}")


def upsert_dimensions(cur, cells, price_cells, sources_used, assumptions, neg_cells=(),
                      extra_regions=()):
    created = collections.Counter()
    capture_cells, money_cells = cells, cells + price_cells
    cells = money_cells + list(neg_cells)   # shared geo/release/scenario dims see every kind

    def run(name, sql, rows):
        for row in rows:
            cur.execute(sql, row)
            created[name] += cur.rowcount

    run("dim_source", """
        INSERT INTO market.dim_source (source_code, source_label, source_type, created_by, updated_by)
        VALUES (%s, %s, 'forecast', session_user, session_user)
        ON CONFLICT (source_code) DO NOTHING""",
        [SOURCES[s] for s in sorted(sources_used)])
    src = lookup(cur, "SELECT source_code, source_id FROM market.dim_source WHERE deleted_at IS NULL")
    require(src, [SOURCES[s][0] for s in sources_used], "dim_source")

    regions = sorted({c.release.region_code for c in cells} | set(extra_regions))
    run("dim_country", """
        INSERT INTO market.dim_country (region_code, country_name, created_by, updated_by)
        VALUES (%s, %s, session_user, session_user)
        ON CONFLICT (region_code) DO NOTHING""",
        [(r, COUNTRIES[r]) for r in regions])
    ctry = lookup(cur, "SELECT region_code, country_id FROM market.dim_country WHERE deleted_at IS NULL")
    require(ctry, regions, "dim_country")

    zones = sorted({(c.release.region_code, c.zone_code) for c in cells}
                   | {(r, r) for r in regions})
    run("dim_zone", """
        INSERT INTO market.dim_zone (country_id, zone_code, display_label, is_national,
                                     created_by, updated_by)
        VALUES (%s, %s, %s, %s, session_user, session_user)
        ON CONFLICT (country_id, zone_code) DO NOTHING""",
        [(ctry[r], z, ZONE_LABELS.get(z, COUNTRIES[r]), z == r) for r, z in zones])
    zone = lookup(cur, """
        SELECT c.region_code, z.zone_code, z.zone_id FROM market.dim_zone z
        JOIN market.dim_country c USING (country_id) WHERE z.deleted_at IS NULL""")
    require(zone, zones, "dim_zone")

    releases = sorted({c.release for c in cells}, key=lambda r: (r.source_code, r.region_code, r.label))
    run("dim_release", """
        INSERT INTO market.dim_release (country_id, source_id, release_label, release_year,
                                        release_quarter, release_date, created_by, updated_by)
        VALUES (%s, %s, %s, %s, %s, %s, session_user, session_user)
        ON CONFLICT (source_id, country_id, release_label) DO NOTHING""",
        [(ctry[r.region_code], src[r.source_code], r.label, r.year, r.quarter, r.release_date)
         for r in releases])
    rel = lookup(cur, """
        SELECT s.source_code, c.region_code, r.release_label, r.release_id
        FROM market.dim_release r JOIN market.dim_source s USING (source_id)
        JOIN market.dim_country c ON c.country_id = r.country_id WHERE r.deleted_at IS NULL""")
    require(rel, [(r.source_code, r.region_code, r.label) for r in releases], "dim_release")

    scenarios = sorted({(c.release.source_code, c.scenario) for c in cells})
    run("dim_scenario", """
        INSERT INTO market.dim_scenario (source_id, scenario_code, display_label, scenario_family,
                                         created_by, updated_by)
        VALUES (%s, %s, %s, %s, session_user, session_user)
        ON CONFLICT (source_id, scenario_code) WHERE deleted_at IS NULL DO NOTHING""",
        [(src[s], slug(name), name, SCENARIO_FAMILIES.get(name, "other")) for s, name in scenarios])
    scen = lookup(cur, """
        SELECT s.source_code, d.scenario_code, d.scenario_id FROM market.dim_scenario d
        JOIN market.dim_source s USING (source_id) WHERE d.deleted_at IS NULL""")
    require(scen, [(s, slug(n)) for s, n in scenarios], "dim_scenario")

    vintages = sorted({(c.currency, c.vintage) for c in money_cells})
    run("dim_currency_vintage", """
        INSERT INTO market.dim_currency_vintage (currency_code, currency, price_vintage_year,
                                                 created_by, updated_by)
        VALUES (%s, %s, %s, session_user, session_user)
        ON CONFLICT (currency_code) DO NOTHING""",
        [(f"{cur_}_{y}", cur_, y) for cur_, y in vintages])
    cv = lookup(cur, "SELECT currency_code, currency_vintage_id FROM market.dim_currency_vintage "
                     "WHERE deleted_at IS NULL")
    require(cv, [f"{c}_{y}" for c, y in vintages], "dim_currency_vintage")

    # FX to EUR (V519, fx_as_of V575): the most recent rate of the Assumptions sheet
    cur.execute("""SELECT array_agg(column_name::text) FROM information_schema.columns
                   WHERE table_schema = 'market' AND table_name = 'dim_currency_vintage'
                     AND column_name IN ('fx_units_per_eur', 'fx_source', 'fx_as_of')""")
    fx_cols = set(cur.fetchone()[0] or [])
    if {"fx_units_per_eur", "fx_source"} <= fx_cols:
        unmapped = sorted({c for c, _ in vintages} - set(assumptions.fx))
        if unmapped:
            sys.exit(f"ABORT: currencies without a rate in {ASSUMPTIONS_SHEET}: {unmapped}")
        has_as_of = "fx_as_of" in fx_cols
        for currency, (rate, as_of, source) in sorted(assumptions.fx.items()):
            as_of = as_of if has_as_of else None
            cur.execute(f"""
                UPDATE market.dim_currency_vintage
                   SET fx_units_per_eur = %s::numeric, fx_source = %s,
                       {"fx_as_of = %s::date," if has_as_of else ""}
                       updated_at = now(), updated_by = session_user
                 WHERE currency = %s AND deleted_at IS NULL
                   AND (fx_units_per_eur IS DISTINCT FROM %s::numeric
                        OR fx_source IS DISTINCT FROM %s
                        {"OR fx_as_of IS DISTINCT FROM %s::date" if has_as_of else ""})""",
                (rate, source, *((as_of,) if has_as_of else ()), currency, rate, source,
                 *((as_of,) if has_as_of else ())))
            created["dim_currency_vintage:fx_updated"] += cur.rowcount
        if not has_as_of:
            print("  WARNING: dim_currency_vintage has no fx_as_of yet (V575 not deployed)")
    else:
        print("  WARNING: dim_currency_vintage has no fx columns yet (V519 not deployed): "
              "FX not written")

    groups = sorted(set(TECHNOLOGIES.values()))
    run("dim_aggregated_technology", """
        INSERT INTO market.dim_aggregated_technology (aggregated_group, created_by, updated_by)
        VALUES (%s, session_user, session_user)
        ON CONFLICT (aggregated_group) WHERE deleted_at IS NULL DO NOTHING""",
        [(g,) for g in groups])
    grp = lookup(cur, "SELECT aggregated_group, aggregated_technology_id "
                      "FROM market.dim_aggregated_technology WHERE deleted_at IS NULL")
    require(grp, groups, "dim_aggregated_technology")

    run("dim_technology", """
        INSERT INTO market.dim_technology (technology_name, aggregated_technology_id,
                                           created_by, updated_by)
        VALUES (%s, %s, session_user, session_user)
        ON CONFLICT (technology_name) WHERE deleted_at IS NULL DO NOTHING""",
        [(t, grp[g]) for t, g in sorted(TECHNOLOGIES.items())])
    cur.execute("SELECT technology_name, technology_id, aggregated_technology_id "
                "FROM market.dim_technology WHERE deleted_at IS NULL")
    tech, tech_group = {}, {}
    for name, tid, gid in cur.fetchall():
        tech[name], tech_group[name] = tid, gid
    require(tech, list(TECHNOLOGIES), "dim_technology")
    bad = [t for t, g in TECHNOLOGIES.items() if tech_group[t] != grp[g]]
    if bad:
        sys.exit(f"ABORT: live dim_technology rows belong to another group than the mapping: {bad}")

    alias_pairs = sorted({(c.release.source_code, c.raw_tech) for c in capture_cells})
    run("dim_technology_alias", """
        INSERT INTO market.dim_technology_alias (source_id, raw_group, raw_subgroup, technology_id,
                                                 aggregated_technology_id, created_by, updated_by)
        VALUES (%s, 'Capture', %s, %s, %s, session_user, session_user)
        ON CONFLICT (source_id, raw_group, raw_subgroup) WHERE deleted_at IS NULL DO NOTHING""",
        [(src[s], raw,
          tech[ALIASES[raw][1]] if ALIASES[raw][0] == "tech" else None,
          grp[ALIASES[raw][1]] if ALIASES[raw][0] == "group" else None)
         for s, raw in alias_pairs])
    cur.execute("""
        SELECT s.source_code, a.raw_subgroup, a.technology_id, a.aggregated_technology_id
        FROM market.dim_technology_alias a JOIN market.dim_source s USING (source_id)
        WHERE a.deleted_at IS NULL AND a.raw_group = 'Capture'""")
    live = {(s, raw): (t, g) for s, raw, t, g in cur.fetchall()}
    for s, raw in alias_pairs:
        kind, name = ALIASES[raw]
        want = (tech[name], None) if kind == "tech" else (None, grp[name])
        if live.get((s, raw)) != want:
            sys.exit(f"ABORT: live alias ({s}, Capture, {raw}) is {live.get((s, raw))}, "
                     f"mapping says {want}")

    metrics = sorted({c.metric for c in capture_cells}, key=lambda m: m.code)
    run("dim_technology_metric", """
        INSERT INTO market.dim_technology_metric (metric_code, display_label, metric_family,
            curtailment_basis, negative_price_treatment, qualifier, default_unit, is_monetary,
            created_by, updated_by)
        VALUES (%s, %s, 'capture_price', %s, %s, %s, 'currency/MWh', true,
                session_user, session_user)
        ON CONFLICT (metric_code) WHERE deleted_at IS NULL DO NOTHING""",
        [(m.code, m.label, m.curtailment_basis, m.negative_price_treatment, m.qualifier)
         for m in metrics])
    cur.execute("""SELECT metric_code, technology_metric_id, curtailment_basis,
                          negative_price_treatment, qualifier
                   FROM market.dim_technology_metric WHERE deleted_at IS NULL""")
    met = {}
    for code, mid, basis, npt, q in cur.fetchall():
        met[code] = (mid, basis, npt, q)
    require(met, [m.code for m in metrics], "dim_technology_metric")
    for m in metrics:
        if met[m.code][1:] != (m.curtailment_basis, m.negative_price_treatment, m.qualifier):
            sys.exit(f"ABORT: live metric {m.code} has attributes {met[m.code][1:]}, "
                     f"mapping says {(m.curtailment_basis, m.negative_price_treatment, m.qualifier)}")

    variables = {mv["code"]: mv for mv in MARKET_VARIABLES.values()
                 if mv["code"] in {c.variable_code for c in price_cells}}
    run("dim_market_variable", """
        INSERT INTO market.dim_market_variable (variable_code, display_label, variable_family,
            default_unit, description, created_by, updated_by)
        VALUES (%s, %s, %s, %s, %s, session_user, session_user)
        ON CONFLICT (variable_code) WHERE deleted_at IS NULL DO NOTHING""",
        [(mv["code"], mv["label"], mv["family"], mv["unit"], mv["description"])
         for _, mv in sorted(variables.items())])
    cur.execute("""SELECT variable_code, market_variable_id, variable_family, default_unit
                   FROM market.dim_market_variable WHERE deleted_at IS NULL""")
    var = {}
    for code, vid, family, unit in cur.fetchall():
        var[code] = (vid, family, unit)
    require(var, list(variables), "dim_market_variable")
    for code, mv in variables.items():
        if var[code][1:] != (mv["family"], mv["unit"]):
            sys.exit(f"ABORT: live market variable {code} has (family, unit) {var[code][1:]}, "
                     f"mapping says {(mv['family'], mv['unit'])}")

    ids = dict(src=src, ctry=ctry, zone=zone, rel=rel, scen=scen, cv=cv, grp=grp, tech=tech,
               met={k: v[0] for k, v in met.items()}, var={k: v[0] for k, v in var.items()})
    return ids, created


def retire_baseload_technology(cur):
    """Soft-delete every live 'baseload' row of the technology catalog and the live
    facts that point to it. Baseload is a market price (fact_market_price), not a
    technology. Returns a Counter of rows retired per table."""
    retired = collections.Counter()
    found = {
        "dim_aggregated_technology": ("aggregated_technology_id",
                                      "aggregated_group ILIKE %s"),
        "dim_technology": ("technology_id", "technology_name ILIKE %s"),
        "dim_technology_metric": ("technology_metric_id",
                                  "(metric_code ILIKE %s OR display_label ILIKE %s)"),
    }
    ids = {}
    for table, (pk, cond) in found.items():
        n_params = cond.count("%s")
        cur.execute(f"SELECT {pk}, * FROM market.{table} WHERE deleted_at IS NULL AND {cond}",
                    (BASELOAD_LIKE,) * n_params)
        rows = cur.fetchall()
        ids[table] = [r[0] for r in rows]
        for r in rows:
            print(f"  baseload in market.{table}: {r[1:4]}")

    # technologies of a baseload group count as baseload too
    if ids["dim_aggregated_technology"]:
        cur.execute("""SELECT technology_id FROM market.dim_technology
                       WHERE deleted_at IS NULL AND aggregated_technology_id = ANY(%s)""",
                    (ids["dim_aggregated_technology"],))
        ids["dim_technology"] = sorted(set(ids["dim_technology"]) |
                                       {r[0] for r in cur.fetchall()})

    def soft_delete(table, where, params):
        cur.execute(f"""
            UPDATE market.{table} SET deleted_at = now(), deleted_by = session_user,
                   updated_at = now(), updated_by = session_user
            WHERE deleted_at IS NULL AND ({where})""", params)
        retired[table] += cur.rowcount

    agg, tech, met = (ids["dim_aggregated_technology"], ids["dim_technology"],
                      ids["dim_technology_metric"])
    # facts first, then the catalog rows they point to
    soft_delete("fact_technology", "technology_id = ANY(%s) OR technology_metric_id = ANY(%s)",
                (tech, met))
    soft_delete("fact_technology_aggregated",
                "aggregated_technology_id = ANY(%s) OR technology_metric_id = ANY(%s)", (agg, met))
    soft_delete("dim_technology_alias",
                "technology_id = ANY(%s) OR aggregated_technology_id = ANY(%s) "
                "OR raw_group ILIKE %s OR raw_subgroup ILIKE %s",
                (tech, agg, BASELOAD_LIKE, BASELOAD_LIKE))
    soft_delete("dim_technology", "technology_id = ANY(%s)", (tech,))
    soft_delete("dim_aggregated_technology", "aggregated_technology_id = ANY(%s)", (agg,))
    soft_delete("dim_technology_metric", "technology_metric_id = ANY(%s)", (met,))
    return retired


def retire_pun(cur):
    """With LOAD_PUN off, soft-delete the live PUN metrics (qualifier 'PUN') and
    the live facts that use them. Returns a Counter of rows retired per table."""
    retired = collections.Counter()
    if LOAD_PUN:
        return retired
    cur.execute("""SELECT technology_metric_id, metric_code FROM market.dim_technology_metric
                   WHERE deleted_at IS NULL AND qualifier = 'PUN'""")
    rows = cur.fetchall()
    for mid, code in rows:
        print(f"  PUN metric to retire: {mid} {code}")
    met = [r[0] for r in rows]
    for table in ("fact_technology", "fact_technology_aggregated", "dim_technology_metric"):
        cur.execute(f"""
            UPDATE market.{table} SET deleted_at = now(), deleted_by = session_user,
                   updated_at = now(), updated_by = session_user
            WHERE deleted_at IS NULL AND technology_metric_id = ANY(%s)""", (met,))
        retired[table] += cur.rowcount
    return retired


FACT_UPSERT = """
    INSERT INTO market.{table} AS f
        (country_id, release_id, {target_col}, technology_metric_id, currency_vintage_id,
         observation_year, observed_value, unit, {extra_cols}source_id, scenario_id, zone_id,
         load_id, created_by, updated_by)
    SELECT country_id, release_id, {target_col}, technology_metric_id, currency_vintage_id,
           observation_year, observed_value, unit, {extra_vals}source_id, scenario_id, zone_id,
           load_id, session_user, session_user
    FROM stg WHERE {target_col} IS NOT NULL
    ON CONFLICT ON CONSTRAINT uq_{table}_grain DO UPDATE SET
        observed_value = EXCLUDED.observed_value,
        unit = EXCLUDED.unit,
        load_id = EXCLUDED.load_id,
        updated_at = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.unit IS DISTINCT FROM EXCLUDED.unit
                            OR f.deleted_at IS NOT NULL THEN now() ELSE f.updated_at END,
        updated_by = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.unit IS DISTINCT FROM EXCLUDED.unit
                            OR f.deleted_at IS NOT NULL THEN session_user ELSE f.updated_by END,
        deleted_at = NULL,
        deleted_by = NULL
    RETURNING (xmax = 0)
"""

FACT_CHANGED = """
    SELECT count(*) FROM stg s JOIN market.{table} f
      ON (f.country_id, f.release_id, f.scenario_id, f.zone_id, f.{target_col},
          f.technology_metric_id, f.currency_vintage_id, f.observation_year)
       = (s.country_id, s.release_id, s.scenario_id, s.zone_id, s.{target_col},
          s.technology_metric_id, s.currency_vintage_id, s.observation_year)
    WHERE f.observed_value IS DISTINCT FROM s.observed_value OR f.deleted_at IS NOT NULL
"""

FACT_TABLES = [
    ("fact_technology", "technology_id", "", ""),
    ("fact_technology_aggregated", "aggregated_technology_id",
     "aggregation_method, ", "'as_published', "),
]

PRICE_UPSERT = """
    INSERT INTO market.fact_market_price AS f
        (country_id, release_id, market_variable_id, currency_vintage_id, observation_year,
         observed_value, unit, source_id, scenario_id, zone_id, load_id, created_by, updated_by)
    SELECT country_id, release_id, market_variable_id, currency_vintage_id, observation_year,
           observed_value, unit, source_id, scenario_id, zone_id, load_id,
           session_user, session_user
    FROM stg_price
    ON CONFLICT ON CONSTRAINT uq_fact_market_price_grain DO UPDATE SET
        observed_value = EXCLUDED.observed_value,
        unit = EXCLUDED.unit,
        load_id = EXCLUDED.load_id,
        updated_at = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.unit IS DISTINCT FROM EXCLUDED.unit
                            OR f.deleted_at IS NOT NULL THEN now() ELSE f.updated_at END,
        updated_by = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.unit IS DISTINCT FROM EXCLUDED.unit
                            OR f.deleted_at IS NOT NULL THEN session_user ELSE f.updated_by END,
        deleted_at = NULL,
        deleted_by = NULL
    RETURNING (xmax = 0)
"""

PRICE_CHANGED = """
    SELECT count(*) FROM stg_price s JOIN market.fact_market_price f
      ON (f.country_id, f.release_id, f.scenario_id, f.zone_id, f.market_variable_id,
          f.currency_vintage_id, f.observation_year)
       = (s.country_id, s.release_id, s.scenario_id, s.zone_id, s.market_variable_id,
          s.currency_vintage_id, s.observation_year)
    WHERE f.observed_value IS DISTINCT FROM s.observed_value OR f.deleted_at IS NOT NULL
"""


V575_TABLES = ["normalization_setting", "fact_inflation", "dim_market_indicator",
               "fact_market_indicator"]

INDICATOR_UPSERT = """
    INSERT INTO market.fact_market_indicator AS f
        (country_id, release_id, source_id, scenario_id, zone_id, market_indicator_id,
         time_resolution, observation_year, observed_value, unit, data_quality_flag, load_id,
         created_by, updated_by)
    SELECT country_id, release_id, source_id, scenario_id, zone_id, market_indicator_id,
           time_resolution, observation_year, observed_value, unit, data_quality_flag, load_id,
           session_user, session_user
    FROM stg_indicator
    ON CONFLICT ON CONSTRAINT uq_fact_market_indicator_grain DO UPDATE SET
        observed_value = EXCLUDED.observed_value,
        unit = EXCLUDED.unit,
        data_quality_flag = EXCLUDED.data_quality_flag,
        load_id = EXCLUDED.load_id,
        updated_at = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.data_quality_flag IS DISTINCT FROM EXCLUDED.data_quality_flag
                            OR f.deleted_at IS NOT NULL THEN now() ELSE f.updated_at END,
        updated_by = CASE WHEN f.observed_value IS DISTINCT FROM EXCLUDED.observed_value
                            OR f.data_quality_flag IS DISTINCT FROM EXCLUDED.data_quality_flag
                            OR f.deleted_at IS NOT NULL THEN session_user ELSE f.updated_by END,
        deleted_at = NULL,
        deleted_by = NULL
    RETURNING (xmax = 0)
"""

INFLATION_UPSERT = """
    INSERT INTO market.fact_inflation AS f
        (country_id, inflation_vintage, inflation_year, inflation_pct, source_label, load_id,
         created_by, updated_by)
    SELECT country_id, inflation_vintage, inflation_year, inflation_pct, source_label, load_id,
           session_user, session_user
    FROM stg_inflation
    ON CONFLICT ON CONSTRAINT uq_fact_inflation_grain DO UPDATE SET
        inflation_pct = EXCLUDED.inflation_pct,
        source_label = EXCLUDED.source_label,
        load_id = EXCLUDED.load_id,
        updated_at = CASE WHEN f.inflation_pct IS DISTINCT FROM EXCLUDED.inflation_pct
                            OR f.deleted_at IS NOT NULL THEN now() ELSE f.updated_at END,
        updated_by = CASE WHEN f.inflation_pct IS DISTINCT FROM EXCLUDED.inflation_pct
                            OR f.deleted_at IS NOT NULL THEN session_user ELSE f.updated_by END,
        deleted_at = NULL,
        deleted_by = NULL
    RETURNING (xmax = 0)
"""


def v575_deployed(cur) -> bool:
    cur.execute("SELECT count(*) FROM unnest(%s::text[]) t WHERE to_regclass('market.' || t) IS NOT NULL",
                (V575_TABLES,))
    n = cur.fetchone()[0]
    if 0 < n < len(V575_TABLES):
        sys.exit(f"ABORT: only {n} of the V575 tables exist: {V575_TABLES}")
    return n == len(V575_TABLES)


def indicator_hash(rel, cells) -> str:
    # the release goes in the hash: two releases can publish identical values
    # (Aurora Spain and Portugal, Italy all zeros) and file_hash is unique among 'ok' loads
    canon = sorted([c.scenario, c.zone_code, c.indicator_code, c.resolution, c.year,
                    c.value, c.flag] for c in cells)
    payload = json.dumps(["indicator", NEG_MAPPING_VERSION,
                          [rel.source_code, rel.region_code, rel.label], canon],
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def write_normalization(cur, ids, assumptions, totals):
    """Base year, release -> IMF vintage and inflation series (V575)."""
    # one live row in normalization_setting
    cur.execute("""SELECT normalization_setting_id, real_base_year FROM market.normalization_setting
                   WHERE deleted_at IS NULL AND is_current""")
    row = cur.fetchone()
    desc = f"Real base year from Tracker_precios.xlsx {ASSUMPTIONS_SHEET}!C10"
    if row is None:
        cur.execute("""INSERT INTO market.normalization_setting (real_base_year, description,
                       created_by, updated_by) VALUES (%s, %s, session_user, session_user)""",
                    (assumptions.base_year, desc))
        totals["normalization_setting:inserted"] += 1
    elif row[1] != assumptions.base_year:
        cur.execute("""UPDATE market.normalization_setting SET real_base_year = %s, description = %s,
                       updated_at = now(), updated_by = session_user
                       WHERE normalization_setting_id = %s""", (assumptions.base_year, desc, row[0]))
        totals["normalization_setting:updated"] += 1

    # release -> IMF vintage, by release label (the tracker's table is by label)
    cur.execute("SELECT DISTINCT release_label FROM market.dim_release WHERE deleted_at IS NULL")
    labels = sorted(r[0] for r in cur.fetchall())
    unmapped = [lbl for lbl in labels if lbl not in assumptions.vintage_by_release]
    for lbl in labels:
        vin = assumptions.vintage_by_release.get(lbl)
        cur.execute("""UPDATE market.dim_release SET inflation_vintage = %s,
                       updated_at = now(), updated_by = session_user
                       WHERE release_label = %s AND deleted_at IS NULL
                         AND inflation_vintage IS DISTINCT FROM %s""", (vin, lbl, vin))
        totals["dim_release:inflation_vintage_updated"] += cur.rowcount
    if unmapped:
        print(f"  WARNING: releases without IMF vintage in {ASSUMPTIONS_SHEET} "
              f"(their real/nominal values stay NULL): {unmapped}")

    # inflation series: one etl_load for the whole table, skipped if unchanged
    canon = sorted(list(x) for x in assumptions.inflation)
    h = hashlib.sha256(json.dumps(["inflation", INFLATION_MAPPING_VERSION, canon],
                                  separators=(",", ":")).encode()).hexdigest()
    cur.execute("""SELECT 1 FROM market.etl_load WHERE file_hash = %s AND status = 'ok'
                   AND deleted_at IS NULL""", (h,))
    if cur.fetchone():
        totals["inflation_skipped_same_hash"] += 1
        return
    cur.execute("""
        INSERT INTO market.etl_load (source_id, country_id, source_file, file_hash, rows_loaded,
                                     status, source_ref, created_by, updated_by)
        VALUES (NULL, NULL, %s, %s, %s, 'ok', %s, session_user, session_user)
        RETURNING load_id""", ("Tracker_precios.xlsx", h, len(canon), INFLATION_SOURCE_REF))
    load_id = cur.fetchone()[0]
    cur.execute("""CREATE TEMP TABLE stg_inflation (country_id BIGINT, inflation_vintage VARCHAR(20),
                   inflation_year SMALLINT, inflation_pct NUMERIC, source_label VARCHAR(255),
                   load_id BIGINT) ON COMMIT DROP""")
    with cur.copy("COPY stg_inflation FROM STDIN") as cp:
        for region, vin, year, pct in assumptions.inflation:
            cp.write_row((ids["ctry"][region], vin, year, pct,
                          INFLATION_SOURCE.format(vintage=vin), load_id))
    cur.execute("""SELECT count(*) FROM stg_inflation s JOIN market.fact_inflation f
                   USING (country_id, inflation_vintage, inflation_year)
                   WHERE f.inflation_pct IS DISTINCT FROM s.inflation_pct OR f.deleted_at IS NOT NULL""")
    totals["fact_inflation:changed"] += cur.fetchone()[0]
    cur.execute(INFLATION_UPSERT)
    totals["fact_inflation:inserted"] += sum(1 for (ins,) in cur.fetchall() if ins)
    cur.execute("""UPDATE market.fact_inflation SET deleted_at = now(), deleted_by = session_user,
                   updated_at = now(), updated_by = session_user
                   WHERE deleted_at IS NULL AND load_id <> %s""", (load_id,))
    totals["fact_inflation:soft_deleted"] += cur.rowcount
    cur.execute("""UPDATE market.etl_load SET status = 'rolled_back', updated_at = now(),
                   updated_by = session_user
                   WHERE source_ref = %s AND source_id IS NULL AND country_id IS NULL
                     AND status = 'ok' AND deleted_at IS NULL AND load_id <> %s""",
                (INFLATION_SOURCE_REF, load_id))
    totals["inflation_previous_loads_rolled_back"] += cur.rowcount


def write_indicators(cur, ids, neg_cells, xlsx: Path, totals):
    """dim_market_indicator and fact_market_indicator, one slice per release (V575)."""
    codes = sorted({c.indicator_code for c in neg_cells})
    for code in codes:
        mi = MARKET_INDICATORS[code]
        cur.execute("""
            INSERT INTO market.dim_market_indicator (indicator_code, display_label, indicator_family,
                price_condition, default_unit, description, created_by, updated_by)
            VALUES (%s, %s, %s, %s, %s, %s, session_user, session_user)
            ON CONFLICT (indicator_code) WHERE deleted_at IS NULL DO NOTHING""",
            (code, mi["label"], INDICATOR_FAMILY, mi["condition"], INDICATOR_UNIT,
             f"Tracker_precios.xlsx, sheet {NEG_SHEET}"))
        totals["dim_market_indicator:inserted"] += cur.rowcount
    cur.execute("""SELECT indicator_code, market_indicator_id, indicator_family, price_condition, default_unit
                   FROM market.dim_market_indicator WHERE deleted_at IS NULL""")
    ind = {code: (iid, fam, cond, unit) for code, iid, fam, cond, unit in cur.fetchall()}
    require(ind, codes, "dim_market_indicator")
    for code in codes:
        want = (INDICATOR_FAMILY, MARKET_INDICATORS[code]["condition"], INDICATOR_UNIT)
        if ind[code][1:] != want:
            sys.exit(f"ABORT: live market indicator {code} has {ind[code][1:]}, mapping says {want}")

    cur.execute("""CREATE TEMP TABLE stg_indicator (
        country_id BIGINT, release_id BIGINT, source_id BIGINT, scenario_id BIGINT, zone_id BIGINT,
        market_indicator_id BIGINT, time_resolution VARCHAR(20), observation_year SMALLINT,
        observed_value NUMERIC, unit VARCHAR(100), data_quality_flag VARCHAR(50), load_id BIGINT)
        ON COMMIT DROP""")
    for rel, rcells in sorted(slices(neg_cells).items(),
                              key=lambda x: (x[0].source_code, x[0].region_code, x[0].label)):
        h = indicator_hash(rel, rcells)
        cur.execute("""SELECT 1 FROM market.etl_load WHERE file_hash = %s AND status = 'ok'
                       AND deleted_at IS NULL""", (h,))
        if cur.fetchone():
            totals["indicator_slices_skipped_same_hash"] += 1
            continue
        sid, cid = ids["src"][rel.source_code], ids["ctry"][rel.region_code]
        source_ref = f"{NEG_SHEET}|{rel.label}"
        cur.execute("""
            INSERT INTO market.etl_load (source_id, country_id, source_file, file_hash, rows_loaded,
                                         status, source_ref, created_by, updated_by)
            VALUES (%s, %s, %s, %s, %s, 'ok', %s, session_user, session_user)
            RETURNING load_id""", (sid, cid, xlsx.name, h, len(rcells), source_ref))
        load_id = cur.fetchone()[0]
        release_id = ids["rel"][(rel.source_code, rel.region_code, rel.label)]
        cur.execute("TRUNCATE stg_indicator")
        with cur.copy("COPY stg_indicator FROM STDIN") as cp:
            for c in rcells:
                cp.write_row((cid, release_id, sid, ids["scen"][(rel.source_code, slug(c.scenario))],
                              ids["zone"][(rel.region_code, c.zone_code)], ind[c.indicator_code][0],
                              c.resolution, c.year, c.value, INDICATOR_UNIT, c.flag, load_id))
        cur.execute("""
            SELECT count(*) FROM stg_indicator s JOIN market.fact_market_indicator f
              ON (f.country_id, f.release_id, f.scenario_id, f.zone_id, f.market_indicator_id,
                  f.time_resolution, f.observation_year)
               = (s.country_id, s.release_id, s.scenario_id, s.zone_id, s.market_indicator_id,
                  s.time_resolution, s.observation_year)
            WHERE f.observed_value IS DISTINCT FROM s.observed_value OR f.deleted_at IS NOT NULL""")
        totals["fact_market_indicator:changed"] += cur.fetchone()[0]
        cur.execute(INDICATOR_UPSERT)
        totals["fact_market_indicator:inserted"] += sum(1 for (ins,) in cur.fetchall() if ins)
        cur.execute("""
            UPDATE market.fact_market_indicator SET deleted_at = now(), deleted_by = session_user,
                   updated_at = now(), updated_by = session_user
            WHERE release_id = %s AND deleted_at IS NULL AND load_id <> %s""", (release_id, load_id))
        totals["fact_market_indicator:soft_deleted"] += cur.rowcount
        cur.execute("""
            UPDATE market.etl_load SET status = 'rolled_back', updated_at = now(),
                   updated_by = session_user
            WHERE source_id = %s AND country_id = %s AND source_ref = %s AND status = 'ok'
              AND deleted_at IS NULL AND load_id <> %s""", (sid, cid, source_ref, load_id))
        totals["indicator_previous_loads_rolled_back"] += cur.rowcount
        totals["indicator_slices_loaded"] += 1


def run(cells, price_cells, neg_cells, assumptions, xlsx: Path, sheet: str, confirm: bool) -> None:
    import psycopg

    kwargs = {}
    if not os.environ.get("PGAPPNAME"):
        kwargs["application_name"] = \
            f"claude-code:{os.environ.get('PGUSER', 'unknown')}:market-tracker-load"
    conn = psycopg.connect("", **kwargs)
    conn.autocommit = False
    cur = conn.cursor()
    cur.execute("SET LOCAL lock_timeout = '5s'")
    cur.execute("SET LOCAL statement_timeout = '600s'")

    cur.execute("SELECT session_user, current_database(), inet_server_addr()")
    who, db, host = cur.fetchone()
    print(f"  connected as {who} to {db} ({os.environ.get('PGHOST', host)})")
    has_v575 = v575_deployed(cur)
    if not has_v575:
        print("  WARNING: V575 not deployed: negative prices, inflation and base year not written")
        neg_cells = []
    missing = []
    for t in WRITE_TABLES + (V575_TABLES if has_v575 else []):
        cur.execute("SELECT has_table_privilege(%s, 'SELECT') AND has_table_privilege(%s, 'INSERT') "
                    "AND has_table_privilege(%s, 'UPDATE')", (f"market.{t}",) * 3)
        if not cur.fetchone()[0]:
            missing.append(t)
    if missing:
        sys.exit(f"ABORT: {who} lacks SELECT/INSERT/UPDATE on market.{missing} "
                 "(grant it through the Digital Atlas panel, role market_writer)")

    retired = retire_baseload_technology(cur)
    retired_pun = retire_pun(cur)

    sources_used = {s for s, (code, _) in SOURCES.items()
                    if code in {c.release.source_code for c in cells + price_cells + neg_cells}}
    ids, created = upsert_dimensions(
        cur, cells, price_cells, sources_used, assumptions, neg_cells,
        extra_regions={reg for reg, _, _, _ in assumptions.inflation} if has_v575 else ())

    cur.execute("""CREATE TEMP TABLE stg (
        country_id BIGINT, release_id BIGINT, scenario_id BIGINT, zone_id BIGINT,
        technology_id BIGINT, aggregated_technology_id BIGINT, technology_metric_id BIGINT,
        currency_vintage_id BIGINT, observation_year SMALLINT, observed_value NUMERIC,
        unit VARCHAR(100), source_id BIGINT, load_id BIGINT) ON COMMIT DROP""")
    cur.execute("""CREATE TEMP TABLE stg_price (
        country_id BIGINT, release_id BIGINT, scenario_id BIGINT, zone_id BIGINT,
        market_variable_id BIGINT, currency_vintage_id BIGINT, observation_year SMALLINT,
        observed_value NUMERIC, unit VARCHAR(100), source_id BIGINT, load_id BIGINT)
        ON COMMIT DROP""")
    units = {mv["code"]: mv["unit"] for mv in MARKET_VARIABLES.values()}

    totals = collections.Counter()
    for rel, rcells in sorted(slices(cells + price_cells).items(),
                              key=lambda x: (x[0].source_code, x[0].region_code, x[0].label)):
        h = slice_hash(rcells)
        sid, cid = ids["src"][rel.source_code], ids["ctry"][rel.region_code]
        cur.execute("""SELECT 1 FROM market.etl_load WHERE file_hash = %s AND status = 'ok'
                       AND deleted_at IS NULL""", (h,))
        if cur.fetchone():
            totals["slices_skipped_same_hash"] += 1
            continue

        source_ref = f"{sheet}|{rel.label}"
        cur.execute("""
            INSERT INTO market.etl_load (source_id, country_id, source_file, file_hash, rows_loaded,
                                         status, source_ref, created_by, updated_by)
            VALUES (%s, %s, %s, %s, %s, 'ok', %s, session_user, session_user)
            RETURNING load_id""", (sid, cid, xlsx.name, h, len(rcells), source_ref))
        load_id = cur.fetchone()[0]
        release_id = ids["rel"][(rel.source_code, rel.region_code, rel.label)]

        tcells = [c for c in rcells if isinstance(c, Cell)]
        pcells = [c for c in rcells if isinstance(c, PriceCell)]

        cur.execute("TRUNCATE stg_price")
        with cur.copy("COPY stg_price FROM STDIN") as cp:
            for c in pcells:
                cp.write_row((
                    cid, release_id, ids["scen"][(rel.source_code, slug(c.scenario))],
                    ids["zone"][(rel.region_code, c.zone_code)], ids["var"][c.variable_code],
                    ids["cv"][f"{c.currency}_{c.vintage}"], c.year, c.value,
                    units[c.variable_code].replace("currency", c.currency), sid, load_id))
        cur.execute(PRICE_CHANGED)
        totals["fact_market_price:changed"] += cur.fetchone()[0]
        cur.execute(PRICE_UPSERT)
        totals["fact_market_price:inserted"] += sum(1 for (ins,) in cur.fetchall() if ins)
        cur.execute("""
            UPDATE market.fact_market_price SET deleted_at = now(), deleted_by = session_user,
                   updated_at = now(), updated_by = session_user
            WHERE release_id = %s AND deleted_at IS NULL AND load_id <> %s""",
            (release_id, load_id))
        totals["fact_market_price:soft_deleted"] += cur.rowcount

        cur.execute("TRUNCATE stg")
        with cur.copy("COPY stg FROM STDIN") as cp:
            for c in tcells:
                cp.write_row((
                    cid, release_id, ids["scen"][(rel.source_code, slug(c.scenario))],
                    ids["zone"][(rel.region_code, c.zone_code)],
                    ids["tech"][c.target_name] if c.target_kind == "tech" else None,
                    ids["grp"][c.target_name] if c.target_kind == "group" else None,
                    ids["met"][c.metric.code], ids["cv"][f"{c.currency}_{c.vintage}"],
                    c.year, c.value, f"{c.currency}/MWh", sid, load_id))

        for table, target_col, extra_cols, extra_vals in FACT_TABLES:
            cur.execute(FACT_CHANGED.format(table=table, target_col=target_col))
            totals[f"{table}:changed"] += cur.fetchone()[0]
            cur.execute(FACT_UPSERT.format(table=table, target_col=target_col,
                                           extra_cols=extra_cols, extra_vals=extra_vals))
            ins = sum(1 for (inserted,) in cur.fetchall() if inserted)
            totals[f"{table}:inserted"] += ins
            # cells of this release that are no longer in the sheet
            cur.execute(f"""
                UPDATE market.{table} SET deleted_at = now(), deleted_by = session_user,
                       updated_at = now(), updated_by = session_user
                WHERE release_id = %s AND deleted_at IS NULL AND load_id <> %s""",
                (release_id, load_id))
            totals[f"{table}:soft_deleted"] += cur.rowcount

        cur.execute("""
            UPDATE market.etl_load SET status = 'rolled_back', updated_at = now(),
                   updated_by = session_user
            WHERE source_id = %s AND country_id = %s AND source_ref = %s AND status = 'ok'
              AND deleted_at IS NULL AND load_id <> %s""", (sid, cid, source_ref, load_id))
        totals["previous_loads_rolled_back"] += cur.rowcount
        totals["slices_loaded"] += 1

    # the fact's country must be its release's country (V412: only the loader keeps it;
    # fact_market_price has it in its composite FK, so it cannot drift)
    for table, *_ in FACT_TABLES:
        cur.execute(f"""SELECT count(*) FROM market.{table} f JOIN market.dim_release r
                        USING (release_id) WHERE f.country_id <> r.country_id""")
        bad = cur.fetchone()[0]
        if bad:
            sys.exit(f"ABORT: {bad} rows in market.{table} with country_id <> release country")

    if has_v575:
        write_indicators(cur, ids, neg_cells, xlsx, totals)
        write_normalization(cur, ids, assumptions, totals)   # after every release exists

    print("  baseload retired from the technology catalog:")
    for k in sorted(retired):
        print(f"    {k}: {retired[k]}")
    print("  PUN retired (LOAD_PUN = False):")
    for k in sorted(retired_pun):
        print(f"    {k}: {retired_pun[k]}")
    print("  dimensions created:")
    for k in sorted(created):
        print(f"    {k}: {created[k]}")
    print("  facts / loads:")
    for k in sorted(totals):
        print(f"    {k}: {totals[k]}")

    if confirm:
        conn.commit()
        print("COMMITTED")
    else:
        conn.rollback()
        print("DRY RUN — rolled back (use --confirm to write)")
    conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("xlsx", type=Path)
    ap.add_argument("--sheet", default="Forecast (raw)")
    ap.add_argument("--parse-only", action="store_true", help="read and map, no DB")
    ap.add_argument("--confirm", action="store_true", help="commit (default: dry run)")
    a = ap.parse_args()

    print(f"Reading {a.xlsx.name} / {a.sheet!r} (mapping {MAPPING_VERSION})")
    cells, price_cells, stats = parse(a.xlsx, a.sheet)
    print_parse_summary(cells, price_cells, stats)
    print(f"Reading {NEG_SHEET!r} (mapping {NEG_MAPPING_VERSION}) and {ASSUMPTIONS_SHEET!r} "
          f"(mapping {INFLATION_MAPPING_VERSION})")
    neg_cells, neg_stats = parse_negative(a.xlsx)
    assumptions = parse_assumptions(a.xlsx)
    print_extra_summary(neg_cells, neg_stats, assumptions)
    if a.parse_only:
        return
    run(cells, price_cells, neg_cells, assumptions, a.xlsx, a.sheet, a.confirm)


if __name__ == "__main__":
    main()
