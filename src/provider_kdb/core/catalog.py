"""KDB `market` catalog constants and mapping versions shared by every source.

Moved verbatim from legacy/market_loader.py (milestone 1). Some names still
carry the tracker's vocabulary (sheet names in source_ref and descriptions);
they stay as they are so the rows written do not change.
"""

MAPPING_VERSION = "2026-11-11.1"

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

ASSUMPTIONS_SHEET = "Assumptions"

INFLATION_SOURCE = "IMF WEO {vintage} (Tracker_precios.xlsx, Assumptions)"
INFLATION_MAPPING_VERSION = "2026-11-19.1"
INFLATION_SOURCE_REF = f"{ASSUMPTIONS_SHEET}|inflation"

NEG_SHEET = "Negative prices_prct"

NEG_MAPPING_VERSION = "2026-11-19.1"

MARKET_INDICATORS = {
    "share_hours_le_0": dict(label="Share of hours with price <= 0", condition="le_0"),
    "share_hours_lt_0": dict(label="Share of hours with price < 0", condition="lt_0"),
    "share_hours_eq_0": dict(label="Share of hours with price = 0", condition="eq_0"),
}
INDICATOR_FAMILY = "price_occurrence"
INDICATOR_UNIT = "% of hours"

SCENARIO_FAMILIES = {"Central": "central", "Low": "low", "High": "high"}

LOAD_PUN = False   # PUN series are out of the first MVP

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
