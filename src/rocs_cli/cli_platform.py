from __future__ import annotations

import argparse
import json
from pathlib import Path

from rocs_cli import __version__
from rocs_cli.cli_support import get_console
from rocs_cli.constitution import (
    ConstitutionError,
    challenge_candidate,
    differential,
    generate_mutants,
    pareto_frontier,
    strict_json_load,
    validate_candidate,
)
from rocs_cli.contracts import command_contract
from rocs_cli.intelligence import (
    compile_plan,
    create_capsule,
    validate_capsule,
    validate_proposal,
    write_compiled_plan,
)
from rocs_cli.intelligence import (
    load_json as load_membrane_json,
)
from rocs_cli.layers import repo_root as _repo_root
from rocs_cli.transactions import (
    apply_transaction,
    prepare_transaction,
    rollback_transaction,
    simulate_transaction,
    verify_receipt,
)


def register_platform_commands[P: argparse.ArgumentParser](
    sub: argparse._SubParsersAction[P],
) -> None:
    """Register platform actions in their established help and dispatch order."""
    p = sub.add_parser(
        "constitution", help="validate and challenge proposal-only constitutional rules"
    )
    constitution_sub = p.add_subparsers(dest="constitution_cmd", required=True)
    for name in ("validate", "challenge"):
        p2 = constitution_sub.add_parser(name)
        p2.add_argument("--candidate", action="append", required=True)
        p2.set_defaults(fn=cmd_constitution, machine_json=True)
    p2 = constitution_sub.add_parser("differential")
    p2.add_argument("--candidate-a", action="append", required=True)
    p2.add_argument("--candidate-b", action="append", required=True)
    p2.add_argument("--subjects", action="append", required=True)
    p2.set_defaults(fn=cmd_constitution, machine_json=True)
    p2 = constitution_sub.add_parser("mutate")
    p2.add_argument("--contract", action="append", required=True)
    p2.add_argument("--acceptance", action="append", required=True)
    p2.add_argument("--corpus", action="append", required=True)
    p2.set_defaults(fn=cmd_constitution, machine_json=True)

    p = sub.add_parser("repair-market", help="compute a proposal-only stable Pareto frontier")
    p.add_argument("--market", action="append", required=True)
    p.set_defaults(fn=cmd_repair_market, machine_json=True)

    p = sub.add_parser("context", help="create a deterministic content-addressed context capsule")
    context_sub = p.add_subparsers(dest="context_cmd", required=True)
    p2 = context_sub.add_parser("create")
    p2.add_argument("--root", required=True)
    p2.add_argument("--input", action="append", required=True, metavar="LAYER:PATH")
    p2.add_argument(
        "--artifact-root", required=True, help="existing disjoint root bounding capsule artifacts"
    )
    p2.add_argument("--out", required=True, help="artifact-root-relative output path")
    p2.set_defaults(fn=cmd_context)

    p = sub.add_parser(
        "proposal", help="validate or compile an untrusted proposal without mutation"
    )
    proposal_sub = p.add_subparsers(dest="proposal_cmd", required=True)
    p2 = proposal_sub.add_parser("validate")
    p2.add_argument("--capsule", required=True)
    p2.add_argument("--proposal", required=True)
    p2.set_defaults(fn=cmd_proposal)
    p2 = proposal_sub.add_parser("compile")
    p2.add_argument("--capsule", required=True)
    p2.add_argument("--proposal", required=True)
    p2.add_argument("--approval", required=True)
    p2.add_argument(
        "--ontology-root", required=True, help="source/input root forbidden to compiled artifacts"
    )
    p2.add_argument(
        "--artifact-root", required=True, help="existing disjoint root bounding compiled artifacts"
    )
    p2.add_argument("--out", required=True, help="artifact-root-relative output path")
    p2.set_defaults(fn=cmd_proposal)

    p = sub.add_parser(
        "transaction", help="prepare, simulate, apply, verify, or rollback a semantic transaction"
    )
    transaction_sub = p.add_subparsers(dest="transaction_cmd", required=True)
    p2 = transaction_sub.add_parser("prepare")
    p2.add_argument("--plan", required=True)
    p2.add_argument("--capsule", required=True)
    p2.add_argument("--effects", required=True)
    p2.add_argument("--owner", required=True)
    p2.add_argument("--authority-artifact", required=True)
    p2.add_argument("--ontology-root", required=True)
    p2.add_argument("--artifact-root", required=True)
    p2.add_argument("--out", required=True)
    p2.set_defaults(fn=cmd_transaction)
    p2 = transaction_sub.add_parser("simulate")
    p2.add_argument("--transaction", required=True)
    p2.add_argument("--plan", required=True)
    p2.add_argument("--capsule", required=True)
    p2.add_argument("--authority-artifact", required=True)
    p2.add_argument("--ontology-root", required=True)
    p2.set_defaults(fn=cmd_transaction)
    p2 = transaction_sub.add_parser("apply")
    p2.add_argument("--transaction", required=True)
    p2.add_argument("--plan", required=True)
    p2.add_argument("--capsule", required=True)
    p2.add_argument("--approval", required=True)
    p2.add_argument("--authority-artifact", required=True)
    p2.add_argument("--ontology-root", required=True)
    p2.add_argument("--receipt-root", required=True)
    p2.add_argument("--inject-failure", help=argparse.SUPPRESS)
    p2.set_defaults(fn=cmd_transaction)
    for name in ("verify", "rollback"):
        p2 = transaction_sub.add_parser(name)
        p2.add_argument("--receipt", required=True)
        p2.add_argument("--transaction", required=True)
        p2.add_argument("--ontology-root", required=True)
        p2.set_defaults(fn=cmd_transaction)

    p = sub.add_parser("fleet", help="fleet observation and convergence")
    fleet_sub = p.add_subparsers(dest="fleet_cmd", required=True)
    p2 = fleet_sub.add_parser("observe", help="audit fleet capabilities deterministically")
    p2.add_argument("--workspace-root", required=True)
    p2.add_argument("--policy", required=True)
    p2.add_argument("--json", nargs="?", const="-", default=None, metavar="PATH")
    p2.add_argument("--markdown", nargs="?", const="-", default=None, metavar="PATH")
    p2.add_argument("--report-only", action="store_true")
    p2.set_defaults(fn=cmd_fleet)
    for name in ("plan", "apply", "run"):
        p2 = fleet_sub.add_parser(name, help=f"{name} deterministic fleet convergence")
        p2.add_argument("--workspace-root", required=True)
        p2.add_argument("--policy", required=True)
        p2.add_argument("--json", nargs="?", const="-", default=None)
        if name == "apply":
            p2.add_argument("--dry-run", action="store_true")
        if name == "run":
            p2.add_argument("--mode", choices=["audit-only", "patch", "apply"], default="apply")
        p2.set_defaults(fn=cmd_fleet)

    for name in ("bootstrap", "converge"):
        p = sub.add_parser(name, help=f"repository {name}")
        p.add_argument("target")
        p.add_argument(
            "--class",
            dest="repo_class",
            required=True,
            choices=["required", "optional", "ontology_repo"],
        )
        p.add_argument("--dry-run", action="store_true")
        p.set_defaults(fn=cmd_wave1, operation=name)
    p = sub.add_parser("vendor", help="publish a pinned self-contained consumer artifact")
    p.add_argument("target")
    p.add_argument("--release-version")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_wave1, operation="vendor")
    p = sub.add_parser("release", help="plan or apply an explicit release")
    release_sub = p.add_subparsers(dest="release_cmd", required=True)
    for name in ("plan", "apply"):
        p2 = release_sub.add_parser(name)
        p2.add_argument("--version", dest="release_version", required=True)
        p2.set_defaults(fn=cmd_wave1, operation=f"release-{name}")
    p = sub.add_parser("verify", help="verify pinned consumer identity and hashes")
    p.add_argument("path")
    p.set_defaults(fn=cmd_wave1, operation="verify")
    p = sub.add_parser("cleanup", help="safely remove managed build outputs")
    p.add_argument("--repo", default=".")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_wave1, operation="cleanup")
    p = sub.add_parser("doctor", help="check standalone consumer and tool identity")
    p.add_argument("--repo", default=".")
    p.set_defaults(fn=cmd_wave1, operation="doctor")
    p = sub.add_parser("generate", help="generate a deterministic benchmark repository")
    p.add_argument("--out", required=True)
    p.add_argument("--count", type=int, default=200)
    p.set_defaults(fn=cmd_wave1, operation="generate")
    p = sub.add_parser("benchmark", help="benchmark an importable ROCS capability")
    p.add_argument("--command", choices=["build", "validate", "lint"], default="build")
    p.add_argument("--count", type=int, default=500)
    p.add_argument("--runs", type=int, default=7)
    p.set_defaults(fn=cmd_wave1, operation="benchmark")


