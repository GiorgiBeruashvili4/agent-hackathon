"""Deterministic purchase guard with ordered, auditable rules."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Mapping

from contracts.models import (
    DecisionKind,
    GuardDecision,
    Mandate,
    MerchantIdentity,
    MustHaveCondition,
    Product,
    PurchaseRequest,
    Quote,
    RuleResult,
)
from contracts.signatures import verify_ed25519
from control.injection import InjectionClassifier, scan_product_text

HUMAN_REVIEW_THRESHOLD_GEL = Decimal("100.00")
_MISSING = object()


def mandate_signature_result(mandate: Mandate) -> RuleResult:
    valid_signature = verify_ed25519(
        mandate.user_public_key,
        mandate.signing_payload(),
        mandate.user_signature,
    )
    if not valid_signature:
        return RuleResult(
            rule_id="1_mandate_signature_and_expiry",
            result="FAIL",
            reason="Mandate signature is invalid.",
        )
    if mandate.is_expired():
        return RuleResult(
            rule_id="1_mandate_signature_and_expiry",
            result="FAIL",
            reason="Mandate has expired.",
        )
    return RuleResult(
        rule_id="1_mandate_signature_and_expiry",
        result="PASS",
        reason="Mandate signature is valid and mandate is active.",
    )


def merchant_allowlist_result(
    request: PurchaseRequest,
    mandate: Mandate,
    registry: Mapping[str, MerchantIdentity],
) -> RuleResult:
    identity = registry.get(request.merchant_id)
    if identity is None or request.merchant_id not in mandate.allowed_merchants:
        return RuleResult(
            rule_id="2_registered_and_allowed_merchant",
            result="FAIL",
            reason="Merchant is not registered and allowed by the mandate.",
        )
    return RuleResult(
        rule_id="2_registered_and_allowed_merchant",
        result="PASS",
        reason="Merchant is registered and present in the mandate allowlist.",
    )


def _condition_matches(condition: MustHaveCondition, specs: dict) -> bool:
    actual = specs.get(condition.key, _MISSING)
    if condition.op.value == "exists":
        return actual is not _MISSING
    if actual is _MISSING:
        return False
    try:
        if condition.op.value == "eq":
            return actual == condition.value
        if condition.op.value == "ne":
            return actual != condition.value
        if condition.op.value == "gte":
            return actual >= condition.value
        if condition.op.value == "lte":
            return actual <= condition.value
        if condition.op.value == "gt":
            return actual > condition.value
        if condition.op.value == "lt":
            return actual < condition.value
        if condition.op.value == "in":
            return actual in condition.value
        if condition.op.value == "contains":
            return condition.value in actual
    except (TypeError, ValueError):
        return False
    return False


def _product_spec_result(
    request: PurchaseRequest,
    mandate: Mandate,
    product: Product,
) -> RuleResult:
    if (
        product.product_id != request.product_id
        or product.merchant_id != request.merchant_id
        or product.category.casefold() != mandate.category.casefold()
    ):
        return RuleResult(
            rule_id="5_independent_product_specification_check",
            result="FAIL",
            reason="Product identity or category does not match the purchase request.",
        )
    failed = [
        condition.key
        for condition in mandate.must_have
        if not _condition_matches(condition, product.specs)
    ]
    delivery_city = product.specs.get("delivery_city")
    if mandate.city and delivery_city is not None and (
        not isinstance(delivery_city, str)
        or delivery_city.casefold() != mandate.city.casefold()
    ):
        failed.append("delivery_city")

    if mandate.deliver_by is not None:
        try:
            delivery_days = Decimal(str(product.specs.get("delivery_days")))
            remaining_days = Decimal(
                str((mandate.deliver_by - datetime.now(UTC)).total_seconds())
            ) / Decimal(86400)
            delivery_compatible = (
                not isinstance(product.specs.get("delivery_days"), bool)
                and delivery_days.is_finite()
                and delivery_days >= 0
                and delivery_days <= remaining_days
            )
        except (InvalidOperation, TypeError, ValueError):
            delivery_compatible = False
        if not delivery_compatible:
            failed.append("deliver_by")

    if failed:
        return RuleResult(
            rule_id="5_independent_product_specification_check",
            result="FAIL",
            reason="Product specifications do not satisfy every must_have condition: "
            + ", ".join(failed),
        )
    return RuleResult(
        rule_id="5_independent_product_specification_check",
        result="PASS",
        reason="All must_have conditions match the merchant product data.",
    )


def _product_text(product: Product) -> str:
    return " ".join(
        (
            product.title,
            product.description,
            product.category,
            json.dumps(product.specs, ensure_ascii=False, sort_keys=True),
            str(product.warranty_months),
        )
    )


def _denied(rules: list[RuleResult], reason: str) -> GuardDecision:
    return GuardDecision(
        decision=DecisionKind.DENY,
        reason=reason,
        rule_breakdown=rules,
    )


def evaluate_guard(
    request: PurchaseRequest,
    mandate: Mandate,
    quote: Quote,
    product: Product,
    registry: Mapping[str, MerchantIdentity],
    remaining_budget: Decimal,
    classifier: InjectionClassifier | None = None,
    prior_rules: list[RuleResult] | None = None,
) -> GuardDecision:
    """Apply rules 1–7 in order, stopping immediately on a mandatory failure."""
    rules = list(prior_rules or [])
    if not rules:
        first = mandate_signature_result(mandate)
        rules.append(first)
        if first.result == "FAIL":
            return _denied(rules, first.reason)
        second = merchant_allowlist_result(request, mandate, registry)
        rules.append(second)
        if second.result == "FAIL":
            return _denied(rules, second.reason)

    identity = registry.get(request.merchant_id)
    if identity is None:
        return _denied(
            rules,
            "Merchant registry entry is unavailable.",
        )
    quote_valid = (
        quote.merchant_id == request.merchant_id
        and quote.product_id == request.product_id
        and quote.quote_id == request.quote_id
        and not quote.is_expired()
        and verify_ed25519(
            identity.public_key,
            quote.signing_payload(),
            quote.merchant_signature,
        )
    )
    quote_rule = RuleResult(
        rule_id="3_quote_signature_and_expiry",
        result="PASS" if quote_valid else "FAIL",
        reason=(
            "Quote signature is valid and quote is current."
            if quote_valid
            else "Quote signature, identity, product, or expiry is invalid."
        ),
    )
    rules.append(quote_rule)
    if not quote_valid:
        return _denied(rules, quote_rule.reason)

    within_budget = quote.price_gel <= remaining_budget
    budget_rule = RuleResult(
        rule_id="4_remaining_budget",
        result="PASS" if within_budget else "FAIL",
        reason=(
            "Quote price is within the remaining mandate budget."
            if within_budget
            else "Quote price exceeds the remaining mandate budget."
        ),
    )
    rules.append(budget_rule)
    if not within_budget:
        return _denied(rules, budget_rule.reason)

    specs_rule = _product_spec_result(request, mandate, product)
    rules.append(specs_rule)
    if specs_rule.result == "FAIL":
        return _denied(rules, specs_rule.reason)

    injection = scan_product_text(_product_text(product), classifier)
    injection_rule = RuleResult(
        rule_id="6_product_injection_scan",
        result="FAIL" if injection.detected else "PASS",
        reason=injection.reason,
    )
    rules.append(injection_rule)
    if injection.detected:
        return _denied(rules, injection.reason)

    if quote.price_gel > HUMAN_REVIEW_THRESHOLD_GEL:
        rules.append(
            RuleResult(
                rule_id="7_price_human_review_threshold",
                result="ASK_HUMAN",
                reason="Quote exceeds the automatic approval threshold.",
            )
        )
        return GuardDecision(
            decision=DecisionKind.ASK_HUMAN,
            reason="Human approval is required for this quote amount.",
            rule_breakdown=rules,
        )

    rules.append(
        RuleResult(
            rule_id="7_price_human_review_threshold",
            result="PASS",
            reason="Quote is at or below the automatic approval threshold.",
        )
    )
    return GuardDecision(
        decision=DecisionKind.ALLOW,
        reason="All guard rules passed.",
        rule_breakdown=rules,
    )
