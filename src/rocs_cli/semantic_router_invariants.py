"""Cross-field invariants for semantic-router-v0."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from rocs_cli.semantic_invariants import validate_invariants as validate_discovery_invariants
from rocs_cli.semantic_protocol import object_digest as discovery_digest
from rocs_cli.semantic_router_evaluation import (
    PolicyEvaluation as PolicyEvaluation,
)
from rocs_cli.semantic_router_evaluation import (
    _bytes,
    _canonical_path,
    _evidence_key,
    _ordered_unique,
    _policy_shape_failures,
    _provenance_failures,
    evaluate_policy,
)
from rocs_cli.semantic_router_protocol import (
    _SCHEMA_NAMES,
    derived_discovery_request,
    jcs_bytes,
    object_digest,
    route_capabilities,
    shape_usage,
    validate_definition,
    validate_protocol,
    verify_object_digest,
)


def _lineage_failures(instance: dict[str, Any], context: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    request = context.get("request")
    policy = context.get("policy")
    provenance = context.get("provenance")
    effective = context.get("effective_execution")
    if request:
        request_digest = object_digest("caller_request", request)
        if instance.get("caller_request_digest") != request_digest:
            failures.append("caller request digest binding")
    if policy and instance.get("routing_policy_digest") != policy.get("routing_policy_digest"):
        failures.append("routing policy digest binding")
    if provenance and instance.get("provenance_manifest_digest") != provenance.get(
        "provenance_manifest_digest"
    ):
        failures.append("provenance manifest digest binding")
    if effective:
        for key in (
            "corpus_snapshot_digest",
            "routing_policy_digest",
            "tool_identity",
            "provenance_manifest_digest",
            "algorithm",
        ):
            if instance.get(key) != effective.get(key):
                failures.append(f"effective execution {key} binding")
        if instance.get("effective_execution_digest") != effective.get(
            "effective_execution_digest"
        ):
            failures.append("effective execution digest binding")
    return failures


def _result_state_failures(instance: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    admission = instance["admission"]
    routing = instance["routing"]
    support = admission["support_clause_ids"]
    exclusion = admission["exclusion_clause_ids"]
    expected_admission = (
        ("abstained", "no_policy_domain_support")
        if not support and not exclusion
        else ("abstained", "explicit_domain_exclusion")
        if not support
        else ("abstained", "domain_support_exclusion_conflict")
        if exclusion
        else ("admitted", "domain_support")
    )
    if (admission["state"], admission["reason"]) != expected_admission:
        failures.append("admission internal matrix")
    for name in ("support_clause_ids", "exclusion_clause_ids"):
        values = admission[name]
        if not _ordered_unique(values, _bytes):
            failures.append(f"{name} order or uniqueness")
    allowed = {
        "not_evaluated": {"admission_abstained"},
        "single": {"single_supported_concept"},
        "multi": {"explicit_joint_route"},
        "ambiguous": {"multiple_supported_without_joint_route"},
        "abstained": {
            "no_concept_support",
            "concept_support_exclusion_conflict",
            "joint_route_exclusion",
        },
    }
    if routing["reason"] not in allowed[routing["state"]]:
        failures.append("routing state reason matrix")
    selected, supported, conflicted = (
        routing[key] for key in ("selected_ont_ids", "supported_ont_ids", "conflicted_ont_ids")
    )
    for name, values in (
        ("selected", selected),
        ("supported", supported),
        ("conflicted", conflicted),
    ):
        if not _ordered_unique(values, _bytes):
            failures.append(f"{name} ontology order or uniqueness")
    if set(supported) & set(conflicted):
        failures.append("supported conflicted disjointness")
    if admission["state"] == "abstained" and not (
        routing["state"] == "not_evaluated"
        and not selected
        and not supported
        and not conflicted
        and routing["joint_route_id"] is None
    ):
        failures.append("admission abstention routing suppression")
    if admission["state"] == "admitted" and routing["state"] == "not_evaluated":
        failures.append("admitted routing evaluated")
    if routing["state"] == "single" and not (
        len(selected) == 1 and selected == supported and not conflicted
    ):
        failures.append("single selection cardinality")
    if routing["state"] == "multi" and not (
        len(selected) > 1 and selected == supported and not conflicted and routing["joint_route_id"]
    ):
        failures.append("multi selection cardinality")
    if routing["state"] not in ("single", "multi") and selected:
        failures.append("nonselection state selected ids")
    if routing["state"] != "multi" and routing["joint_route_id"] is not None:
        failures.append("joint route id closure")
    if conflicted and routing["reason"] != "concept_support_exclusion_conflict":
        failures.append("conflicted concept routing")
    if routing["reason"] == "concept_support_exclusion_conflict" and not conflicted:
        failures.append("conflict reason cardinality")
    if routing["reason"] == "no_concept_support" and (supported or conflicted):
        failures.append("no concept support cardinality")
    if routing["state"] == "ambiguous" and (len(supported) <= 1 or conflicted):
        failures.append("ambiguous support cardinality")
    if routing["reason"] == "joint_route_exclusion" and (len(supported) <= 1 or conflicted):
        failures.append("joint exclusion support cardinality")
    if instance["evidence"] != sorted(instance["evidence"], key=_evidence_key):
        failures.append("evidence order")
    for evidence in instance["evidence"]:
        if evidence["witnesses"] != sorted(
            evidence["witnesses"], key=lambda item: _bytes(item["group_id"])
        ):
            failures.append("witness order")
        if any(item["start_token"] >= item["end_token"] for item in evidence["witnesses"]):
            failures.append("witness span")
        if (
            (
                evidence["scope"] == "domain"
                and (evidence["ont_id"] is not None or evidence["joint_route_id"] is not None)
            )
            or (
                evidence["scope"] == "concept"
                and (evidence["ont_id"] is None or evidence["joint_route_id"] is not None)
            )
            or (
                evidence["scope"] == "joint_route"
                and (evidence["ont_id"] is not None or evidence["joint_route_id"] is None)
            )
        ):
            failures.append("evidence scope closure")
    return failures


def validate_invariants(
    instance: dict[str, Any], definition: str | None = None, **context: Any
) -> list[str]:
    issues = (
        validate_definition(instance, definition) if definition else validate_protocol(instance)
    )
    if issues:
        return [f"schema:{issue.instance_path}:{issue.keyword}" for issue in issues]
    name = definition or _SCHEMA_NAMES.get(instance.get("schema"), "")
    if not name and instance.get("ok") is False:
        name = "routeErrorEnvelope"
    failures: list[str] = []
    if name == "routeRequest":
        if len(instance["query"].encode()) > instance["discovery_limits"]["query_bytes"]:
            failures.append("query UTF-8 byte limit")
        policy = context.get("policy")
        provenance = context.get("provenance")
        if policy and instance["expected_routing_policy_digest"] != policy.get(
            "routing_policy_digest"
        ):
            failures.append("expected routing policy digest binding")
        if provenance and instance["expected_provenance_manifest_digest"] != provenance.get(
            "provenance_manifest_digest"
        ):
            failures.append("expected provenance manifest digest binding")
    elif name == "routingPolicy":
        if not verify_object_digest("routing_policy", instance):
            failures.append("routing policy digest")
        scratch = deepcopy(instance)
        failures.extend(_policy_shape_failures(scratch, context.get("route_limits")))
        provenance = context.get("provenance")
        if provenance:
            if instance["provenance_manifest_digest"] != provenance.get(
                "provenance_manifest_digest"
            ):
                failures.append("policy provenance manifest digest binding")
            failures.extend(_provenance_failures(instance, provenance))
        corpus_kinds = context.get("corpus_kinds")
        if corpus_kinds is not None:
            concept_ids = [item["ont_id"] for item in instance["concepts"]]
            if any(corpus_kinds.get(item) != "concept" for item in concept_ids):
                failures.append("policy concept corpus identity")
            if any(
                item not in concept_ids
                for route in instance["joint_routes"]
                for item in route["ont_ids"]
            ):
                failures.append("joint route concept identity")
    elif name == "provenanceManifest":
        if not verify_object_digest("provenance_manifest", instance):
            failures.append("provenance manifest digest")
        if not _canonical_path(instance["policy_path"]):
            failures.append("canonical provenance policy path")
        policy = context.get("policy")
        if policy:
            failures.extend(_provenance_failures(policy, instance))
    elif name == "routeEffectiveExecution":
        if not verify_object_digest("effective_execution", instance):
            failures.append("effective execution digest")
        if instance["tool_identity"]["digest"] != discovery_digest(
            "tool_identity", instance["tool_identity"]
        ):
            failures.append("tool identity digest")
        failures.extend(_lineage_failures(instance, context))
        request = context.get("request")
        if request and (
            instance["discovery_limits"] != request["discovery_limits"]
            or instance["route_limits"] != request["route_limits"]
        ):
            failures.append("effective limits binding")
        nested = context.get("discovery_effective_execution")
        if nested:
            nested_failures = validate_discovery_invariants(nested, "effectiveExecution")
            failures.extend(
                f"nested discovery effective execution:{item}" for item in nested_failures
            )
            if instance["nested_discovery_effective_execution_digest"] != nested.get(
                "effective_execution_digest"
            ):
                failures.append("nested discovery effective execution digest binding")
            if request:
                derived_digest = discovery_digest(
                    "caller_request", derived_discovery_request(request)
                )
                expected = {
                    "caller_request_digest": derived_digest,
                    "corpus_snapshot_digest": instance["corpus_snapshot_digest"],
                    "tool_identity": instance["tool_identity"],
                    "algorithm": {"id": "rocs-lexical-v0", "unicode_data": "15.0.0"},
                    "effective_limits": request["discovery_limits"],
                }
                for key, value in expected.items():
                    if nested.get(key) != value:
                        failures.append(f"nested discovery effective execution {key} binding")
    elif name == "routeResult":
        if not verify_object_digest("result", instance):
            failures.append("route result digest")
        failures.extend(_result_state_failures(instance))
        failures.extend(_lineage_failures(instance, context))
        request = context.get("request")
        policy = context.get("policy")
        if request and policy:
            try:
                expected = evaluate_policy(policy, request["query"], request["route_limits"])
                if instance["admission"] != expected.admission:
                    failures.append("admission matrix or clause binding")
                if instance["routing"] != expected.routing:
                    failures.append("routing matrix or identity binding")
                if instance["evidence"] != expected.evidence:
                    failures.append("evidence schedule or witness binding")
            except ValueError:
                failures.append("policy resource accounting")
        discovery = instance["discovery_result"]
        if request:
            derived = derived_discovery_request(request)
            if discovery["caller_request_digest"] != discovery_digest("caller_request", derived):
                failures.append("nested discovery caller request binding")
            failures.extend(
                f"nested discovery:{item}"
                for item in validate_discovery_invariants(discovery, request=derived)
            )
            if discovery["effective_limits"] != request["discovery_limits"]:
                failures.append("nested discovery limits binding")
            if len(jcs_bytes(instance)) > request["route_limits"]["result_bytes"]:
                failures.append("route result byte limit")
        if (
            discovery["corpus_snapshot_digest"] != instance["corpus_snapshot_digest"]
            or discovery["tool_identity"] != instance["tool_identity"]
        ):
            failures.append("nested discovery lineage binding")
        effective = context.get("effective_execution")
        if (
            effective
            and discovery["effective_execution_digest"]
            != effective["nested_discovery_effective_execution_digest"]
        ):
            failures.append("nested discovery effective execution binding")
    elif name == "routeErrorEnvelope":
        error = instance["error"]
        from rocs_cli.semantic_router_protocol import SAFE_ERROR_MESSAGES

        if error["message"] != SAFE_ERROR_MESSAGES[error["kind"]]:
            failures.append("safe error message")
    elif name == "routeCapabilities":
        if instance != route_capabilities():
            failures.append("route capabilities exactness")
    return failures


def validate_bundle(
    *,
    request: dict[str, Any],
    policy: dict[str, Any],
    provenance: dict[str, Any],
    effective_execution: dict[str, Any],
    result: dict[str, Any],
    discovery_effective_execution: dict[str, Any] | None = None,
    corpus_kinds: Mapping[str, str] | None = None,
) -> list[str]:
    context: dict[str, Any] = {
        "request": request,
        "policy": policy,
        "provenance": provenance,
        "effective_execution": effective_execution,
        "discovery_effective_execution": discovery_effective_execution,
        "corpus_kinds": corpus_kinds,
    }
    failures: list[str] = []
    failures.extend(validate_invariants(request, **context))
    failures.extend(
        validate_invariants(
            policy,
            request=request,
            provenance=provenance,
            route_limits=request["route_limits"],
            corpus_kinds=corpus_kinds,
        )
    )
    failures.extend(validate_invariants(provenance, request=request, policy=policy))
    limits = request["route_limits"]
    for label, value, byte_limit in (
        ("policy", policy, limits["policy_bytes"]),
        ("provenance", provenance, limits["provenance_bytes"]),
    ):
        depth, items = shape_usage(value)
        if len(jcs_bytes(value)) > byte_limit:
            failures.append(f"{label} byte limit")
        if depth > limits["parser_depth"]:
            failures.append(f"{label} parser depth limit")
        if items > limits["collection_items"]:
            failures.append(f"{label} collection items limit")
    failures.extend(validate_invariants(effective_execution, **context))
    failures.extend(validate_invariants(result, **context))
    return failures