def cmd_version(_args: argparse.Namespace) -> int:
    get_console().print(f"rocs-cli {__version__}")
    return 0


def cmd_contracts(_args: argparse.Namespace) -> int:
    payload = {**command_contract(), "tool": {"name": "rocs-cli", "version": __version__}}
    get_console().print_json(json.dumps(payload, sort_keys=True))
    return 0


def cmd_constitution(args: argparse.Namespace) -> int:
    def load(name: str):
        values = getattr(args, name)
        if type(values) is not list or len(values) != 1:
            raise ConstitutionError(f"--{name.replace('_', '-')} must be supplied exactly once")
        with Path(values[0]).open("r", encoding="utf-8") as handle:
            return strict_json_load(handle)

    if args.constitution_cmd == "validate":
        payload = validate_candidate(load("candidate"))
    elif args.constitution_cmd == "challenge":
        payload = challenge_candidate(load("candidate"))
    elif args.constitution_cmd == "differential":
        payload = differential(load("candidate_a"), load("candidate_b"), load("subjects"))
    else:
        payload = generate_mutants(load("contract"), load("acceptance"), load("corpus"))
    get_console().print_json(json.dumps(payload, sort_keys=True))
    return 0 if payload.get("fixtures_consistent", True) else 1


def cmd_repair_market(args: argparse.Namespace) -> int:
    if type(args.market) is not list or len(args.market) != 1:
        raise ConstitutionError("--market must be supplied exactly once")
    with Path(args.market[0]).open("r", encoding="utf-8") as handle:
        payload = pareto_frontier(strict_json_load(handle))
    get_console().print_json(json.dumps(payload, sort_keys=True))
    return 0


