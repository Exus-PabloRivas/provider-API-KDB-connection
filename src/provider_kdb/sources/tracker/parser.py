"""Read Tracker_precios.xlsx into cells (no database).

Moved verbatim from legacy/market_loader.py (milestone 1).
"""

from __future__ import annotations

import collections
import datetime as dt
import decimal
import re
import sys
from pathlib import Path

import openpyxl

from provider_kdb.core.catalog import (
    ASSUMPTIONS_SHEET, COUNTRY_ZONES, LOAD_PUN, MARKET_VARIABLES, NEG_SHEET, SOURCES,
    ALIASES,
)
from provider_kdb.core.model import Assumptions, Cell, IndicatorCell, Metric, PriceCell, Release
from provider_kdb.sources.tracker.mapping import (
    BASE_YEAR_LABEL, CURTAILMENT, DIM_HEADERS, FX_COLUMNS, FX_HEADER, HEADER_ROW,
    INCL_NEG_SUFFIX, INFLATION_HEADER, INFLATION_SKIP_COUNTRIES, INFLATION_VARIABLE,
    KNOWN_SCOPES, LOADED_SCOPES, MONTHS, NEG_COUNTRY_ALIASES, NEG_DIM_HEADERS,
    NEG_HEADER_ROW, NEG_RESOLUTION_SUFFIXES, NEG_ROW_FIXES, NEG_UNITS, NEG_UNITS_SKIPPED,
    PUN_PREFIX, SCENARIO_FIXES, VINTAGE_HEADERS,
)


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
