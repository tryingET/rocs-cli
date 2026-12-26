---
summary: "Repository-local engineering-core v0.14.0 adoption posture and authority boundary."
read_when:
  - "Before planning, advising, or validating engineering work in this repository."
type: "reference"
---

# Local engineering guidance

## Upstream

- Source: `core/engineering-core`
- Release pin: `v0.14.0` (`4462b5799a33f2f8f808b41dca9246e468b99a7e`)
- Policy: `policy/engineering-lane.json`

## Selected guidance

- Lane: `py`
- Disciplines: `validation`, `testing`, `security-privacy`, `documentation`, `dependency-governance`

## Declared capabilities

- `planning`, `advisor`
- `closed_loop` is not declared. Static advice does not run CI or grant release authority.

## Verification

Run `./scripts/ci/full.sh` in the source checkout. Put uv 0.12.17 on `PATH`;
`.python-version` selects Python 3.14 and `requires-python` sets the same floor.
`scripts/tool_versions.json` records the tool pins. The script rejects a uv version
mismatch, any warning from `uv lock --check`, a stale lock or a Python minor mismatch.
It runs `uv run --locked` for Ruff lint, Ruff format verification, ty (every rule an
error, warnings fatal) and strict pytest with the pinned Node runtime. No diagnostics
allowance or Python exception applies. Refresh both copies of the manifest and lock
together, retaining the seven-day package quarantine. After an authorized
`release apply`, refresh the root lock with the pinned `uv lock`, then copy
`pyproject.toml` and `uv.lock` to `src/rocs_cli/_bootstrap_assets/` before running
CI. The release command itself still edits only the package and project versions.

## Local choices relative to the py lane

- Use the existing shell entry point instead of a Justfile. It also dispatches the
  separate consumer workflow, which must stay offline and not require uv. Source
  scripts use offline `uv python find` to read pins before project sync, falling
  back to `python3` when no 3.14 installation is visible.
- Keep setuptools instead of switching to `uv_build`: its package-data declaration
  includes the manifest, README and lock needed for installed-wheel bootstrap. This
  CLI has no web service, database, deployment or OpenAPI surface.
- pytest collects the existing `unittest` cases, including subtests. Keep golden
  vectors and deterministic conformance checks rather than adding optional BDD or
  property-test frameworks for this migration.
- Check active source, scripts and tests. Exclude historical material under `docs/`,
  the two byte-locked Decision 98 scripts and the standalone 3.12-era router
  compatibility verifier from automatic cleanup and current-runtime type checks.
  They describe old executions, not a second supported interpreter. Ruff also skips
  generated embedded schema literals (tested against their archived originals),
  build metadata, build output and artifacts. Do not regenerate historical evidence.

## Consumer interpreter

Provision once with `uv python install 3.14` in the account's default Linux GNU
store. Neither generated script invokes uv. Both resolve the stable 3.14 alias
under the effective account's passwd home (`.local/share/uv/python`) and accept
only the account-owned executable in a matching versioned install directory.
The store and the fixed OS tools are trusted. Caller `HOME`, uv overrides, PATH
and virtual environments do not select the interpreter. If the managed install
is unavailable, `python3.14`, then `python3` on the fixed path can supply Python
3.14 or newer. No compatible interpreter means a diagnostic, not a download.

Run `./scripts/rocs.sh contracts` directly after bootstrap or convergence. A
shared-checkout wrapper instead uses the source project's uv environment; an
independently vendored version continues to use its own recorded runtime.
`tests/test_launcher_selection.py` exercises both generated scripts without an
OS Python. The consumer adoption tests also exercise actual Linux seal readback
and native imports; some managed builds omit the symbolic fcntl constants.

## Semantic runtime identity

The archived v0 schemas retain their original Python 3.12 constraint. The live
validators extend only `toolIdentity.python_version` on a fresh schema copy; they
also accept Python 3.14 and later 3.x releases. Live producers check the actual
interpreter identity. Old validators cannot accept new receipts. Identity-bound
hashes change, so generate fresh evidence rather than editing archived receipts.

`unicode_data` identifies the algorithm's data, not the host interpreter. The
Unicode 15.0 assigned ranges, case folds and Letter/Number ranges match the
independent Node verifier. Normalize assigned runs only (UAX #15 stability);
unassigned scalars remain distinct boundaries. `tests/test_unicode15.py` checks
parity, newly assigned characters, normalization boundaries and receipt versions.