def cmd_wave1(args: argparse.Namespace) -> int:
    from rocs_cli import wave1

    op = args.operation
    if op in {"bootstrap", "converge"}:
        payload = wave1.bootstrap(
            Path(args.target), args.repo_class, dry_run=args.dry_run, converge=op == "converge"
        )
        get_console().print_json(json.dumps(payload))
        return 0
    if op == "vendor":
        payload = wave1.vendor(
            _repo_root("."), Path(args.target), version=args.release_version, dry_run=args.dry_run
        )
        get_console().print_json(json.dumps(payload))
        return 0
    if op in {"release-plan", "release-apply"}:
        function = wave1.release_plan if op == "release-plan" else wave1.release_apply
        get_console().print_json(
            json.dumps(function(args.release_version, project=_repo_root(".")))
        )
        return 0
    if op == "verify":
        payload, code = wave1.verify(Path(args.path))
    elif op == "cleanup":
        payload, code = wave1.cleanup(Path(args.repo), dry_run=args.dry_run), 0
    elif op == "doctor":
        payload, code = wave1.doctor(Path(args.repo))
    elif op == "generate":
        payload, code = wave1.generate(Path(args.out), args.count), 0
    elif op == "benchmark":
        payload, code = wave1.benchmark(args.command, args.count, args.runs), 0
    else:
        raise ValueError(f"unknown operation: {op}")
    get_console().print_json(json.dumps(payload))
    return code


