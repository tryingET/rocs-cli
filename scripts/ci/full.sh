#!/usr/bin/env bash
set -euo pipefail

# ROCS CI profile wrapper
# Profiles:
#   - local-dev   : offline-first by default (path layers only; workspace refs optional)
#   - branch-ci   : strict refs required (workspace matching defaults strict)
#   - main-strict : strict refs required (authoritative gate; workspace matching defaults strict)

ROCS_CI_PROFILE="${ROCS_CI_PROFILE:-local-dev}"
ROCS_REPO="${ROCS_REPO:-.}"
ROCS_PROFILE="${ROCS_PROFILE:-}"
ROCS_CMD="${ROCS_CMD:-uv run --frozen python -m rocs_cli}"
workspace_root="${ROCS_WORKSPACE_ROOT:-$HOME/ai-society}"
workspace_ref_mode="${ROCS_WORKSPACE_REF_MODE:-}"

# Read pins without a project sync or download, even before the first uv run.
python_bin="$(uv python find --offline --system --no-project 3.14 2>/dev/null || command -v python3)"

if [[ -f "$ROCS_REPO/pyproject.toml" ]] && grep -q '^name = "rocs-cli"$' "$ROCS_REPO/pyproject.toml"; then
  cd -- "$ROCS_REPO"
  uv_pin="$("$python_bin" -I -S -B -c 'import json; print(json.load(open("scripts/tool_versions.json"))["uv"])')"
  [[ "$uv_pin" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "invalid uv pin: $uv_pin" >&2; exit 2; }
  uv --version | grep -Ex "uv ${uv_pin//./[.]}( [(][^)]*[)])?" || {
    echo "source CI requires uv $uv_pin" >&2; exit 1;
  }
  # uv may warn and ignore the entire [tool.uv] table, including the quarantine.
  out="$(uv lock --check 2>&1)" || { printf '%s\n' "$out" >&2; exit 1; }
  printf '%s\n' "$out"
  if grep -q '^warning:' <<<"$out"; then exit 1; fi
  uv run --locked python --version | grep -Ex 'Python 3[.]14[.][0-9]+' || {
    echo 'source CI requires Python 3.14.x' >&2; exit 1;
  }
  uv run --locked ruff check .
  uv run --locked ruff format --check .
  uv run --locked ty check
  node_root="$(./scripts/ensure-node.sh)"
  # Local selection flags must not turn a partial run into acceptance.
  unset PYTEST_ADDOPTS
  PATH="$node_root/bin:$PATH" uv run --locked python -m pytest
  exit 0
fi

profile_default_workspace_ref_mode() {
  case "$ROCS_CI_PROFILE" in
    local-dev)
      if [[ "${ROCS_LOCAL_RESOLVE_REFS:-0}" == "1" ]]; then
        echo "strict"
      else
        echo "loose"
      fi
      ;;
    branch-ci|main-strict)
      echo "strict"
      ;;
    *)
      echo "loose"
      ;;
  esac
}

if [[ -z "$workspace_ref_mode" ]]; then
  workspace_ref_mode="$(profile_default_workspace_ref_mode)"
fi

export ROCS_AUTHORITY_AGGREGATE=1
export ROCS_WORKSPACE_ROOT="$workspace_root"
export ROCS_WORKSPACE_REF_MODE="$workspace_ref_mode"

common_args=(--repo "$ROCS_REPO")
if [[ -n "$ROCS_PROFILE" ]]; then
  common_args+=(--profile "$ROCS_PROFILE")
fi

run_rocs() {
  # shellcheck disable=SC2086
  ROCS_WORKSPACE_ROOT="$workspace_root" ROCS_WORKSPACE_REF_MODE="$workspace_ref_mode" $ROCS_CMD "$@"
}

clean_dist() {
  if [[ -n "${ROCS_OUTPUT_ROOT:-}" ]]; then
    run_rocs cleanup --repo "$ROCS_REPO" >/dev/null
    return
  fi
  "$python_bin" -I -S -B - "$ROCS_REPO" <<'PY'
import os
import shutil
import stat
import sys
from pathlib import Path

raw = Path(sys.argv[1]).expanduser()
try:
    root = raw.resolve(strict=True)
except OSError as exc:
    raise SystemExit(f"refusing cleanup: ROCS_REPO is not a real directory: {raw} ({exc})")
if root == Path(root.anchor) or not root.is_dir():
    raise SystemExit(f"refusing cleanup: invalid ROCS_REPO root: {root}")
manifests = (root / "ontology/manifest.yaml", root / "ontology/manifest.yml", root / "manifest.yaml", root / "manifest.yml")
has_manifest = any(p.exists() and not p.is_symlink() and stat.S_ISREG(p.stat().st_mode) for p in manifests)
pyproject = root / "pyproject.toml"
is_rocs_source = pyproject.is_file() and not pyproject.is_symlink() and 'name = "rocs-cli"' in pyproject.read_text("utf-8")
if not has_manifest and not is_rocs_source:
    raise SystemExit(f"refusing cleanup: ROCS_REPO is neither an ontology repo nor the rocs-cli source repo: {root}")
targets = []
for lexical in (root / "ontology/dist", root / "dist"):
    resolved = lexical.resolve(strict=False)
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        raise SystemExit(f"refusing cleanup: target escapes ROCS_REPO: {lexical} -> {resolved}")
    if not rel.parts:
        raise SystemExit(f"refusing cleanup: target is not strictly beneath ROCS_REPO: {resolved}")
    if lexical.is_symlink():
        raise SystemExit(f"refusing cleanup: cleanup target is a symlink: {lexical}")
    targets.append(lexical)
for lexical in targets:
    if lexical.is_dir():
        shutil.rmtree(lexical)
    elif lexical.exists():
        lexical.unlink()
PY
}

strict_gate() {
  clean_dist
  run_rocs validate "${common_args[@]}" --resolve-refs
  run_rocs build "${common_args[@]}" --resolve-refs
}

case "$ROCS_CI_PROFILE" in
  local-dev)
    # Keep local loops fast/offline unless explicitly requested.
    # Default local-dev runs path layers only so repos with ref layers still validate/build offline.
    # When ROCS_LOCAL_RESOLVE_REFS=1, the default workspace ref mode flips to strict.
    clean_dist
    if [[ "${ROCS_LOCAL_RESOLVE_REFS:-0}" == "1" ]]; then
      run_rocs validate "${common_args[@]}" --resolve-refs
      run_rocs build "${common_args[@]}" --resolve-refs
    else
      run_rocs validate "${common_args[@]}" --only path
      run_rocs build "${common_args[@]}" --only path
    fi
    ;;

  branch-ci)
    strict_gate
    ;;

  main-strict)
    strict_gate
    ;;

  *)
    echo "unknown ROCS_CI_PROFILE: $ROCS_CI_PROFILE (expected: local-dev|branch-ci|main-strict)" >&2
    exit 1
    ;;
esac
