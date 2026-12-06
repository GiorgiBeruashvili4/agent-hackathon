"""Pydantic v2 models shared by TrustCart services."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from contracts.order_state import OrderState
from contracts.signatures import canonical_json


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConditionOperator(str, Enum):
    EQ = "eq"
    NE = "ne"
    GTE = "gte"
    LTE = "lte"
    GT = "gt"
    LT = "lt"
    IN = "in"
    CONTAINS = "contains"
    EXISTS = "exists"


class MustHaveCondition(ContractModel):
    key: str = Field(min_length=1, max_length=100)
    op: ConditionOperator
    value: Any = None


class Mandate(ContractModel):
    mandate_id: UUID = Field(default_factory=uuid4)
    user_id: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=100)
    must_have: list[MustHaveCondition] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    budget_gel: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    deliver_by: AwareDatetime
    city: str = Field(min_length=1, max_length=100)
    allowed_merchants: list[str] = Field(min_length=1)
    expires_at: AwareDatetime
    user_public_key: str = Field(min_length=1)
    user_signature: str = Field(min_length=1)

    @field_validator("allowed_merchants")
    @classmethod
    def unique_merchants(cls, values: list[str]) -> list[str]:
        if not values or len(set(values)) != len(values):
            raise ValueError("allowed_merchants must be non-empty and unique.")
        return values

    @field_validator("user_public_key")
    @classmethod
    def valid_user_public_key(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", value):
            raise ValueError("user_public_key must be base64-encoded Ed25519 public key.")
        return value

    @field_validator("user_signature")
    @classmethod
    def valid_user_signature(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9+/]{86}==", value):
            raise ValueError("user_signature must be base64-encoded Ed25519 signature.")
        return value

    def signing_payload(self) -> bytes:
        payload = self.model_dump(mode="json", exclude={"user_signature"})
        return canonical_json(payload).encode("utf-8")

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at <= (now or datetime.now(UTC))


class Product(ContractModel):
    product_id: str = Field(min_length=1, max_length=128)
    merchant_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(max_length=10_000)
    category: str = Field(min_length=1, max_length=100)
    price_gel: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    specs: dict[str, Any]
    warranty_months: int = Field(ge=0, default=0)


class Quote(ContractModel):
    quote_id: UUID = Field(default_factory=uuid4)
    merchant_id: str = Field(min_length=1, max_length=128)
    product_id: str = Field(min_length=1, max_length=128)
    price_gel: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    expires_at: AwareDatetime
    merchant_signature: str = Field(min_length=1)

    @field_validator("merchant_signature")
    @classmethod
    def valid_merchant_signature(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9+/]{86}==", value):
            raise ValueError("merchant_signature must be base64-encoded Ed25519 signature.")
        return value

    def signing_payload(self) -> bytes:
        payload = self.model_dump(mode="json", exclude={"merchant_signature"})
        return canonical_json(payload).encode("utf-8")

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at <= (now or datetime.now(UTC))


class PurchaseRequest(ContractModel):
    request_id: UUID = Field(default_factory=uuid4)
    mandate_id: UUID
    merchant_id: str = Field(min_length=1, max_length=128)
    product_id: str = Field(min_length=1, max_length=128)
    quote_id: UUID
    requested_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class DecisionKind(str, Enum):
    ALLOW = "ALLOW"
    ASK_HUMAN = "ASK_HUMAN"
    DENY = "DENY"


class RuleResult(ContractModel):
    rule_id: str = Field(min_length=1, max_length=80)
    result: Literal["PASS", "FAIL", "ASK_HUMAN", "SKIPPED"]
    reason: str = Field(max_length=500)


class GuardDecision(ContractModel):
    decision: DecisionKind
    reason: str = Field(min_length=1, max_length=500)
    rule_breakdown: list[RuleResult]
    approval_id: UUID | None = None
    order_id: UUID | None = None


class MandateRequirements(ContractModel):
    category: str
    must_have: list[MustHaveCondition]
    nice_to_have: list[str]
    budget_gel: Decimal
    deliver_by: AwareDatetime
    city: str
    allowed_merchants: list[str]


class Order(ContractModel):
    order_id: UUID
    mandate_id: UUID
    merchant_id: str
    product_id: str
    quote_id: UUID
    price_gel: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    state: OrderState
    guard_decision: GuardDecision
    deliver_by: AwareDatetime | None = None
    merchant_order_id: str | None = None
    escrow_ref: str | None = None
    lock_signature: str | None = None
    lock_explorer_url: str | None = None
    release_signature: str | None = None
    release_explorer_url: str | None = None
    released_at: AwareDatetime | None = None
    refund_signature: str | None = None
    refund_explorer_url: str | None = None
    refund_reason: str | None = Field(default=None, max_length=500)
    refunded_at: AwareDatetime | None = None
    delivery_matches_request: bool | None = None
    delivery_reason: str | None = Field(default=None, max_length=500)
    delivery_checked_at: AwareDatetime | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class OrderDetails(Order):
    requirements: MandateRequirements | None = None
    product: Product | None = None


class PurchaseResponse(ContractModel):
    decision: GuardDecision
    order: Order | None = None


class MerchantIdentity(ContractModel):
    merchant_id: str = Field(min_length=1, max_length=128)
    public_key: str = Field(min_length=1)
    payout_wallet: str = Field(min_length=1, max_length=128)


class CreateMerchantOrder(ContractModel):
    control_order_id: UUID
    merchant_id: str
    product_id: str
    quote_id: UUID
    escrow_ref: str = Field(min_length=1, max_length=256)


class MerchantOrderResponse(ContractModel):
    merchant_order_id: str
    control_order_id: UUID
    merchant_id: str
    product_id: str
    quote_id: UUID
    status: Literal["created", "shipped", "delivered"]


class ApprovalRequest(ContractModel):
    order_id: UUID
    action: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=128)


class ApprovalDecision(ContractModel):
    approval_id: UUID | None = None
    purchase_request_id: UUID | None = None
    order_id: UUID | None = None
    decision: Literal["approve", "reject"] | None = None
    approved: StrictBool | None = None
    action: Literal["approve", "reject"] | None = None
    reason: str | None = Field(default=None, max_length=500)
    reviewer: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("decision", "action", mode="before")
    @classmethod
    def normalize_choice(cls, value: Any) -> Any:
        return value.casefold() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_decision(self) -> ApprovalDecision:
        if self.order_id is None and self.approval_id is None:
            raise ValueError("order_id or approval_id is required.")
        choices = []
        if self.decision is not None:
            choices.append(self.decision == "approve")
        if self.approved is not None:
            choices.append(self.approved)
        if self.action is not None:
            choices.append(self.action == "approve")
            if self.reviewer is None:
                raise ValueError("reviewer is required when action is provided.")
        if not choices or any(choice != choices[0] for choice in choices):
            raise ValueError("Provide one consistent approve or reject decision.")
        return self

    @property
    def target_order_id(self) -> UUID:
        target = self.order_id or self.approval_id
        if target is None:
            raise ValueError("order_id or approval_id is required.")
        return target

    @property
    def is_approved(self) -> bool:
        if self.decision is not None:
            return self.decision == "approve"
        if self.approved is not None:
            return self.approved
        return self.action == "approve"


class MerchantWebhook(ContractModel):
    event: Literal["order.shipped", "order.delivered"]
    merchant_order_id: str
    control_order_id: UUID
    merchant_id: str
    product_id: str
    variant: Literal["correct", "wrong_model"] = "correct"
    occurred_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class DeliveryVerdictRequest(ContractModel):
    matches_request: bool
    note: str = Field(default="", max_length=500)


class PaymentRefundEvent(ContractModel):
    order_id: UUID
    signature: str = Field(min_length=1)
    explorer_url: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=500)
    refunded_at: AwareDatetime


class AuditEvent(ContractModel):
    event_id: UUID = Field(default_factory=uuid4)
    timestamp: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    actor: str = Field(min_length=1, max_length=128)
    event_type: str = Field(min_length=1, max_length=128)
    payload: dict[str, Any]
    prev_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    entry_hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    def canonical_event_json(self) -> str:
        event = self.model_dump(
            mode="json",
            exclude={"prev_hash", "entry_hash"},
        )
        return canonical_json(event)

    def expected_entry_hash(self) -> str:
        digest = hashlib.sha256()
        digest.update(self.prev_hash.encode("ascii"))
        digest.update(self.canonical_event_json().encode("utf-8"))
        return digest.hexdigest()

    @classmethod
    def create(
        cls,
        *,
        actor: str,
        event_type: str,
        payload: dict[str, Any],
        prev_hash: str,
    ) -> AuditEvent:
        event = cls(
            actor=actor,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            entry_hash="0" * 64,
        )
        return event.model_copy(update={"entry_hash": event.expected_entry_hash()})


class PaymentLockRequest(ContractModel):
    order_id: UUID
    amount_gel: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: Literal["GEL"] = "GEL"
    payout_wallet: str = Field(min_length=1, max_length=128)
    refund_at: AwareDatetime | None = None


class PaymentLockResponse(ContractModel):
    escrow_ref: str = Field(min_length=1, max_length=256)
    status: Literal["ok"] = "ok"
    signature: str | None = None
    explorer_url: str | None = None


class PaymentTransactionResponse(ContractModel):
    status: Literal["ok"]
    signature: str = Field(min_length=1)
    explorer_url: str = Field(min_length=1)


class PaymentRefundResponse(PaymentTransactionResponse):
    reason: str = Field(min_length=1, max_length=500)
    refunded_at: AwareDatetime


class PaymentMemoRequest(ContractModel):
    event_id: UUID
    entry_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