def cmd_fleet(args: argparse.Namespace) -> int:
    from rocs_cli import fleet

    root, policy = Path(args.workspace_root), Path(args.policy)
    if args.fleet_cmd == "observe":
        payload, code = fleet.observe(root, policy, report_only=args.report_only)
    elif args.fleet_cmd == "plan":
        payload, code = fleet.plan(root, policy)
    elif args.fleet_cmd == "apply":
        payload, code = fleet.apply(root, policy, dry_run=args.dry_run)
    elif args.fleet_cmd == "run":
        payload, code = fleet.run(root, policy, mode=args.mode)
    else:
        raise ValueError(f"unknown fleet operation: {args.fleet_cmd}")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    destination = args.json
    if destination and destination != "-":
        out = Path(destination).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, "utf-8")
    else:
        print(text, end="")
    if getattr(args, "markdown", None):
        if args.fleet_cmd != "observe":
            raise ValueError("--markdown is supported only by fleet observe")
        md = fleet._render_markdown(payload)
        if args.markdown == "-":
            print(md, end="")
        else:
            Path(args.markdown).expanduser().resolve().write_text(md, "utf-8")
    return code


def cmd_context(args: argparse.Namespace) -> int:
    root = Path(args.root)
    inputs = []
    for spec in args.input:
        if ":" not in spec:
            raise SystemExit("--input must be LAYER:PATH where LAYER is path or ref")
        layer, path = spec.split(":", 1)
        inputs.append((path, layer))
    capsule = create_capsule(root, inputs)
    write_compiled_plan(
        Path(args.artifact_root),
        args.out,
        capsule,
        ontology_root=root,
        capsule=capsule,
        input_files=[root / path for path, _layer in inputs],
    )
    return 0


def cmd_proposal(args: argparse.Namespace) -> int:
    capsule = validate_capsule(load_membrane_json(Path(args.capsule)))
    proposal, digest = validate_proposal(load_membrane_json(Path(args.proposal)), capsule)
    if args.proposal_cmd == "validate":
        get_console().print_json(
            json.dumps({"ok": True, "proposal_digest": digest}, sort_keys=True)
        )
        return 0
    plan = compile_plan(proposal, digest, capsule, load_membrane_json(Path(args.approval)))
    write_compiled_plan(
        Path(args.artifact_root),
        args.out,
        plan,
        ontology_root=Path(args.ontology_root),
        capsule=capsule,
        input_files=[Path(args.capsule), Path(args.proposal), Path(args.approval)],
    )
    return 0


def cmd_transaction(args: argparse.Namespace) -> int:
    def load(name: str):
        return load_membrane_json(Path(getattr(args, name)))

    root = Path(args.ontology_root)
    if args.transaction_cmd == "prepare":
        value = prepare_transaction(
            load("plan"),
            load("capsule"),
            root,
            load("effects"),
            args.owner,
            load("authority_artifact"),
        )
        write_compiled_plan(
            Path(args.artifact_root),
            args.out,
            value,
            ontology_root=root,
            capsule=validate_capsule(load("capsule")),
            input_files=[Path(args.plan), Path(args.capsule), Path(args.effects)],
        )
        return 0
    if args.transaction_cmd == "simulate":
        value = simulate_transaction(
            load("transaction"), load("plan"), load("capsule"), root, load("authority_artifact")
        )
    elif args.transaction_cmd == "apply":
        value = apply_transaction(
            load("transaction"),
            load("plan"),
            load("capsule"),
            load("approval"),
            root,
            Path(args.receipt_root),
            load("authority_artifact"),
            inject_failure=args.inject_failure,
        )
    elif args.transaction_cmd == "verify":
        value = verify_receipt(load("receipt"), load("transaction"), root)
    else:
        value = rollback_transaction(load("receipt"), load("transaction"), root)
    get_console().print_json(json.dumps(value, sort_keys=True))
    return 0
