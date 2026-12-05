from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mandate(ContractModel):
    mandate_id: str = Field(min_length=1)
    buyer_id: str = Field(min_length=1)
    max_amount: Decimal = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    allowed_merchant_ids: list[str] = Field(default_factory=list)
    allowed_categories: list[str] = Field(default_factory=list)
    expires_at: datetime


class Product(ContractModel):
    product_id: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str
    category: str = Field(min_length=1)
    price: Decimal = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    in_stock: bool


class Quote(ContractModel):
    quote_id: str = Field(min_length=1)
    product_id: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    amount: Decimal = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    expires_at: datetime


class PurchaseRequest(ContractModel):
    product_id: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    quote_id: str = Field(min_length=1)


class GuardDecision(ContractModel):
    allowed: bool
    reason: str = Field(min_length=1)
    mandate_id: str | None = None


class OrderState(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    FULFILLED = "fulfilled"


class Order(ContractModel):
    order_id: str = Field(default_factory=lambda: str(uuid4()))
    product_id: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    quote_id: str = Field(min_length=1)
    state: OrderState = OrderState.PENDING
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AuditEvent(ContractModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    actor: str = Field(min_length=1)
    action: str = Field(min_length=1)
    resource_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
