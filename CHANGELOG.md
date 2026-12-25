---
summary: "Changelog for rocs-cli."
read_when:
  - "Preparing a release or reviewing user-visible changes."
---

# Changelog

## [Unreleased]

### Changed
- AK 11718 raises the Python minimum to 3.14, including the system interpreter for newly generated consumer wrappers. Semantic discovery and routing keep Unicode 15.0 behavior with bundled tables. Existing Python 3.12 receipts remain readable, but new receipts require the updated validators. Source CI now enforces the pinned Python lane and fresh lock; the lock updates Pygments to 2.21.0 (GHSA-5239-wwwm-4pmq).

## [0.4.7] - 2026-10-03

### Breaking artifact simplification before 1.0
The operator accepts breaking defaults before 1.0 when they simplify the product (AK 5903 evidence 12695). The new persisted schemas replace the old defaults directly; no legacy-default or opt-in compatibility branch is added. Existing v2/v1 tracked dist needs one deliberate schema-migration regeneration; subsequent tool-version/path changes do not create stamp-only drift.

### Changed
- AK 5903 makes tracked `resolve.json`, `summary.json` and `id_index.json` independent of tool-version stamps and clone/cache/output locations. Persisted resolve moves to schema 3 (removing runtime `version`, `repo`, `source` and `src_root`); persisted summary moves to schema 2 (removing `version` and `repo`); index schema 1 is unchanged. Build/validate authority receipts retain runtime provenance and add absolute layer `src_root`. Ordinary CLI diagnostics and receipt authority rules are unchanged. Persisted-artifact readers must adopt the new schemas explicitly; these changes are not in the immutable 0.4.6 release.

## [0.4.6] - 2026-10-02

### Fixed
- Strict workspace ref binding no longer claims a tree it did not read (AK 6329, decision 168 review R3). It used the checkout in place whenever `git status` of the ontology path was empty, but `git status` lists nothing for ignored paths or inside a nested repository. For `<repo:holdingco@main>` it bound the `.gitkeep`-only tree `d564d0b` while reading the nested repo's working files, uncommitted edits included. Now the checkout is used in place only when the files read for the layer (its manifest and `src/`) hold no ignored entries and no nested `.git`; otherwise the exact tree is read from a snapshot.
- A ref whose committed tree has no layer `src/` fails closed (`not_found`) in strict mode, naming the missing tree, instead of binding an empty tree. `<repo:holdingco@main>` fails this way until decision 168 folds the ontology into holdingco; loose mode still reads the working tree.
- A submodule at the ontology path is a pin: strict binds to the pinned commit's tree in the nested clone (in place when that clone sits on it and is clean, otherwise from a snapshot) and records `submodule_commit` in the binding. Before, `<repo:softwareco@main>` recorded the gitlink's commit id as its `ontology_tree`.
- Strict mode with no clone at the workspace path now says to check the repo out, instead of reporting a ref mismatch and advising `git fetch` (AK 6324).

### Added
- `rocs lint` carries a warn-only hollow-layer report (ADR-0008 §10, AK 6134) over the repo's own path layers. `HOLLOW001` lists whole-value `<...>` template placeholders, with line numbers, in any YAML under the layer's src root, `system4d.yaml` included (harnessed LLMs read it as context; `PLACE010` still scans only markdown and only under strict). Prose tokens such as `--repo <repo>` and `<repo:...@...>` locators are not flagged. `HOLLOW002` reports YAML that does not parse instead of skipping it silently. `HOLLOW010` flags a layer that adds no concepts, relations or `bridge/mapping.yaml` entries. `HOLLOW020` flags a `system4d.yaml` byte-identical to the project template (one warning instead of its 33 placeholders). The findings are warnings under the default `dev` ruleset and fail only with `--ruleset strict` or `--fail-on-warn`. `validate`, `build` and their authority receipts are unchanged.

### Compatibility and adoption
- Corrected strict binding makes `<repo:holdingco@main>` fail closed until decision 168's ontology fold; this affects holdingco/contrib and holdingco/infra. Loose mode is not an authoritative workaround.
- Exact committed ontology submodule pins remain supported, as confirmed by the operator in AK 6454. Pinned/bundled consumers must adopt 0.4.6 explicitly; this release does not update them automatically.
- No ontology source migration is performed. Re-pinning 0.4.5 restores the previous runtime but also its known strict-binding defects.

## [0.4.5] - 2026-09-27

### Changed
- Strict workspace ref resolution binds a `<repo:...@ref>` layer to the exact ontology tree of `ref` instead of requiring the clone's checkout to sit on `ref`. When the checkout's committed ontology tree equals `ref`'s and has no uncommitted changes, the checkout is used in place (`source: workspace`); otherwise the tree is exported from the clone's object store with `git archive` into an immutable, tree-keyed snapshot under `$ROCS_CACHE_DIR/workspace-ref-snapshots/` (`source: workspace_ref_snapshot`). The clone is never modified. Unrelated commits on a dependency's main (e.g. engineering-core pins past a kernel tag) no longer fail pinned consumers.

