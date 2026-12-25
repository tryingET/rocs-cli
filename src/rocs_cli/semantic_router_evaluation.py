"""Policy shape, provenance and pure clause evaluation for semantic-router-v0."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from rocs_cli.semantic_router_protocol import alternative_tokens, match_clause, route_tokens

_KIND_ORDER = {"token": 0, "phrase": 1}
_SCOPE_ORDER = {"domain": 0, "concept": 1, "joint_route": 2}
_POLARITY_ORDER = {"support": 0, "exclusion": 1}


@dataclass(frozen=True)
class PolicyEvaluation:
    admission: dict[str, Any]
    routing: dict[str, Any]
    evidence: list[dict[str, Any]]
    query_tokens: list[str]
    matching_work: int


def _bytes(value: str) -> bytes:
    return value.encode("utf-8")


def _ordered_unique(values: Iterable[Any], key: Any) -> bool:
    items = list(values)
    keys = [key(item) for item in items]
    return keys == sorted(keys) and len(keys) == len(set(keys))


def _clauses(
    policy: Mapping[str, Any],
) -> Iterable[tuple[str, str | None, str | None, str, dict[str, Any]]]:
    for polarity, key in (("support", "admit_any"), ("exclusion", "exclude_any")):
        for clause in policy["domain"][key]:
            yield "domain", None, None, polarity, clause
    for concept in policy["concepts"]:
        for polarity, key in (("support", "support_any"), ("exclusion", "exclude_any")):
            for clause in concept[key]:
                yield "concept", concept["ont_id"], None, polarity, clause
    for route in policy["joint_routes"]:
        for polarity, key in (("support", "support_any"), ("exclusion", "exclude_any")):
            for clause in route[key]:
                yield "joint_route", None, route["joint_route_id"], polarity, clause


def _canonical_path(value: str) -> bool:
    parts = value.split("/")
    allowed = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-/")
    return (
        bool(value)
        and all(character in allowed for character in value)
        and not value.startswith("/")
        and not value.endswith("/")
        and all(part not in ("", ".", "..") for part in parts)
    )


def _policy_shape_failures(
    policy: dict[str, Any], limits: Mapping[str, int] | None = None
) -> list[str]:
    failures: list[str] = []
    concepts = policy["concepts"]
    routes = policy["joint_routes"]
    owners = [(policy["domain"], "admit_any")] + [
        (item, "support_any") for item in concepts + routes
    ]
    for owner, positive_key in owners:
        for key in (positive_key, "exclude_any"):
            if not _ordered_unique(owner[key], lambda item: _bytes(item["clause_id"])):
                failures.append("clause order or identity uniqueness")
    if not _ordered_unique(concepts, lambda item: _bytes(item["ont_id"])):
        failures.append("concept order or uniqueness")
    if not _ordered_unique(routes, lambda item: _bytes(item["joint_route_id"])):
        failures.append("joint route order or identity uniqueness")
    joint_sets: list[tuple[str, ...]] = []
    clause_ids: list[str] = []
    group_ids: list[str] = []
    total_alternatives = normalized_bytes = alternative_tokens_total = 0
    clause_count = 0
    for route in routes:
        ids = route["ont_ids"]
        if not _ordered_unique(ids, _bytes):
            failures.append("joint route ontology order or uniqueness")
        joint_sets.append(tuple(ids))
    if len(joint_sets) != len(set(joint_sets)):
        failures.append("joint route ontology set uniqueness")
    for _scope, _ont_id, _route_id, _polarity, clause in _clauses(policy):
        clause_count += 1
        clause_ids.append(clause["clause_id"])
        if not _ordered_unique(clause["all_of"], lambda item: _bytes(item["group_id"])):
            failures.append("group order or identity uniqueness")
        if limits and len(clause["all_of"]) > limits["groups_per_clause"]:
            failures.append("groups_per_clause limit")
        for group in clause["all_of"]:
            group_ids.append(group["group_id"])
            sequences: list[tuple[str, ...]] = []
            keys: list[tuple[int, bytes]] = []
            if limits and len(group["any_of"]) > limits["alternatives_per_group"]:
                failures.append("alternatives_per_group limit")
            for alternative in group["any_of"]:
                try:
                    tokens = alternative_tokens(alternative)
                except ValueError:
                    failures.append("canonical alternative")
                    continue
                sequences.append(tuple(tokens))
                keys.append((_KIND_ORDER[alternative["kind"]], _bytes(alternative["value"])))
                total_alternatives += 1
                normalized_bytes += len(alternative["value"].encode())
                alternative_tokens_total += len(tokens)
            if keys != sorted(keys):
                failures.append("alternative order")
            if len(sequences) != len(set(sequences)):
                failures.append("duplicate canonical alternative sequence")
    if len(clause_ids) != len(set(clause_ids)):
        failures.append("global clause id uniqueness")
    if len(group_ids) != len(set(group_ids)):
        failures.append("global group id uniqueness")
    if not _canonical_path(policy["authority"]["path"]):
        failures.append("canonical policy authority path")
    if limits:
        checks = {
            "concepts limit": len(concepts) <= limits["concepts"],
            "clauses limit": clause_count <= limits["clauses"],
            "total_alternatives limit": total_alternatives <= limits["total_alternatives"],
            "normalized_alternative_bytes limit": normalized_bytes
            <= limits["normalized_alternative_bytes"],
            "joint_routes limit": len(routes) <= limits["joint_routes"],
        }
        failures.extend(name for name, ok in checks.items() if not ok)
    policy["_s0_alternative_token_count"] = alternative_tokens_total
    return failures


def _evidence(
    scope: str,
    ont_id: str | None,
    route_id: str | None,
    polarity: str,
    clause: dict[str, Any],
    query: list[str],
) -> dict[str, Any] | None:
    witnesses = match_clause(query, clause)
    if witnesses is None:
        return None
    return {
        "scope": scope,
        "ont_id": ont_id,
        "joint_route_id": route_id,
        "polarity": polarity,
        "clause_id": clause["clause_id"],
        "witnesses": witnesses,
    }


def _evaluate_collection(
    scope: str, ont_id: str | None, route_id: str | None, owner: dict[str, Any], query: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    positive_key = "admit_any" if scope == "domain" else "support_any"
    positive = [
        item
        for clause in owner[positive_key]
        if (item := _evidence(scope, ont_id, route_id, "support", clause, query))
    ]
    negative = [
        item
        for clause in owner["exclude_any"]
        if (item := _evidence(scope, ont_id, route_id, "exclusion", clause, query))
    ]
    return positive, negative


def _evidence_key(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        _SCOPE_ORDER[item["scope"]],
        _bytes(item["ont_id"] or ""),
        _bytes(item["joint_route_id"] or ""),
        _POLARITY_ORDER[item["polarity"]],
        _bytes(item["clause_id"]),
    )


def evaluate_policy(
    policy: dict[str, Any], query: str, route_limits: Mapping[str, int]
) -> PolicyEvaluation:
    """Evaluate the exact admission, routing, and evidence schedule."""
    query_sequence = route_tokens(query)
    scratch = deepcopy(policy)
    failures = _policy_shape_failures(scratch, route_limits)
    matching_work = len(query_sequence) * scratch.pop("_s0_alternative_token_count", 0)
    if failures or matching_work > route_limits["matching_work"]:
        raise ValueError("invalid policy shape or exhausted matching work")
    evidence: list[dict[str, Any]] = []
    domain_positive, domain_negative = _evaluate_collection(
        "domain", None, None, policy["domain"], query_sequence
    )
    evidence.extend(domain_positive + domain_negative)
    d_plus = sorted((item["clause_id"] for item in domain_positive), key=_bytes)
    d_minus = sorted((item["clause_id"] for item in domain_negative), key=_bytes)
    if not d_plus and not d_minus:
        admission = ("abstained", "no_policy_domain_support")
    elif not d_plus:
        admission = ("abstained", "explicit_domain_exclusion")
    elif d_minus:
        admission = ("abstained", "domain_support_exclusion_conflict")
    else:
        admission = ("admitted", "domain_support")
    admission_value = {
        "state": admission[0],
        "reason": admission[1],
        "support_clause_ids": d_plus,
        "exclusion_clause_ids": d_minus,
    }
    supported: list[str] = []
    conflicted: list[str] = []
    route_id: str | None = None
    if admission[0] != "admitted":
        routing = ("not_evaluated", "admission_abstained", [])
    else:
        for concept in policy["concepts"]:
            positive, negative = _evaluate_collection(
                "concept", concept["ont_id"], None, concept, query_sequence
            )
            evidence.extend(positive + negative)
            if positive and negative:
                conflicted.append(concept["ont_id"])
            elif positive:
                supported.append(concept["ont_id"])
        if conflicted:
            routing = ("abstained", "concept_support_exclusion_conflict", [])
        elif not supported:
            routing = ("abstained", "no_concept_support", [])
        elif len(supported) == 1:
            routing = ("single", "single_supported_concept", supported)
        else:
            exact = next(
                (item for item in policy["joint_routes"] if item["ont_ids"] == supported), None
            )
            if exact is None:
                routing = ("ambiguous", "multiple_supported_without_joint_route", [])
            else:
                positive, negative = _evaluate_collection(
                    "joint_route", None, exact["joint_route_id"], exact, query_sequence
                )
                evidence.extend(positive + negative)
                if not positive:
                    routing = ("ambiguous", "multiple_supported_without_joint_route", [])
                elif negative:
                    routing = ("abstained", "joint_route_exclusion", [])
                else:
                    route_id = str(exact["joint_route_id"])
                    routing = ("multi", "explicit_joint_route", supported)
    evidence.sort(key=_evidence_key)
    witness_count = sum(len(item["witnesses"]) for item in evidence)
    if (
        len(evidence) > route_limits["evidence_entries"]
        or witness_count > route_limits["witnesses"]
    ):
        raise ValueError("evidence budget exhausted")
    routing_value = {
        "state": routing[0],
        "reason": routing[1],
        "selected_ont_ids": list(routing[2]),
        "supported_ont_ids": supported,
        "conflicted_ont_ids": conflicted,
        "joint_route_id": route_id,
    }
    return PolicyEvaluation(admission_value, routing_value, evidence, query_sequence, matching_work)


def _provenance_failures(policy: dict[str, Any], provenance: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    authority = policy["authority"]
    expected_identity = (
        policy["policy_id"],
        authority["owner_repo"],
        authority["revision"],
        authority["path"],
        authority["source_content_digest"],
    )
    actual_identity = (
        provenance["policy_id"],
        provenance["policy_owner_repo"],
        provenance["policy_revision"],
        provenance["policy_path"],
        provenance["policy_source_content_digest"],
    )
    if actual_identity != expected_identity:
        failures.append("provenance policy authority binding")
    expected: list[tuple[str, str, str, str]] = []
    for _scope, _ont, _route, _polarity, clause in _clauses(policy):
        for group in clause["all_of"]:
            for alternative in group["any_of"]:
                expected.append(
                    (
                        clause["clause_id"],
                        group["group_id"],
                        alternative["kind"],
                        alternative["value"],
                    )
                )

    def key(record):
        return (
            _bytes(record["clause_id"]),
            _bytes(record["group_id"]),
            _KIND_ORDER[record["kind"]],
            _bytes(record["value"]),
        )

    records = provenance["records"]
    if records != sorted(records, key=key):
        failures.append("provenance record order")
    actual = [
        (item["clause_id"], item["group_id"], item["kind"], item["value"]) for item in records
    ]
    if sorted(
        actual,
        key=lambda item: (_bytes(item[0]), _bytes(item[1]), _KIND_ORDER[item[2]], _bytes(item[3])),
    ) != sorted(
        expected,
        key=lambda item: (_bytes(item[0]), _bytes(item[1]), _KIND_ORDER[item[2]], _bytes(item[3])),
    ) or len(actual) != len(set(actual)):
        failures.append("provenance alternative bijection")
    for record in records:
        if record["source_owner_repo"] != authority["owner_repo"] or not _canonical_path(
            record["source_path"]
        ):
            failures.append("provenance owner or source path")
    return failures
