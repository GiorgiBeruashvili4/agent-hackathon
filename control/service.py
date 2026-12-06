"""Guard evaluation, order orchestration, and audit hook coordination."""

from __future__ import annotations

import hmac
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar
from uuid import UUID

import httpx
from pydantic import ValidationError

from contracts.models import (
    ApprovalDecision,
    CreateMerchantOrder,
    DecisionKind,
    GuardDecision,
    Mandate,
    MandateRequirements,
    MerchantIdentity,
    MerchantOrderResponse,
    MerchantWebhook,
    Order,
    OrderDetails,
    PaymentLockRequest,
    PaymentMemoRequest,
    PaymentRefundEvent,
    Product,
    PurchaseRequest,
    PurchaseResponse,
    RuleResult,
    Quote,
)
from contracts.order_state import OrderState, transition_order
from control.config import ControlConfig
from control.database import ControlStore
from control.guard import (
    evaluate_guard,
    mandate_signature_result,
    merchant_allowlist_result,
)
from control.injection import InjectionClassifier
from control.payments_client import PaymentsClient, PaymentsClientError


class ControlServiceError(RuntimeError):
    """Raised for safe, user-facing service errors."""


class MandateRejected(ValueError):
    """Raised when a mandate does not pass its signature and expiry check."""


T = TypeVar("T", Product, Quote)