### Fixed
- Strict mode no longer accepts uncommitted edits inside a dependency's ontology when its HEAD happens to be the pinned commit; such a layer now resolves from the pinned tree.
- A ref the clone does not have still fails closed with the workspace ref mismatch error.

## [0.4.4] - 2026-09-25

### Fixed
- `rocs cleanup` without `ROCS_OUTPUT_ROOT` no longer `rmtree`s both `ontology/dist` and the repo-root `dist/`. It now cleans only the layout's own output directory (`ontology/dist` for nested consumers, `dist/` for root-layout ontology repos), removes only the managed ROCS artifacts, the authority lock and orphan temporaries, retains and reports any other entry, and removes the directory only when it ends empty. Nested consumers' project build output in root `dist/` is never touched.

### Changed
- `scripts/ci/full.sh` runs the test suite under the exact Node pinned in `scripts/tool_versions.json`, provisioned by the new `scripts/ensure-node.sh` (official nodejs.org tarball, verified against `SHASUMS256.txt`, cached under `~/.cache/rocs/node`). System Node upgrades no longer break the Decision 85 conformance gate.
- The Decision 85 validators and conformance test read the Node pin only from `scripts/tool_versions.json` (it must be one exact `X.Y.Z`), so a deliberate runtime move is a one-line change followed by a gate run.

## [0.4.3] - 2026-09-23

### Added
- `ROCS_RESOLVE_REFS=1` makes `--resolve-refs` the default for ontology lifecycle commands (resolve/summary/validate/diff/lint/check-inverses/graph/build/normalize/pack). Explicit `--only path` still selects path layers only; `discover` and `route` keep their closed argument contracts.
- The generic sealed `scripts/rocs.sh` launcher now defaults `ROCS_WORKSPACE_ROOT` to the nearest ancestor containing every `<repo:...@ref>` layer named by the manifest (falling back to the repo root as before) and sets `ROCS_RESOLVE_REFS=1` unless the caller overrides it, so a plain `./scripts/rocs.sh validate` checks all layers. The fixed `scripts/ci/full.sh` gate and its profiles are unchanged.

### Fixed
- Pin the development interpreter to Python 3.12 via `.python-version` so fresh clones do not resolve a newer Python that semantic discovery rejects as incompatible.

## [0.4.2] - 2026-08-31

### Added
- Bootstrap now generates a distinct owner-bound `scripts/rocs.sh` sealed launcher that forwards arbitrary ROCS arguments, stdin, stdout, stderr, and exit status without weakening the fixed cleanup→validate→build contract of `scripts/ci/full.sh`.

### Fixed
- Marked external-output cleanup now admits only the closed ROCS artifact registry and exact orphan-temporary grammar, retains the stable authority lock, preflights private regular inodes through the pinned directory, and fails closed on unknown, hardlinked, nested, substituted, or concurrently inserted entries.
- External managed writers, readers, and pruners reject unknown or nested filenames instead of falling back to ordinary pathname writes or broad receipt-name deletion.

## [0.4.1] - 2026-08-31

### Fixed
- Generated consumer gates now descriptor-capture the anchored receipt and every listed regular, singly linked bundle file before execution, materialize and rehash a sealed anonymous ZIP runtime (plus sealed native-extension memfds), and fork cleanup/validate/build without exec or filesystem-path reopen. Consumer-tree renames, replacements, hardlinks, symlinks, FIFOs, verify-to-exec swaps, and later same-credential pathname mutation can no longer redirect imports or native/resource loads.
- Vendored bundle verification now opens files without following final symlinks, rejects multiply linked files, and detects mutation during reads.

## [0.4.0] - 2026-08-31

### Added
- Safe parent-owned managed output routing through `ROCS_OUTPUT_ROOT`, covering resolve/build/diff/default graph artifacts, authority receipts and lock files, cleanup, source gates, and generated vendored gates while preserving canonical repository identity.
- Schema-1 `.rocs-output-root.json` ownership markers and fail-closed path/disjointness checks prevent destructive adoption or cleanup of arbitrary, symlinked, source-overlapping, or nonempty unmarked directories.

### Changed
- Generated multi-command gates now retain validate and build receipts under aggregate mode when an external output root is selected; default output paths and bytes remain compatible when the override is unset.

## [0.2.1] - 2026-07-16

### Fixed
- Vendored runtimes exclude machine-local Ruff, Mypy, and Pytest cache directories so complete-file manifests remain reproducible from clean commits.

## [0.2.0] - 2026-07-16

