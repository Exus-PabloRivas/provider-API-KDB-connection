# How we work on this repo

The development rules for this repo. They take the parts of the Exus standard
(`exus-standards` plugin: skills `testing`, `code-style`, `planning`) that apply to a data
pipeline, and leave out the app-specific parts (FastAPI, frontend, OBO, modules, e2e).
CLAUDE.md has the short version; this file has the detail.

## 1. Tests are the specification

Nobody reviews the code by hand. What proves that a change works is what runs.

- **Every change that adds or changes behaviour comes with tests.** A feature without
  behaviour tests is not done.
- Exceptions: changes that do not touch behaviour (docs, comments, CI wiring, `chore`
  PRs), or when the person explicitly says a change ships without tests. Say so in the PR.
- Test names describe the behaviour, in English:
  `test_check_lists_release_missing_from_etl_load`.

## 2. Test first: red, then green

For a new feature:

1. Write the tests that describe the behaviour (they come straight from the approved plan).
2. Run them and check that they **fail for the right reason** (an assertion or a missing
   name, not a typo or an import error in the test itself).
3. Implement until they pass.
4. Never adjust a test until it passes what was written. If a test turns out to be wrong,
   fix it on purpose and say so in the PR.

For a bug: first a test that reproduces it (red), then the fix (green). The test stays as a
regression test.

The PR description shows both runs: the red one (which tests, why they failed) and the green
one.

### Commits

When it helps, commit the red tests on their own (`test: ...`), then the implementation
(`feat: ...`). That leaves the red step visible in the history. CI fails on a red-only
commit, which is fine inside a branch; the PR must be green at the end.

## 3. Specs: the plan is the spec, the tests make it executable

No separate spec framework. For each milestone or non-trivial feature:

- Write a short plan in `docs/plans/YYYY-MM-DD-<topic>.md`: what it does, what is out of
  scope, the **acceptance criteria**, and the list of tests that will be written first.
  Each acceptance criterion maps to at least one test.
- The person approves the plan before any code is written.
- When a plan is finished or dropped, move it to `docs/history/` with a one-line header
  saying so, in the same change. A plan that describes a superseded state misleads the next
  reader.

Small changes (a bounded bug fix, one more test, a text change) need no plan file.

## 4. What the tests look like here

| Kind | Where | Needs | Notes |
|---|---|---|---|
| Unit | `tests/unit/` | nothing | Runs in CI. Most tests go here |
| Golden values | `tests/unit/` | small synthetic fixtures or hashes/counts in `tests/golden/` | Every new provider mapping (metric, technology, scenario code) is checked against a known published number |
| Tracker equivalence | `tests/unit/test_tracker_equivalence.py` | `TRACKER_XLSX` | Guards parsing, mapping, hashing and the writer |
| Integration | `tests/integration/` | PG* pointing at a `sandbox_*` database | Dry runs only, unless the test's docstring says otherwise |

- **HTTP clients** (Aurora, later Baringa) are mocked at the boundary (the HTTP call), never
  from inside. No test calls a real provider API.
- **No provider data in tests.** Use small synthetic fixtures (a few rows of a gzip CSV with
  the real header layout, including the units row and the third header row), or hashes and
  counts.
- A `skip` is fine only when the **environment** is missing (no sandbox, no
  `TRACKER_XLSX`, no token). When **data** is missing, the test creates it.
- Forbidden: `sleep` as synchronisation, tests that depend on order, weakening or skipping a
  test to get green. An `xfail`/`skipif` carries its reason in the marker.

## 5. Branches, commits and PRs

- One logical change = one branch = one PR against `main`. Short-lived branches:
  `feat/...`, `fix/...`, `test/...`, `chore/...`, `docs/...`.
- Claude may create branches and commit. **Claude never pushes.** The person pushes and opens
  the PR.
- Commit messages in English, conventional style (`feat:`, `fix:`, `test:`, `chore:`,
  `docs:`). A deliberate snapshot update (`scripts/make_tracker_snapshot.py`) is explained in
  the commit message.
- Every time a PR is ready, Claude gives the PR description in the chat as a Markdown block,
  ready to paste into GitHub (template below).
- Surgical edits: no refactors of neighbouring code inside a task.

### PR description template

```markdown
## Qué
<1-3 frases: qué cambia y por qué>

## Cambios
- <fichero o área>: <qué>

## Tests
- Rojo: <tests escritos primero y por qué fallaban> (o "no aplica: chore")
- Verde: `pytest -q` → <resultado>; `ruff check ...` → <resultado>
- Integración / equivalencia: <ejecutado contra sandbox_... | no ejecutado, por qué>

## Datos y KDB
<sin impacto | dry run contra sandbox_...: resumen | requiere migración en knowledge-db>

## Decisiones tomadas en solitario
- <o "ninguna">

## Pendiente / fuera de alcance
- <...>
```

## 6. Definition of done

A change is done when:

1. Lint and unit tests are green (see the Commands section of CLAUDE.md).
2. If it touches parsing, mapping, hashing or the writer: the tracker equivalence test is
   green with `TRACKER_XLSX`, or the snapshot update is deliberate and explained.
3. If it touches data: a dry run against the sandbox, with the summary in the PR. Without a
   sandbox it is "done except the sandbox check", and the PR says so.
4. If it removed or replaced something: `grep` the name across the repo (code, `.md`,
   comments). No orphan references.
5. Nothing in the diff is a secret, a token or provider data.

## 7. Code standards taken from Exus

- **Simple and robust** over clever. No abstractions "just in case". A new dependency needs
  a reason in the plan.
- **Robustness means real errors**: network failures, timeouts, empty or malformed provider
  files. A client that fails returns an error, never an empty result.
- **What is dropped is deleted whole**: code, tests, fixtures, docs and references, in the
  same change.
- **Commands handed to a person are complete**: no placeholders that can be resolved from
  the repo; secrets are requested explicitly and checked for emptiness before use.
- **Secrets** live only in `.env` locally (and in the CI secret store in phase 2). A secret
  found in code or history is reported at once: it must be rotated, not just deleted.

## 8. Quality gate: what exists and what is planned

| Check | Exus template | This repo today | Plan |
|---|---|---|---|
| ruff lint | `E, F, I, UP, B` | `F` only | Widen in a dedicated PR |
| ruff format | yes | no | Same PR; `legacy/` excluded |
| mypy | yes | no | Start on new code (`sources/aurora`), then widen |
| pytest | yes | yes | — |
| pre-commit with gitleaks | yes | no | Add (this repo handles a provider token) |
| one local gate script mirrored by CI | `checks.sh` | CI only | Add `checks.sh` with the same steps as `tests.yml` |

Widening the gate touches code moved from `legacy/market_loader.py`. Per CLAUDE.md, that
restyling goes in its own PR, with no behaviour change, and keeps the tracker equivalence
test green.

## 9. Divergences from the Exus standard

- **Language.** The standard writes comments, docstrings and docs in Spanish. This repo keeps
  code, comments, docstrings and docs in **English** (decided at creation). PR descriptions are
  in **Spanish**.
- **No app parts.** No FastAPI, frontend, OBO, `MODULE.md` or e2e battery: this is a data
  pipeline, not an Exus app.
