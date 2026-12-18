"""Console summaries of parsed cells.

Moved verbatim from legacy/market_loader.py (milestone 1).
"""

import collections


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