### Removed
- **Breaking (Wave 6):** removed `.gitlab-ci.yml`, the `rocs_cli.gitlab_ci` helper API, and its GitLab include-rewriting tests. Local gates have sole authority; no compatibility shims remain.
- **Breaking (Wave 1):** removed `audit-fleet.py`, `open-remediation-batch.sh`, `run-fleet-audit-nightly.py`, `run-fleet-audit-nightly.sh`, `bootstrap-repo.sh`, `vendor-to.sh`, `bump_version.py`, `bench.py`, and `gen_bench_repo.py`; there are no compatibility shims.
- **Breaking (Wave 1):** removed their script-specific tests. Scheduler assets now invoke `rocs fleet run`.

### Added
- Decision-52 development substrate: immutable two-pass semantic corpus capture, exact `rocs-lexical-v0` discovery, `discover-capabilities`, closed `discover` invocation identity, and snapshot/document-bound exact-ID pack output. Production adoption and defaults remain blocked by decision 53.
- Wave 4 proposal-only constitutional rule foundry with strict digest-bound candidates, a closed deterministic predicate DSL, challenge/differential/mutation evaluation, and a stable multi-objective fleet repair Pareto frontier. It cannot activate rules, certify validity, suppress findings, select/apply bids, execute generated code, or mutate ontology/fleet state.
- Wave 3 deterministic semantic transactions with strict digest-bound prepare/simulate/apply/verify/rollback contracts, separate operator approval, owner/ref boundaries, same-filesystem staging, content-addressed receipts, and byte-exact compensation/rollback. Only `transaction apply` mutates ontology files; no shell/model/network execution is introduced.
- Wave 2 optional intelligence membrane: deterministic content-addressed context capsules, strict proposal validation, externally approved schema-1 ontology-operation plan compilation, and an authority-free adapter protocol. No model/network is required and compilation performs no ontology mutation.
- Closed first-class CLI operations for fleet observe/plan/apply/run, repository bootstrap/converge, vendor, release plan/apply, verify/cleanup/doctor, benchmark, and generator.
- Schema-2 pinned self-contained consumer lock and isolated acceptance fixture.

### Changed
- Wave 8 decomposes CLI handlers, validation support, and the monolithic CLI compatibility tests into focused size-bounded modules while preserving parser, output, exit, filesystem, console, and private-name compatibility.
- **Breaking (Wave 7):** `rocs contracts` schema 3 removes `mutates` without a shim and declares executable, closed filesystem-effect conditions, runtime facts, required authority artifacts, and normalized global error exits for every operation.
- **Breaking (Wave 6):** `ontology_repo` bootstrap now manages root `manifest.yaml` and `src/system4d.yaml`, never a nested `ontology/` tree. Generated gates verify the complete bundled lock before importing code and execute it with `python -S`; `local-dev` is path-only while `main-strict` and `branch-ci` resolve local refs strictly.
- **Breaking (Wave 5):** transaction simulation and apply now reject permission-mode drift as well as byte drift, and receipt roots must be direct siblings of the ontology root so every pending journal can be reconciled under one bounded transaction lock before mutation.
- Wave 5 verifies staged postimages against receipt-bound bytes and modes before generation exchange, verifies successful receipts immediately, restores exact modes during rollback, and recovers pending apply or rollback journals before a distinct transaction proceeds.
- **Breaking:** remediation apply now requires schema-version 2 scorecards with policy/evidence SHA-256 digests and rejects any input that differs from a fresh deterministic fleet audit.
- **Breaking:** fleet policies now reject non-boolean or unknown capabilities, duplicate normalized repository paths, and repository paths outside the workspace.
- **Breaking:** fleet auditing now requires complete, schema-exact SHA-256 vendored manifests and verifies every covered regular file; empty, malformed, incomplete, traversal, symlink, and unexpected package-file cases fail closed.
- Vendoring now builds a complete sibling staging tree under an exclusive lock and atomically publishes it with rollback to the prior tree on publication failure.
- Nightly stale-artifact cleanup now verifies containment beneath the resolved artifact root before deletion.
- **Breaking:** the CI wrapper now rejects non-repository roots, missing manifests, root paths, and cleanup targets that are symlinks or resolve outside `ROCS_REPO`.
- Bootstrap now builds and verifies a complete sibling stage, publishes it with a same-filesystem atomic rename, and restores the prior tree on every injected late failure.
- Added an importable versioned closed capability registry used by bootstrap, fleet audit validation, and remediation policy logic; unknown classes and capabilities fail closed.
- Hardened ROCS manifest layer parsing so each layer must declare exactly one of `path` or `ref`.

### Fixed
- Foreign-repository Git checks now discard inherited repository-local hook variables before using `git -C`, preventing strict workspace refs from resolving against the caller repository.
- Repository and generated FCOS gate commands use frozen dependency resolution, so deterministic validation no longer normalizes the intentional `uv.lock` snapshot as a side effect.
- `rocs vendor` rejects targets that overlap the source package tree, preventing recursive self-copy behavior.
- Authority receipt lock handling no longer triggers a `return`-in-`finally` warning during compilation.
