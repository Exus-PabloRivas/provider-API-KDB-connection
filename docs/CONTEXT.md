# Project context

Decisions and findings from the design sessions (last updated 2026-12-18). This is the
"why" behind the repo. The "how to run it" is in the [README](../README.md); the rules for
working on it are in [CLAUDE.md](../CLAUDE.md) and [DEVELOPMENT.md](DEVELOPMENT.md).

Update this file in the same change that makes a statement here false.

## Goal

Load Aurora Scenario Explorer releases (and later Baringa) into the `market` schema of the
Exus KDB, with an intermediate verification step before anything is written.

Today the data is loaded by hand from `Tracker_precios.xlsx`. This repo replaces that path
**without changing what gets written**: same grain, keys and hashes.

## Status

| Item | State |
|---|---|
| Milestone 0 (skeleton, CI, connection guard) | Done |
| Milestone 1 (`market_loader.py` split into `core` + `sources/tracker`) | Done. Identical behaviour proven by `tests/unit/test_tracker_equivalence.py` |
| `tests/integration` against a sandbox | **Not run yet.** Sandbox slot still to be chosen (see below) |
| Milestone 2 (Aurora client + `check` command) | Next. `check` lists published scenarios that are not in `market.etl_load` |

The full roadmap is in the [README](../README.md#roadmap).

### Sandbox slots

- `sandbox_prm_s2` has the tracker loaded.
- `sandbox_prm_s3` belongs to the dashboard's fixture world.
- **Do not seed either of them.** The slot for this repo's integration tests is still to be
  decided.

## Phases of operation

- **Phase 1.** The repo owner runs the loads with their own user, after reading the dry-run
  report.
- **Phase 2.** The same commands run in GitHub Actions with `sp_automation`. Precedent: the
  AXPO Helio API load (by `juanfernandezEXUS`), approved by the KDB master admin (Antonio
  Girela). **Open question:** how the credential reaches the workflow.

## Deployment order

1. Connect the Aurora API to the price tables that already exist.
2. Then, for each new domain: Flyway migrations in `knowledge-db`, a backfill with the data
   we already have, and only then the API.

This repo never creates tables (see CLAUDE.md, "No DDL").

## Verified against the Aurora API (release 2026-Oct)

### Golden values

The 23 golden values of the dashboard (ESP, PRT, IRX, DEU, GBR) match the API exactly.

### Metric mapping

| Aurora name | KDB metric |
|---|---|
| "Uncurtailed capture price" | `capture_price_uncurtailed_neg_incl` |
| "Capture price curtailed - fleet wide" | `curtailed_neg_incl` |
| "Capture price curtailed below zero" | `curtailed_below_zero_neg_excl` |

- Published **Solar PV** = the "Solar" group of the technology-aggregated file.
- **Baseload** = "Baseload price" of the `system-1y` file.

### What does not come from the API

Inflation and FX are not in the API. They keep coming from the `Assumptions` sheet of the
tracker.

### Negative prices

| Country | Definition | Notes |
|---|---|---|
| ESP | % of hours with price strictly `< 0`, from the hourly `system-1h` series, rounded half-up | Stored in the KDB as `share_hours_le_0`, which is probably mislabelled |
| DEU | Column "Negative price periods - 15 minute rule" | |
| GBR | Unknown | Does not match any definition available in the API. Source still unknown |

### API format

- Path: `pmf/{hash}/{region}/{sensitivity}/{currency}-{type}-{resolution}.csv`, files are
  gzip.
- Row 2 holds the units. The technology-aggregated files have a **third header row**.
- Identify releases by `releaseDate` + `sensitivity`, **not by name** (names are
  inconsistent).
- Publications are staggered: e.g. DEU High came out in November.

### Reusable client

`markets_mpy/packages/aurora_forecasts/.../retrieval_helper/client.py` (`AuroraHttpClient`)
is a starting point, but it must be rewritten:

- it fails silently by returning an empty DataFrame;
- it has no timeout and no retries;
- it does not read the third header row.

## Release cycle (agreed design)

```
detect      API minus etl_load, per region x sensitivity
download    to staging/ (gitignored)
transform   to the cell model
verify      blocking checks, warnings, deltas vs the previous release
approve     a person reads the report
load        dry run, then --confirm
```

- The same hash means "already loaded".
- If Aurora corrects a scenario, the hash changes, the diff is shown and a new approval is
  needed.
- **Acceptance test:** reloading 2026-Oct from the API gives the same rows as the tracker.
- **Watch out:** `etl_load.source_ref` must match for `rolled_back` to work.

## Security notice

In `markets_mpy`, `config/aurora/api_params.yaml` has the Aurora token committed to git.
It must be **rotated**. In this repo the token lives only in `.env` (`AURORA_TOKEN`), never
in a tracked file.
