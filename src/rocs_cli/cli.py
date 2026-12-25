from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys

from rich.console import Console

from rocs_cli import __version__
from rocs_cli.cli_ontology_lifecycle import cmd_build, cmd_resolve, cmd_summary, cmd_validate
from rocs_cli.cli_ontology_utility import (
    cmd_cache,
    cmd_check_inverses,
    cmd_diff,
    cmd_explain,
    cmd_graph,
    cmd_lint,
    cmd_normalize,
    cmd_rules,
    cmd_vendored_check,
)
from rocs_cli.cli_platform import (
    cmd_constitution as cmd_constitution,
)
from rocs_cli.cli_platform import (
    cmd_context as cmd_context,
)
from rocs_cli.cli_platform import (
    cmd_contracts,
    cmd_version,
    register_platform_commands,
)
from rocs_cli.cli_platform import (
    cmd_fleet as cmd_fleet,
)
from rocs_cli.cli_platform import (
    cmd_proposal as cmd_proposal,
)
from rocs_cli.cli_platform import (
    cmd_repair_market as cmd_repair_market,
)
from rocs_cli.cli_platform import (
    cmd_transaction as cmd_transaction,
)
from rocs_cli.cli_platform import (
    cmd_wave1 as cmd_wave1,
)
from rocs_cli.cli_semantic_commands import register_semantic_commands
from rocs_cli.cli_semantic_router import _stdin_request, parse_route_args
from rocs_cli.cli_support import (
    _DEFAULT_ENV_REL as _DEFAULT_ENV_REL,
)
from rocs_cli.cli_support import (
    _clear_build_artifacts as _clear_build_artifacts,
)
from rocs_cli.cli_support import (
    _diff_sets as _diff_sets,
)
from rocs_cli.cli_support import (
    _discover_default_env_file as _discover_default_env_file,
)
from rocs_cli.cli_support import (
    _ensure_dist_dir as _ensure_dist_dir,
)
from rocs_cli.cli_support import (
    _finding_summary as _finding_summary,
)
from rocs_cli.cli_support import (
    _findings_to_json as _findings_to_json,
)
from rocs_cli.cli_support import (
    _load_view as _load_view,
)
from rocs_cli.cli_support import (
    _maybe_load_env_file as _maybe_load_env_file,
)
from rocs_cli.cli_support import (
    _print_findings as _print_findings,
)
from rocs_cli.cli_support import (
    _write_authority_receipt_if_possible as _write_authority_receipt_if_possible,
)
from rocs_cli.cli_support import (
    _write_resolve_artifact as _write_resolve_artifact,
)
from rocs_cli.errors import RocsCliError
from rocs_cli.validation_service import _schema_validation_result as _schema_validation_result
from rocs_cli.workspace import resolve_refs_default_from_env

console = Console()


