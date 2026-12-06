"""Fail-closed explicit academic term and subscription-bundle policy."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping


SCHEMA_VERSION = "noticepilot.academicTermBundlePolicy.v0.1"
TERMS = frozenset({"spring", "summer", "fall", "winter"})
USER_SUBSCRIPTION_BUNDLES = frozenset({"spring_summer", "fall_winter"})
EVENT_SIDE_BUNDLES = frozenset({"spring_summer", "fall_winter", "both"})
RULE_KEYS = frozenset({"ruleId", "semanticEventCode", "academicPhase", "semanticMarkers", "primaryTerm", "allowedOccurrenceTerms", "termMemberships", "subscriptionBundle", "priority", "requiresReview"})


class AcademicTermBundlePolicyValidationError(ValueError):
    pass


def _fail_closed() -> dict[str, Any]:
    return {"status": "insufficient_bundle_evidence", "autoActivationEligible": False}


def load_academic_term_bundle_policy(value: Path | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(value, Path):
        try:
            value = json.loads(value.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AcademicTermBundlePolicyValidationError("term/bundle policy cannot be loaded") from exc
    if not isinstance(value, Mapping) or set(value) != {"schemaVersion", "policyVersion", "rules"}:
        raise AcademicTermBundlePolicyValidationError("term/bundle policy has unexpected or missing fields")
    if value["schemaVersion"] != SCHEMA_VERSION or value["policyVersion"] != "0.1" or not isinstance(value["rules"], list):
        raise AcademicTermBundlePolicyValidationError("unsupported term/bundle policy")
    rules: list[dict[str, Any]] = []
    ids: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for raw in value["rules"]:
        if not isinstance(raw, Mapping) or set(raw) != RULE_KEYS:
            raise AcademicTermBundlePolicyValidationError("policy rule has unexpected or missing fields")
        rule = dict(raw)
        if not isinstance(rule["ruleId"], str) or not rule["ruleId"] or rule["ruleId"] in ids:
            raise AcademicTermBundlePolicyValidationError("ruleId must be unique")
        if not all(isinstance(rule[key], str) and rule[key] for key in ("semanticEventCode", "academicPhase")):
            raise AcademicTermBundlePolicyValidationError("rule semantic fields must be non-empty strings")
        if not isinstance(rule["primaryTerm"], str) or not isinstance(rule["subscriptionBundle"], str):
            raise AcademicTermBundlePolicyValidationError("rule term and bundle must be scalar strings")
        if rule["primaryTerm"] not in TERMS or rule["subscriptionBundle"] not in USER_SUBSCRIPTION_BUNDLES:
            raise AcademicTermBundlePolicyValidationError("rule has an unsupported term or bundle")
        for key in ("semanticMarkers", "allowedOccurrenceTerms", "termMemberships"):
            items = rule[key]
            if not isinstance(items, list) or not items or any(not isinstance(item, str) or not item for item in items) or len(items) != len(set(items)):
                raise AcademicTermBundlePolicyValidationError(f"{key} must be a non-empty unique list")
        if not set(rule["allowedOccurrenceTerms"]) <= TERMS or not set(rule["termMemberships"]) <= TERMS or rule["primaryTerm"] not in rule["termMemberships"]:
            raise AcademicTermBundlePolicyValidationError("rule term membership is invalid")
        if not isinstance(rule["priority"], int) or isinstance(rule["priority"], bool) or rule["priority"] < 0 or not isinstance(rule["requiresReview"], bool):
            raise AcademicTermBundlePolicyValidationError("rule priority or review flag is invalid")
        pair = (rule["semanticEventCode"], rule["academicPhase"])
        if pair in pairs:
            raise AcademicTermBundlePolicyValidationError("policy semantic code/phase pairs must be unique")
        ids.add(rule["ruleId"]); pairs.add(pair); rules.append(rule)
    return {"schemaVersion": SCHEMA_VERSION, "policyVersion": "0.1", "rules": rules}


def evaluate_academic_term_bundle(policy: Mapping[str, Any], parent_evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve only exact explicit policy evidence; dates/months are ignored."""
    try:
        validated = load_academic_term_bundle_policy(policy)
    except AcademicTermBundlePolicyValidationError:
        return _fail_closed()
    if not isinstance(parent_evidence, Mapping):
        return _fail_closed()
    code = parent_evidence.get("semanticEventCode")
    phase = parent_evidence.get("academicPhase")
    evidence = parent_evidence.get("termEvidence")
    if not isinstance(code, str) or not isinstance(phase, str) or not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
        return _fail_closed()
    warnings = parent_evidence.get("warningCodes", [])
    if not isinstance(warnings, list) or any(not isinstance(item, str) for item in warnings) or "ambiguous_term_evidence" in warnings:
        return _fail_closed()
    rule = next((item for item in validated["rules"] if item["semanticEventCode"] == code and item["academicPhase"] == phase), None)
    if rule is None or not set(evidence).intersection(rule["semanticMarkers"]):
        return _fail_closed()
    return {"status": "resolved", "ruleId": rule["ruleId"], "primaryTerm": rule["primaryTerm"], "allowedOccurrenceTerms": list(rule["allowedOccurrenceTerms"]), "termMemberships": list(rule["termMemberships"]), "subscriptionBundle": rule["subscriptionBundle"], "eventBundle": rule["subscriptionBundle"], "priority": rule["priority"], "requiresReview": rule["requiresReview"], "autoActivationEligible": not rule["requiresReview"]}


__all__ = ["AcademicTermBundlePolicyValidationError", "EVENT_SIDE_BUNDLES", "USER_SUBSCRIPTION_BUNDLES", "evaluate_academic_term_bundle", "load_academic_term_bundle_policy"]
