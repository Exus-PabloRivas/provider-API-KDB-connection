"""Slices and content hashes (etl_load.file_hash) used for idempotency.

Moved verbatim from legacy/market_loader.py (milestone 1). A hash depends on
the cells and the mapping version only, never on the file they came from.
"""

import collections
import hashlib
import json

from provider_kdb.core.catalog import MAPPING_VERSION, NEG_MAPPING_VERSION
from provider_kdb.core.model import PriceCell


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


def indicator_hash(rel, cells) -> str:
    # the release goes in the hash: two releases can publish identical values
    # (Aurora Spain and Portugal, Italy all zeros) and file_hash is unique among 'ok' loads
    canon = sorted([c.scenario, c.zone_code, c.indicator_code, c.resolution, c.year,
                    c.value, c.flag] for c in cells)
    payload = json.dumps(["indicator", NEG_MAPPING_VERSION,
                          [rel.source_code, rel.region_code, rel.label], canon],
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()