class _StrictArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        kwargs.setdefault("color", False)
        super().__init__(*args, **kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = _StrictArgumentParser(prog="rocs")
    parser.add_argument("--version", action="version", version=f"rocs-cli {__version__}")
    parser.add_argument("--debug", action="store_true", help="show full tracebacks on error")
    parser.add_argument(
        "--no-index-cache",
        action="store_true",
        help="disable incremental doc/index cache (debugging)",
    )
    parser.add_argument(
        "--index-cache-debug", action="store_true", help="emit index-cache hit/miss stats to stderr"
    )

    p_resolve_common = _StrictArgumentParser(add_help=False)
    p_resolve_common.add_argument(
        "--workspace-root",
        help="workspace root used to satisfy <repo:...@ref> refs locally (or ROCS_WORKSPACE_ROOT)",
    )
    p_resolve_common.add_argument(
        "--workspace-ref-mode",
        choices=["strict", "loose"],
        help=(
            "workspace ref mode for local clones: strict requires HEAD "
            "matches requested ref (or ROCS_WORKSPACE_REF_MODE)"
        ),
    )
    p_resolve_common.add_argument(
        "--show-resolve-sources",
        action="store_true",
        help="show path/workspace source per layer in text output",
    )
    p_resolve_common.add_argument(
        "--show-resolve-details",
        action="store_true",
        help="show workspace skip reasons (and include per-layer details in JSON output)",
    )

    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("version")
    p.set_defaults(fn=cmd_version)

    p = sub.add_parser("contracts", help="emit the closed machine-readable command contract")
    p.set_defaults(fn=cmd_contracts)

    register_semantic_commands(sub, p_resolve_common)

    register_platform_commands(sub)

    p = sub.add_parser("rules")
    p.add_argument("--json", action="store_true", help="emit JSON output")
    p.set_defaults(fn=cmd_rules)

    p = sub.add_parser("explain")
    p.add_argument("rule_id")
    p.add_argument("--json", action="store_true", help="emit JSON output")
    p.set_defaults(fn=cmd_explain)

    p = sub.add_parser("resolve", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument("--json", action="store_true", help="emit JSON output")
    p.add_argument(
        "--write-dist", action="store_true", help="write managed dist/resolve.json artifact"
    )
    p.set_defaults(fn=cmd_resolve)

    p = sub.add_parser("summary", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument("--json", action="store_true", help="emit JSON output")
    p.set_defaults(fn=cmd_summary)

    p = sub.add_parser("validate", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument(
        "--strict-placeholders", action="store_true", help="fail if any <...> placeholders exist"
    )
    p.add_argument(
        "--ruleset",
        choices=["dev", "strict"],
        help="ruleset defaults (or rocs.profiles.<name>.ruleset)",
    )
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument(
        "--validate-deps",
        action="store_true",
        help=(
            "also enforce strict schema rules on dependency layers (ref layers); "
            "default: validate path layers only"
        ),
    )
    p.add_argument("--json", action="store_true", help="emit JSON result")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("diff", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--baseline", required=True, help="baseline <repo:...@ref> to diff against")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument("--json", action="store_true", help="emit JSON diff")
    p.set_defaults(fn=cmd_diff)

    p = sub.add_parser("lint", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument(
        "--strict-placeholders",
        action="store_true",
        help="treat placeholders in bodies as lint warnings",
    )
    p.add_argument("--rules", default="all", help="comma-separated rule ids (or 'all')")
    p.add_argument("--json", action="store_true", help="emit JSON result")
    p.add_argument("--fail-on-warn", action="store_true", help="exit non-zero if warnings exist")
    p.add_argument(
        "--ruleset",
        choices=["dev", "strict"],
        help="ruleset defaults (or rocs.profiles.<name>.ruleset)",
    )
    p.set_defaults(fn=cmd_lint)

    p = sub.add_parser("check-inverses", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument(
        "--fix", action="store_true", help="apply safe fixes to local/path layer relation docs"
    )
    p.add_argument("--json", action="store_true", help="emit JSON result")
    p.set_defaults(fn=cmd_check_inverses)

    p = sub.add_parser("graph", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument("--scope", choices=["all", "taxonomy"], default="all")
    p.add_argument("--relation", help="only include this relation label (e.g. is_a)")
    p.add_argument(
        "--collapse-prefix", help="comma-separated prefixes to collapse (e.g. co.software)"
    )
    p.add_argument("--layout", choices=["grid", "dag"], default="grid")
    p.add_argument(
        "--format", choices=["excalidraw", "excalidraw-cli-json", "dot"], default="excalidraw"
    )
    p.add_argument(
        "--json", action="store_true", help="emit JSON output (writes graph.json by default)"
    )
    p.add_argument("--out", help="output path (default: managed dist/graph.<fmt>.*)")
    p.set_defaults(fn=cmd_graph)

    p = sub.add_parser("build", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--only", help="filter layers: path|ref")
    p.add_argument("--layer", help="filter a specific layer name")
    p.add_argument(
        "--clean", action="store_true", help="remove the managed dist directory before building"
    )
    p.add_argument("--json", action="store_true", help="emit JSON output")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("vendored-check")
    p.add_argument(
        "--vendored-dir",
        required=True,
        help="path to vendored rocs-cli dir (contains VENDORED_HASHES.json)",
    )
    p.set_defaults(fn=cmd_vendored_check)

    p = sub.add_parser("cache")
    sub2 = p.add_subparsers(dest="subcmd", required=True)
    p2 = sub2.add_parser("dir")
    p2.set_defaults(fn=cmd_cache)
    p2 = sub2.add_parser("ls")
    p2.set_defaults(fn=cmd_cache)
    p2 = sub2.add_parser("clear")
    p2.set_defaults(fn=cmd_cache)
    p2 = sub2.add_parser("prune")
    p2.add_argument("--max-age-days", default="30")
    p2.set_defaults(fn=cmd_cache)

    p = sub.add_parser("normalize", parents=[p_resolve_common])
    p.add_argument("--repo", default=".", help="repo root path")
    p.add_argument("--profile", help="manifest profile name (defaults to rocs.profiles.default)")
    p.add_argument(
        "--resolve-refs",
        action="store_true",
        help="resolve <repo:...@...> refs from the local workspace",
    )
    p.add_argument("--env-file", help="dotenv file to load into environment (for local config)")
    p.add_argument("--layer", help="only normalize a specific layer name (path layers only)")
    p.add_argument("--apply", action="store_true", help="apply changes (default: check only)")
    p.set_defaults(fn=cmd_normalize)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    command = next((token for token in effective_argv if not token.startswith("-")), None)
    if command == "discover":
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                args, unknown = parser.parse_known_args(effective_argv)
        except SystemExit as error:
            if error.code == 0:
                raise
            from rocs_cli.discovery import DiscoveryError, error_envelope
            from rocs_cli.semantic_protocol import caller_request_identity

            raw = _stdin_request(effective_argv, limit=262_144)
            digest = (
                caller_request_identity(raw)[1] if raw is not None and len(raw) <= 262_144 else None
            )
            print(
                json.dumps(
                    error_envelope(DiscoveryError("invalid_request", caller_request_digest=digest)),
                    separators=(",", ":"),
                )
            )
            raise SystemExit(1) from None
        args.parser_unknown = unknown
    elif command == "route":
        args = parse_route_args(parser, effective_argv)
    else:
        args = parser.parse_args(effective_argv)
        if (
            getattr(args, "resolve_refs", None) is False
            and getattr(args, "only", None) != "path"
            and resolve_refs_default_from_env()
        ):
            args.resolve_refs = True
    debug = bool(getattr(args, "debug", False))
    if bool(getattr(args, "no_index_cache", False)):
        os.environ["ROCS_INDEX_CACHE"] = "0"
    if bool(getattr(args, "index_cache_debug", False)):
        os.environ["ROCS_INDEX_CACHE_DEBUG"] = "1"

    def _wants_json() -> bool:
        return bool(getattr(args, "json", False) or getattr(args, "machine_json", False))

    def _emit_error(kind: str, message: str, *, details: dict[str, object] | None = None) -> None:
        if _wants_json():
            error: dict[str, object] = {"kind": kind, "message": message}
            if details:
                error["details"] = details
            console.print_json(json.dumps({"ok": False, "error": error}))
        else:
            console.print(f"[red]error[/red]: {message}")

    try:
        code = int(args.fn(args))
    except RocsCliError as e:
        if debug:
            raise
        _emit_error(e.kind, e.message, details=e.details)
        raise SystemExit(int(e.exit_code)) from None
    except SystemExit as e:
        if debug:
            raise
        # Normalize our "raise SystemExit('message')" cases into clean CLI output.
        if isinstance(e.code, str) and e.code.strip():
            _emit_error("error", e.code)
            raise SystemExit(1) from None
        raise
    except Exception as e:
        if debug:
            raise
        _emit_error("internal", str(e))
        raise SystemExit(1) from None
    raise SystemExit(code)