class ControlService:
    def __init__(
        self,
        config: ControlConfig,
        *,
        store: ControlStore | None = None,
        classifier: InjectionClassifier | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        payments_client: PaymentsClient | None = None,
    ) -> None:
        self.config = config
        self.store = store or ControlStore(config.db_path)
        self.classifier = classifier
        self.http_transport = http_transport
        self.payments = payments_client or PaymentsClient(config)
        self.registry = self._load_registry(config.registry_path)

    @staticmethod
    def _load_registry(path: Path) -> dict[str, MerchantIdentity]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            merchant_id: MerchantIdentity(merchant_id=merchant_id, **identity)
            for merchant_id, identity in raw.items()
        }

    async def _audit(self, event_type: str, payload: dict[str, Any]) -> None:
        event, sequence = self.store.append_audit("control", event_type, payload)
        if sequence % self.config.audit_memo_every == 0:
            await self.payments.memo(
                PaymentMemoRequest(event_id=event.event_id, entry_hash=event.entry_hash)
            )

    async def register_mandate(self, mandate: Mandate) -> Mandate:
        result = mandate_signature_result(mandate)
        if result.result != "PASS":
            await self._audit(
                "mandate.rejected",
                {"mandate_id": str(mandate.mandate_id), "reason_code": result.rule_id},
            )
            raise MandateRejected(result.reason)
        try:
            self.store.store_mandate(mandate)
        except sqlite3.IntegrityError:
            raise ControlServiceError("Mandate could not be stored.") from None
        await self._audit(
            "mandate.accepted",
            {"mandate_id": str(mandate.mandate_id), "user_id": mandate.user_id},
        )
        return mandate

    async def _merchant_get(
        self, path: str, model: type[T]
    ) -> T:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.merchant_base_url,
                timeout=5.0,
                transport=self.http_transport,
            ) as client:
                response = await client.get(path)
                response.raise_for_status()
            return model.model_validate(response.json())
        except (httpx.HTTPError, ValidationError, ValueError):
            raise ControlServiceError("Merchant lookup failed.") from None

    def _early_denial(
        self, request: PurchaseRequest, mandate: Mandate
    ) -> tuple[RuleResult, ...] | GuardDecision:
        first = mandate_signature_result(mandate)
        rules = [first]
        if first.result == "FAIL":
            return GuardDecision(
                decision=DecisionKind.DENY,
                reason=first.reason,
                rule_breakdown=rules,
            )
        second = merchant_allowlist_result(request, mandate, self.registry)
        rules.append(second)
        if second.result == "FAIL":
            return GuardDecision(
                decision=DecisionKind.DENY,
                reason=second.reason,
                rule_breakdown=rules,
            )
        return tuple(rules)

    async def purchase(self, request: PurchaseRequest) -> PurchaseResponse:
        existing = self.store.get_purchase_response(request)
        if existing is not None:
            return existing
        mandate = self.store.get_mandate(request.mandate_id)
        if mandate is None:
            raise KeyError("Mandate not found.")
        prefix = self._early_denial(request, mandate)
        if isinstance(prefix, GuardDecision):
            response, created = self.store.record_purchase_decision(
                request, prefix
            )
            if created:
                await self._audit(
                    "purchase.denied",
                    {
                        "request_id": str(request.request_id),
                        "mandate_id": str(mandate.mandate_id),
                        "decision": prefix.decision.value,
                        "reason": prefix.reason,
                        "rule_breakdown": [
                            rule.model_dump(mode="json")
                            for rule in prefix.rule_breakdown
                        ],
                    },
                )
            return response

        quote = await self._merchant_get(
            f"/quotes/{request.quote_id}", Quote
        )
        product = await self._merchant_get(
            f"/products/{request.product_id}", Product
        )
        response, created = self.store.reserve_purchase(
            request=request,
            mandate=mandate,
            quote=quote,
            product=product,
            evaluate=lambda remaining: evaluate_guard(
                request=request,
                mandate=mandate,
                quote=quote,
                product=product,
                registry=self.registry,
                remaining_budget=remaining,
                classifier=self.classifier,
                prior_rules=list(prefix),
            ),
        )
        if not created:
            return response
        order = response.order
        if order is None:
            raise RuntimeError("Reserved purchase has no order.")
        await self._audit(
            "purchase.evaluated",
            {
                "order_id": str(order.order_id),
                "mandate_id": str(order.mandate_id),
                "merchant_id": order.merchant_id,
                "decision": response.decision.decision.value,
                "reason": response.decision.reason,
                "rule_breakdown": [
                    rule.model_dump(mode="json")
                    for rule in response.decision.rule_breakdown
                ],
            },
        )

        if response.decision.decision == DecisionKind.DENY:
            order = await self._transition(
                order.order_id, OrderState.REJECTED, "order.rejected"
            )
        elif response.decision.decision == DecisionKind.ASK_HUMAN:
            order = await self._transition(
                order.order_id,
                OrderState.AWAITING_HUMAN,
                "order.awaiting_human",
            )
        else:
            order = await self._transition(
                order.order_id, OrderState.APPROVED, "order.approved"
            )
            order = await self._orchestrate(order)
        return PurchaseResponse(decision=response.decision, order=order)

    async def _transition(
        self,
        order_id: UUID,
        target: OrderState,
        event_type: str,
        changes: dict[str, Any] | None = None,
    ) -> Order:
        order = self.store.transition(order_id, target, changes)
        audit_payload: dict[str, Any] = {
            "order_id": str(order.order_id),
            "state": order.state.value,
        }
        for key, value in (changes or {}).items():
            if isinstance(value, datetime):
                audit_payload[key] = value.isoformat()
            elif isinstance(value, UUID):
                audit_payload[key] = str(value)
            elif isinstance(value, (str, int, float, bool)) or value is None:
                audit_payload[key] = value
        await self._audit(
            event_type,
            audit_payload,
        )
        return order

    async def _orchestrate(self, order: Order) -> Order:
        identity = self.registry[order.merchant_id]
        try:
            lock = await self.payments.lock(
                PaymentLockRequest(
                    order_id=order.order_id,
                    amount_gel=order.price_gel,
                    payout_wallet=identity.payout_wallet,
                    refund_at=order.deliver_by,
                )
            )
        except PaymentsClientError:
            order = await self._transition(
                order.order_id,
                OrderState.PAYMENT_FAILED,
                "order.payment_failed",
            )
            raise ControlServiceError(
                f"Payments service unavailable; order {order.order_id} was not placed."
            ) from None

        order = await self._transition(
            order.order_id,
            OrderState.PAYMENT_LOCKED,
            "order.payment_locked",
            {
                "escrow_ref": lock.escrow_ref,
                "lock_signature": lock.signature or lock.escrow_ref,
                "lock_explorer_url": lock.explorer_url,
                "deliver_by": order.deliver_by,
            },
        )
        request = CreateMerchantOrder(
            control_order_id=order.order_id,
            merchant_id=order.merchant_id,
            product_id=order.product_id,
            quote_id=order.quote_id,
            escrow_ref=lock.escrow_ref,
        )
        try:
            merchant_order = await self._merchant_create_order(request)
        except ControlServiceError:
            await self._transition(
                order.order_id,
                OrderState.MERCHANT_ORDER_FAILED,
                "order.merchant_create_failed",
            )
            raise ControlServiceError(
                f"Merchant order creation failed after escrow lock; order {order.order_id} needs review."
            ) from None
        return await self._transition(
            order.order_id,
            OrderState.MERCHANT_ORDER_CREATED,
            "order.merchant_order_created",
            {"merchant_order_id": merchant_order.merchant_order_id},
        )

    async def _merchant_create_order(
        self, request: CreateMerchantOrder
    ) -> MerchantOrderResponse:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.merchant_base_url,
                timeout=5.0,
                transport=self.http_transport,
            ) as client:
                response = await client.post(
                    "/orders", json=request.model_dump(mode="json")
                )
                response.raise_for_status()
            return MerchantOrderResponse.model_validate(response.json())
        except (httpx.HTTPError, ValidationError, ValueError):
            raise ControlServiceError("Merchant order creation failed.") from None

    async def approval(self, request: ApprovalDecision) -> Order:
        order = self.store.get_order(request.target_order_id)
        if order is None:
            raise KeyError("Order not found.")
        if order.state != OrderState.AWAITING_HUMAN:
            raise ValueError("Order is not awaiting human approval.")
        if not request.is_approved:
            order = await self._transition(
                order.order_id, OrderState.REJECTED, "order.human_rejected"
            )
        else:
            order = await self._transition(
                order.order_id,
                OrderState.APPROVED,
                "order.human_approved",
            )
        audit_payload: dict[str, Any] = {
            "order_id": str(order.order_id),
            "approved": request.is_approved,
        }
        if request.reviewer is not None:
            audit_payload["reviewer"] = request.reviewer
        if request.reason is not None:
            audit_payload["reason"] = request.reason
        if request.purchase_request_id is not None:
            audit_payload["purchase_request_id"] = str(request.purchase_request_id)
        if request.approval_id is not None:
            audit_payload["approval_id"] = str(request.approval_id)
        await self._audit(
            "order.human_decision",
            audit_payload,
        )
        if not request.is_approved:
            return order
        return await self._orchestrate(order)

    async def merchant_webhook(self, webhook: MerchantWebhook) -> Order:
        order = self.store.get_order(webhook.control_order_id)
        if order is None:
            raise KeyError("Order not found.")
        if (
            order.merchant_id != webhook.merchant_id
            or order.product_id != webhook.product_id
            or order.merchant_order_id != webhook.merchant_order_id
        ):
            raise ValueError("Webhook does not match the stored order.")
        if webhook.event == "order.shipped":
            if order.state in {
                OrderState.SHIPPED,
                OrderState.DELIVERED,
                OrderState.DELIVERY_VERIFIED,
                OrderState.DELIVERY_DISPUTED,
            }:
                return order
            if order.state != OrderState.MERCHANT_ORDER_CREATED:
                raise ValueError("Order is not ready to ship.")
            return await self._transition(
                order.order_id, OrderState.SHIPPED, "order.shipped"
            )
        if order.state in {
            OrderState.DELIVERED,
            OrderState.DELIVERED,
            OrderState.DELIVERY_VERIFIED,
            OrderState.DELIVERY_DISPUTED,
        }:
            return order
        if order.state != OrderState.SHIPPED:
            raise ValueError("Order is not ready to deliver.")
        order = await self._transition(
            order.order_id, OrderState.DELIVERED, "order.delivered"
        )
        if webhook.variant == "wrong_model":
            return await self._delivery_verdict(
                order,
                matches_request=False,
                note="Merchant webhook reported a wrong-model delivery.",
                actor="control.webhook",
            )
        return order

    async def delivery_verdict(
        self, order_id: UUID, matches_request: bool, note: str = ""
    ) -> Order:
        order = self.store.get_order(order_id)
        if order is None:
            raise KeyError("Order not found.")
        if order.state == OrderState.DELIVERY_VERIFIED and matches_request:
            return order
        if order.state == OrderState.REFUNDED and not matches_request:
            return order
        if order.state == OrderState.DELIVERY_DISPUTED and matches_request:
            raise ValueError("A disputed delivery cannot be changed to verified.")
        if order.state not in {
            OrderState.DELIVERED,
            OrderState.DELIVERY_DISPUTED,
        }:
            raise ValueError("Delivery verdict is only available after delivery.")
        return await self._delivery_verdict(
            order,
            matches_request=matches_request,
            note=note,
            actor="control",
        )

    async def _delivery_verdict(
        self,
        order: Order,
        matches_request: bool,
        note: str,
        actor: str,
    ) -> Order:
        checked_at = datetime.now(UTC)
        reason = note.strip()[:500] or (
            "Buyer confirmed the delivered item."
            if matches_request
            else "Buyer rejected or disputed the delivered item."
        )
        if matches_request:
            try:
                payment = await self.payments.release_payment(
                    order.order_id, order.merchant_id
                )
            except PaymentsClientError:
                raise ControlServiceError(
                    "Payments escrow release failed; order remains delivered."
                ) from None
            updated = await self._transition(
                order.order_id,
                OrderState.DELIVERY_VERIFIED,
                "order.delivery_verdict",
                {
                    "delivery_matches_request": True,
                    "delivery_reason": reason,
                    "delivery_checked_at": checked_at,
                    "release_signature": payment.signature,
                    "release_explorer_url": payment.explorer_url,
                    "released_at": checked_at,
                },
            )
            await self._audit(
                "payment.released",
                {
                    "order_id": str(order.order_id),
                    "merchant_id": order.merchant_id,
                    "signature": payment.signature,
                    "explorer_url": payment.explorer_url,
                    "released_at": checked_at.isoformat(),
                },
            )
            return updated

        if order.state == OrderState.DELIVERED:
            order = await self._transition(
                order.order_id,
                OrderState.DELIVERY_DISPUTED,
                "order.delivery_verdict",
                {
                    "delivery_matches_request": False,
                    "delivery_reason": reason,
                    "delivery_checked_at": checked_at,
                },
            )
        try:
            payment = await self.payments.refund_payment(order.order_id, reason)
        except PaymentsClientError:
            raise ControlServiceError(
                "Payments escrow refund failed; the order remains disputed."
            ) from None
        return await self.reconcile_refund(
            PaymentRefundEvent(
                order_id=order.order_id,
                signature=payment.signature,
                explorer_url=payment.explorer_url,
                reason=payment.reason,
                refunded_at=payment.refunded_at,
            ),
            actor=actor,
        )

    async def reconcile_refund(
        self,
        event: PaymentRefundEvent,
        *,
        actor: str = "payments",
    ) -> Order:
        order = self.store.get_order(event.order_id)
        if order is None:
            raise KeyError("Order not found.")
        if order.state == OrderState.REFUNDED:
            if order.refund_signature != event.signature:
                raise ValueError("Order was reconciled with a different refund.")
            return order
        eligible_states = {
            OrderState.APPROVED,
            OrderState.PAYMENT_FAILED,
            OrderState.PAYMENT_LOCKED,
            OrderState.MERCHANT_ORDER_FAILED,
            OrderState.MERCHANT_ORDER_CREATED,
            OrderState.SHIPPED,
            OrderState.DELIVERED,
            OrderState.DELIVERY_DISPUTED,
        }
        if order.state not in eligible_states:
            raise ValueError("Order is not eligible for escrow refund reconciliation.")
        updated = await self._transition(
            order.order_id,
            OrderState.REFUNDED,
            "order.refunded",
            {
                "refund_signature": event.signature,
                "refund_explorer_url": event.explorer_url,
                "refund_reason": event.reason,
                "refunded_at": event.refunded_at,
            },
        )
        await self._audit(
            "payment.refunded",
            {
                "order_id": str(order.order_id),
                "signature": event.signature,
                "explorer_url": event.explorer_url,
                "reason": event.reason,
                "refunded_at": event.refunded_at.isoformat(),
                "actor": actor,
            },
        )
        return updated

    async def get_order(self, order_id: UUID) -> OrderDetails:
        order = self.store.get_order(order_id)
        if order is None:
            raise KeyError("Order not found.")
        mandate = self.store.get_mandate(order.mandate_id)
        if mandate is None:
            raise ControlServiceError("Stored order mandate is unavailable.")
        product = await self._merchant_get(
            f"/products/{order.product_id}", Product
        )
        requirements = MandateRequirements(
            category=mandate.category,
            must_have=mandate.must_have,
            nice_to_have=mandate.nice_to_have,
            budget_gel=mandate.budget_gel,
            deliver_by=mandate.deliver_by,
            city=mandate.city,
            allowed_merchants=mandate.allowed_merchants,
        )
        return OrderDetails.model_validate(
            {
                **order.model_dump(mode="python"),
                "requirements": requirements,
                "product": product,
            }
        )

    async def get_audit(self, limit: int = 100) -> dict[str, Any]:
        events = self.store.audit_events(limit)
        return {
            "events": events,
            "verification": self.store.verify_chain(),
        }

    async def verify_payment(self, signature: str) -> dict[str, object]:
        try:
            return await self.payments.verify_transaction(signature)
        except PaymentsClientError:
            raise ControlServiceError(
                "Solana transaction verification failed."
            ) from None

    def verify_webhook_secret(self, provided: str | None) -> bool:
        expected = self.config.webhook_secret
        return bool(
            expected
            and provided
            and not expected.lower().startswith(
                ("replace_", "replace-", "your_", "your-", "placeholder")
            )
            and hmac.compare_digest(expected, provided)
        )

    def verify_approval_secret(self, provided: str | None) -> bool:
        expected = self.config.approval_secret
        return bool(
            expected
            and provided
            and hmac.compare_digest(
                expected.encode("utf-8"), provided.encode("utf-8")
            )
        )

    def verify_payments_secret(self, provided: str | None) -> bool:
        expected = self.config.payments_secret
        return bool(
            expected
            and provided
            and not expected.lower().startswith(
                ("replace_", "replace-", "your_", "your-", "placeholder")
            )
            and hmac.compare_digest(expected, provided)
        )
