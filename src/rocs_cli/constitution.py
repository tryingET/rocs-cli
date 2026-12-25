"""Bounded, deterministic, proposal-only constitutional analysis."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from rocs_cli.constitution_data import (
    DIGEST_PREFIX as DIGEST_PREFIX,
)
from rocs_cli.constitution_data import (
    INTEGRITY_NOTICE as INTEGRITY_NOTICE,
)
from rocs_cli.constitution_data import (
    MAX_BYTES as MAX_BYTES,
)
from rocs_cli.constitution_data import (
    MAX_COLLECTION as MAX_COLLECTION,
)
from rocs_cli.constitution_data import (
    MAX_DEPTH as MAX_DEPTH,
)
from rocs_cli.constitution_data import (
    MAX_EVALUATION_STEPS as MAX_EVALUATION_STEPS,
)
from rocs_cli.constitution_data import (
    MAX_NODES as MAX_NODES,
)
from rocs_cli.constitution_data import (
    MAX_STRING as MAX_STRING,
)
from rocs_cli.constitution_data import (
    METRICS as METRICS,
)
from rocs_cli.constitution_data import (
    OPS as OPS,
)
from rocs_cli.constitution_data import (
    SCHEMA_VERSION as SCHEMA_VERSION,
)
from rocs_cli.constitution_data import (
    ConstitutionError as ConstitutionError,
)
from rocs_cli.constitution_data import (
    _evidence_manifest,
    _exact,
    _identity,
    _sorted_strings,
)
from rocs_cli.constitution_data import (
    canonical_json as canonical_json,
)
from rocs_cli.constitution_data import (
    digest as digest,
)
from rocs_cli.constitution_data import (
    evaluate as evaluate,
)
from rocs_cli.constitution_data import (
    strict_json_load as strict_json_load,
)


def _fixture(raw: Any, group: str, i: int) -> tuple[str, Any, bool]:
    schemas = {
        "positive_fixtures": ({"fixture_id", "subject", "must_match"}, "must_match", True),
        "negative_fixtures": ({"fixture_id", "subject", "must_not_match"}, "must_not_match", True),
        "adversarial_counterexamples": (
            {"fixture_id", "subject", "counterexample_must_not_match"},
            "counterexample_must_not_match",
            True,
        ),
        "false_positive_challenges": (
            {"fixture_id", "subject", "acceptable_must_not_match"},
            "acceptable_must_not_match",
            True,
        ),
    }
    keys, flag, exact = schemas[group]
    f = _exact(raw, keys, f"{group}[{i}]")
    if type(f[flag]) is not bool or f[flag] is not exact:
        raise ConstitutionError(f"{group}[{i}].{flag} must be true")
    return _identity(f["fixture_id"], "fixture_id"), f["subject"], group == "positive_fixtures"


def validate_candidate(packet: Any) -> dict[str, Any]:
    keys = {
        "schema_version",
        "candidate_id",
        "owner",
        "adoption_scope",
        "rationale",
        "predicate",
        "positive_fixtures",
        "negative_fixtures",
        "adversarial_counterexamples",
        "severity",
        "suppression_policy",
        "false_positive_challenges",
        "evidence_digests",
        "evidence_manifest",
        "candidate_digest",
    }
    p = _exact(packet, keys, "candidate")
    if type(p["schema_version"]) is not int or p["schema_version"] != 1:
        raise ConstitutionError("unsupported candidate schema")
    for name in ("candidate_id", "owner", "rationale"):
        _identity(p[name], name)
    _sorted_strings(p["adoption_scope"], "adoption_scope")
    if p["severity"] not in {"info", "warning", "error"}:
        raise ConstitutionError("invalid severity")
    if p["suppression_policy"] not in {"none", "owner-explicit"}:
        raise ConstitutionError("invalid suppression policy")
    evidence = _evidence_manifest(p["evidence_manifest"], "evidence_manifest")
    if set(_sorted_strings(p["evidence_digests"], "evidence_digests")) != evidence:
        raise ConstitutionError("evidence manifest mismatch")
    failures, fixture_ids = [], set()
    for group in (
        "positive_fixtures",
        "negative_fixtures",
        "adversarial_counterexamples",
        "false_positive_challenges",
    ):
        if type(p[group]) is not list or not p[group]:
            raise ConstitutionError(f"{group} must be non-empty")
        group_ids = [
            _identity(raw.get("fixture_id") if type(raw) is dict else None, "fixture_id")
            for raw in p[group]
        ]
        if group_ids != sorted(group_ids) or len(group_ids) != len(set(group_ids)):
            raise ConstitutionError(f"{group} must be canonically fixture-id sorted")
        for i, raw in enumerate(p[group]):
            fid, subject, expected = _fixture(raw, group, i)
            if fid in fixture_ids:
                raise ConstitutionError("duplicate global fixture identity")
            fixture_ids.add(fid)
            result = evaluate(p["predicate"], subject)
            if type(result) is not bool or result is not expected:
                failures.append(f"{group}:{fid}")
    expected = digest(p, "candidate_digest")
    if p["candidate_digest"] != expected:
        raise ConstitutionError("candidate digest mismatch")
    return {
        "schema_version": 1,
        "schema_conformant": True,
        "fixtures_consistent": not failures,
        "candidate_digest": expected,
        "failures": sorted(failures),
        "certifies_validity": False,
        "authority": "proposal-only",
        "integrity_notice": INTEGRITY_NOTICE,
    }


def challenge_candidate(packet: Any) -> dict[str, Any]:
    out = validate_candidate(packet)
    out["challenge_digest"] = digest(
        {"candidate_digest": out["candidate_digest"], "failures": out["failures"]}
    )
    return out


def differential(candidate_a: Any, candidate_b: Any, subjects_packet: Any) -> dict[str, Any]:
    va, vb = validate_candidate(candidate_a), validate_candidate(candidate_b)
    if not va["fixtures_consistent"] or not vb["fixtures_consistent"]:
        raise ConstitutionError("differential rejects fixture-inconsistent candidates")
    sp = _exact(subjects_packet, {"schema_version", "subjects", "subjects_digest"}, "subjects")
    if (
        type(sp["schema_version"]) is not int
        or sp["schema_version"] != 1
        or sp["subjects_digest"] != digest(sp, "subjects_digest")
    ):
        raise ConstitutionError("invalid subjects packet")
    if type(sp["subjects"]) is not list:
        raise ConstitutionError("subjects must be a list")
    ordered = sorted(sp["subjects"], key=canonical_json)
    encoded_subjects = [canonical_json(subject) for subject in ordered]
    if sp["subjects"] != ordered or len(encoded_subjects) != len(set(encoded_subjects)):
        raise ConstitutionError("subjects must be canonically sorted and unique")
    differences = []
    for s in ordered:
        a, b = evaluate(candidate_a["predicate"], s), evaluate(candidate_b["predicate"], s)
        if type(a) is not bool or type(b) is not bool:
            raise ConstitutionError("candidate predicate must return boolean")
        if a != b:
            differences.append({"subject_digest": digest(s), "a": a, "b": b})
    out = {
        "schema_version": 1,
        "candidate_a_digest": candidate_a["candidate_digest"],
        "candidate_b_digest": candidate_b["candidate_digest"],
        "subjects_digest": sp["subjects_digest"],
        "differences": differences,
        "certifies_validity": False,
        "authority": "proposal-only",
        "integrity_notice": INTEGRITY_NOTICE,
    }
    out["result_digest"] = digest(out)
    return out


def generate_mutants(contract: Any, acceptance: Any, corpus: Any) -> dict[str, Any]:
    c = _exact(
        contract,
        {"schema_version", "contract_id", "capabilities", "operations", "contract_digest"},
        "contract",
    )
    if type(c["schema_version"]) is not int or c["schema_version"] != 1:
        raise ConstitutionError("invalid contract schema")
    _identity(c["contract_id"], "contract_id")
    _sorted_strings(c["capabilities"], "capabilities", nonempty=False)
    _sorted_strings(c["operations"], "operations", nonempty=False)
    if c["contract_digest"] != digest(c, "contract_digest"):
        raise ConstitutionError("contract digest mismatch")
    a = _exact(
        acceptance,
        {
            "schema_version",
            "acceptance_id",
            "generation_id",
            "nonce",
            "actor_type",
            "actor_id",
            "assertion",
            "contract_digest",
            "acceptance_digest",
        },
        "acceptance",
    )
    if (
        type(a["schema_version"]) is not int
        or a["schema_version"] != 1
        or a["actor_type"] != "operator"
        or a["assertion"] != "accepted-for-mutation-testing"
    ):
        raise ConstitutionError("exact operator acceptance required")
    _identity(a["acceptance_id"], "acceptance_id")
    _identity(a["generation_id"], "generation_id")
    _identity(a["nonce"], "nonce")
    actor_id = _identity(a["actor_id"], "actor_id")
    if (
        not actor_id.startswith("operator:")
        or actor_id == "operator:"
        or a["acceptance_id"] in {c["contract_id"], actor_id}
        or a["contract_digest"] != c["contract_digest"]
        or a["acceptance_digest"] != digest(a, "acceptance_digest")
    ):
        raise ConstitutionError("stale, self, reused, non-operator, or mismatched acceptance")
    cp = _exact(
        corpus,
        {
            "schema_version",
            "generation_id",
            "acceptance_nonce",
            "consumed_acceptance_digests",
            "tests",
            "corpus_digest",
        },
        "corpus",
    )
    if (
        type(cp["schema_version"]) is not int
        or cp["schema_version"] != 1
        or cp["corpus_digest"] != digest(cp, "corpus_digest")
    ):
        raise ConstitutionError("invalid closed corpus")
    _identity(cp["generation_id"], "generation_id")
    _identity(cp["acceptance_nonce"], "acceptance_nonce")
    consumed = _sorted_strings(
        cp["consumed_acceptance_digests"], "consumed_acceptance_digests", nonempty=False
    )
    if (
        a["generation_id"] != cp["generation_id"]
        or a["nonce"] != cp["acceptance_nonce"]
        or a["acceptance_digest"] in consumed
    ):
        raise ConstitutionError("stale or reused acceptance")
    if type(cp["tests"]) is not list or not cp["tests"]:
        raise ConstitutionError("closed corpus must be non-empty")
    ordered_test_ids = [
        _identity(test.get("test_id") if type(test) is dict else None, "test_id")
        for test in cp["tests"]
    ]
    if ordered_test_ids != sorted(ordered_test_ids) or len(ordered_test_ids) != len(
        set(ordered_test_ids)
    ):
        raise ConstitutionError("closed corpus tests must be canonically test-id sorted")
    test_ids = set()
    for i, t in enumerate(cp["tests"]):
        t = _exact(
            t,
            {
                "test_id",
                "required_capabilities",
                "required_operations",
                "ambiguous_capabilities",
                "ambiguous_operations",
            },
            f"tests[{i}]",
        )
        tid = _identity(t["test_id"], "test_id")
        if tid in test_ids:
            raise ConstitutionError("duplicate test identity")
        test_ids.add(tid)
        required_capabilities = _sorted_strings(
            t["required_capabilities"], "required_capabilities", nonempty=False
        )
        required_operations = _sorted_strings(
            t["required_operations"], "required_operations", nonempty=False
        )
        ambiguous_capabilities = _sorted_strings(
            t["ambiguous_capabilities"], "ambiguous_capabilities", nonempty=False
        )
        ambiguous_operations = _sorted_strings(
            t["ambiguous_operations"], "ambiguous_operations", nonempty=False
        )
        if (
            not set(required_capabilities).issubset(c["capabilities"])
            or not set(required_operations).issubset(c["operations"])
            or not set(ambiguous_capabilities).issubset(c["capabilities"])
            or not set(ambiguous_operations).issubset(c["operations"])
        ):
            raise ConstitutionError(
                "closed corpus must pass against and be bounded by the baseline contract"
            )
    mutants = []
    for kind, collection in (("capability", "capabilities"), ("operation", "operations")):
        for value in c[collection]:
            packet = deepcopy(c)
            packet[collection] = [x for x in packet[collection] if x != value]
            packet["contract_digest"] = digest(packet, "contract_digest")
            outcomes = []
            for t in cp["tests"]:
                missing = (set(t["required_capabilities"]) - set(packet["capabilities"])) | (
                    set(t["required_operations"]) - set(packet["operations"])
                )
                outcomes.append({"test_id": t["test_id"], "outcome": "fail" if missing else "pass"})
            if any(x["outcome"] == "fail" for x in outcomes):
                classification = "killed"
            elif any(value in t[f"ambiguous_{collection}"] for t in cp["tests"]):
                classification = "spec-ambiguous"
            else:
                classification = "survived"
            m = {
                "mutation": f"remove-{kind}",
                "value": value,
                "mutated_contract": packet,
                "mutated_contract_digest": packet["contract_digest"],
                "test_outcomes": outcomes,
                "classification": classification,
            }
            m["mutant_digest"] = digest(m)
            mutants.append(m)
    out = {
        "schema_version": 1,
        "contract_digest": c["contract_digest"],
        "acceptance_digest": a["acceptance_digest"],
        "corpus_digest": cp["corpus_digest"],
        "mutants": mutants,
        "installed": False,
        "certifies_validity": False,
        "authority": "test-generation-only",
        "integrity_notice": INTEGRITY_NOTICE,
    }
    out["result_digest"] = digest(out)
    return out


def pareto_frontier(market: Any) -> dict[str, Any]:
    m = _exact(
        market,
        {
            "schema_version",
            "market_id",
            "metric_definition",
            "evidence_manifest",
            "bids",
            "market_digest",
        },
        "market",
    )
    if type(m["schema_version"]) is not int or m["schema_version"] != 1:
        raise ConstitutionError("invalid market")
    _identity(m["market_id"], "market_id")
    md = _exact(m["metric_definition"], {"name", "version", "metrics"}, "metric_definition")
    _identity(md["name"], "metric name")
    _identity(md["version"], "metric version")
    if md["metrics"] != list(METRICS):
        raise ConstitutionError("unsupported metric definition")
    evidence = _evidence_manifest(m["evidence_manifest"], "evidence_manifest")
    if type(m["bids"]) is not list or not m["bids"]:
        raise ConstitutionError("bids must be non-empty")
    bids = []
    ids = set()
    digests = set()
    plan_keys = {
        "summary",
        "steps",
        "affected_repositories",
        "verification_commands",
        "rollback_steps",
    }
    for raw in m["bids"]:
        b = _exact(
            raw,
            {
                "schema_version",
                "bid_id",
                "proposer",
                "plan",
                *METRICS,
                "convergence_evidence_digests",
                "bid_digest",
            },
            "bid",
        )
        if (
            type(b["schema_version"]) is not int
            or b["schema_version"] != 1
            or b["bid_digest"] != digest(b, "bid_digest")
        ):
            raise ConstitutionError("invalid bid identity")
        bid_id = _identity(b["bid_id"], "bid_id")
        _identity(b["proposer"], "proposer")
        _exact(b["plan"], plan_keys, "plan")
        _identity(b["plan"]["summary"], "plan.summary")
        for k in ("steps", "affected_repositories", "verification_commands", "rollback_steps"):
            _sorted_strings(b["plan"][k], f"plan.{k}")
        if bid_id in ids or b["bid_digest"] in digests:
            raise ConstitutionError("duplicate global bid identity")
        ids.add(bid_id)
        digests.add(b["bid_digest"])
        if any(type(b[x]) is not int or b[x] < 0 for x in METRICS):
            raise ConstitutionError("bid metrics must be exact non-negative integers")
        if not set(
            _sorted_strings(
                b["convergence_evidence_digests"], "convergence_evidence_digests", nonempty=False
            )
        ).issubset(evidence):
            raise ConstitutionError("unbound evidence claim")
        bids.append(b)
    bids.sort(key=lambda x: x["bid_digest"])
    if m["bids"] != bids:
        raise ConstitutionError("bids must be digest-sorted")
    if m["market_digest"] != digest(m, "market_digest"):
        raise ConstitutionError("market digest mismatch")

    def dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
        av = tuple(a[x] for x in METRICS)
        bv = tuple(b[x] for x in METRICS)
        return all(x <= y for x, y in zip(av, bv, strict=True)) and any(
            x < y for x, y in zip(av, bv, strict=True)
        )

    frontier = [
        b["bid_digest"] for b in bids if not any(dominates(o, b) for o in bids if o is not b)
    ]
    out = {
        "schema_version": 1,
        "market_id": m["market_id"],
        "market_digest": m["market_digest"],
        "bid_digests": [b["bid_digest"] for b in bids],
        "evidence_manifest_digest": digest(m["evidence_manifest"]),
        "metric_definition": md,
        "pareto_frontier": frontier,
        "evidence_annotations": {b["bid_digest"]: b["convergence_evidence_digests"] for b in bids},
        "winner": None,
        "applied": False,
        "certifies_validity": False,
        "authority": "owner-decision-required",
        "integrity_notice": INTEGRITY_NOTICE,
    }
    out["result_digest"] = digest(out)
    return out
