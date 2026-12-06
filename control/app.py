"""TrustCart control service (port 8002)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query

from contracts.models import (
    ApprovalDecision,
    DeliveryVerdictRequest,
    Mandate,
    MerchantWebhook,
    Order,
    OrderDetails,
    PurchaseRequest,
    PurchaseResponse,
)
from control.config import load_config
from control.database import PurchaseRequestConflict
from control.service import (
    ControlService,
    ControlServiceError,
    MandateRejected,
)

service = ControlService(load_config())


@asynccontextmanager
async def lifespan(app: FastAPI):
    service.store.initialize()
    yield


app = FastAPI(title="TrustCart Control", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"service": "control", "status": "ok"}


@app.post("/mandates", response_model=Mandate, status_code=201)
async def create_mandate(mandate: Mandate) -> Mandate:
    try:
        return await service.register_mandate(mandate)
    except MandateRejected as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except ControlServiceError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@app.post("/purchase-requests", response_model=PurchaseResponse)
async def create_purchase_request(request: PurchaseRequest) -> PurchaseResponse:
    try:
        return await service.purchase(request)
    except PurchaseRequestConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from None
    except ControlServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None


@app.post("/approvals", response_model=Order)
async def approve_order(
    request: ApprovalDecision,
    secret: str | None = Header(default=None, alias="X-Approval-Secret"),
) -> Order:
    if secret is None:
        raise HTTPException(status_code=401, detail="Approval authentication required.")
    if not service.verify_approval_secret(secret):
        raise HTTPException(status_code=403, detail="Invalid approval authentication.")
    try:
        return await service.approval(request)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from None
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ControlServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None


@app.post("/orders/{order_id}/delivery-verdict", response_model=Order)
async def delivery_verdict(
    order_id: UUID, request: DeliveryVerdictRequest
) -> Order:
    try:
        return await service.delivery_verdict(order_id, request.matches_request)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from None
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ControlServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None


@app.post("/webhooks/merchant", response_model=Order)
async def merchant_webhook(
    webhook: MerchantWebhook,
    secret: str | None = Header(default=None, alias="X-TrustCart-Webhook-Secret"),
) -> Order:
    if not service.verify_webhook_secret(secret):
        raise HTTPException(status_code=401, detail="Invalid webhook authentication.")
    try:
        return await service.merchant_webhook(webhook)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from None
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@app.get("/orders/{order_id}", response_model=OrderDetails)
async def get_order(order_id: UUID) -> OrderDetails:
    try:
        return await service.get_order(order_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from None
    except ControlServiceError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None


@app.get("/audit")
async def get_audit(limit: int = Query(default=100, ge=1, le=1000)):
    return await service.get_audit(limit)
