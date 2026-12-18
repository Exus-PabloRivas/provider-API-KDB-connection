"""Idempotent writer into the KDB `market` schema (one transaction).

Moved verbatim from legacy/market_loader.py (milestone 1). The only changes:
the connection is opened by the caller (provider_kdb.db.connection), and the
source file name is passed as text instead of a Path.
"""

import collections
import hashlib
import json
import os
import sys

from provider_kdb.core.catalog import (
    ALIASES, ASSUMPTIONS_SHEET, BASELOAD_LIKE, COUNTRIES, INDICATOR_FAMILY, INDICATOR_UNIT,
    INFLATION_MAPPING_VERSION, INFLATION_SOURCE, INFLATION_SOURCE_REF, LOAD_PUN,
    MARKET_INDICATORS, MARKET_VARIABLES, NEG_SHEET, SCENARIO_FAMILIES, SOURCES,
    TECHNOLOGIES, ZONE_LABELS,
)
from provider_kdb.core.hashing import indicator_hash, slice_hash, slices
from provider_kdb.core.model import Cell, PriceCell, slug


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


def write_indicators(cur, ids, neg_cells, source_file: str, totals):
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
            RETURNING load_id""", (sid, cid, source_file, h, len(rcells), source_ref))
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


def run(conn, cells, price_cells, neg_cells, assumptions, source_file: str, sheet: str,
        confirm: bool) -> None:
    """Write every slice in one transaction; commit only with confirm=True.

    `conn` comes from provider_kdb.db.connection.connect() (autocommit off).
    `source_file` is stored in etl_load.source_file and `sheet` prefixes
    etl_load.source_ref, exactly as the legacy loader did with the xlsx name.
    """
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
            RETURNING load_id""", (sid, cid, source_file, h, len(rcells), source_ref))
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
        write_indicators(cur, ids, neg_cells, source_file, totals)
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
