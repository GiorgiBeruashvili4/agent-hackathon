"""Export shared Pydantic JSON schemas to contracts/schemas/."""

from __future__ import annotations

import json
from pathlib import Path

from contracts.models import (
    ApprovalDecision,
    ApprovalRequest,
    AuditEvent,
    CreateMerchantOrder,
    DeliveryVerdictRequest,
    GuardDecision,
    Mandate,
    MandateRequirements,
    MerchantIdentity,
    MerchantOrderResponse,
    MerchantWebhook,
    Order,
    OrderDetails,
    PaymentLockRequest,
    PaymentLockResponse,
    PaymentMemoRequest,
    PaymentRefundEvent,
    PaymentRefundResponse,
    PaymentTransactionResponse,
    Product,
    PurchaseResponse,
    PurchaseRequest,
    Quote,
)

SCHEMAS = (
    Mandate,
    MandateRequirements,
    Product,
    Quote,
    PurchaseRequest,
    PurchaseResponse,
    GuardDecision,
    Order,
    OrderDetails,
    AuditEvent,
    MerchantIdentity,
    CreateMerchantOrder,
    MerchantOrderResponse,
    ApprovalRequest,
    ApprovalDecision,
    MerchantWebhook,
    DeliveryVerdictRequest,
    PaymentLockRequest,
    PaymentLockResponse,
    PaymentMemoRequest,
    PaymentRefundEvent,
    PaymentRefundResponse,
    PaymentTransactionResponse,
)


def export_schemas() -> Path:
    directory = Path(__file__).parent / "schemas"
    directory.mkdir(parents=True, exist_ok=True)
    for model in SCHEMAS:
        path = directory / f"{model.__name__}.schema.json"
        path.write_text(
            json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return directory


if __name__ == "__main__":
    print(f"JSON Schemas exported to {export_schemas()}")
