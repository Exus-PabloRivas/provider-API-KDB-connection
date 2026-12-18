"""Layout and raw-value mappings of the Tracker_precios.xlsx workbook.

Moved verbatim from legacy/market_loader.py (milestone 1).
"""

import calendar

HEADER_ROW = 6
DIM_HEADERS = ["Ref.", "Country", "Source", "Release year", "Release Month/quarter",
               "Release date", "Scenario", "Curtailed/uncurtailed", "Scope",
               "Technology view", "Currency", "Year of the real currency"]
LOADED_SCOPES = {"Capture", "Baseload"}
KNOWN_SCOPES = {"Capture", "Baseload", "Commodity"}

# FX to EUR, stored in dim_currency_vintage.fx_units_per_eur (V519) and
# fx_as_of (V575) for visualisation only: facts keep the published currency.
# One rate per currency, overwritten with the most recent one (decided
# 2026-11-19): the last release row of the FX table in the Assumptions sheet,
# which the tracker owner keeps up to date. Stored as units per 1 EUR (ECB
# convention); value in EUR = observed_value / fx_units_per_eur.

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

# "Negative prices_prct" sheet -> fact_market_indicator (V575). The sheet has
# no technology: % of hours of the year with a price < 0, = 0 or <= 0.

NEG_HEADER_ROW = 6
NEG_DIM_HEADERS = ["Ref.", "Country", "Source", "Release year", "Release Month/quarter",
                   "Release date", "Scenario", "Units"]
NEG_COUNTRY_ALIASES = {"UK": "GB"}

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

SCENARIO_FIXES = {"Low commodities": "Low Commodities"}

CURTAILMENT = {
    "Uncurtailed": "uncurtailed", "Curtailed": "curtailed",
    "Curtailed below zero": "curtailed_below_zero", "Unknown": "unknown", "N/A": "n/a",
}

PUN_PREFIX = "PUN "

INCL_NEG_SUFFIX = " (incl. negat. prices)"

MONTHS = {calendar.month_abbr[m]: m for m in range(1, 13)}
