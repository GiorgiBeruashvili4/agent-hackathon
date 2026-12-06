"""Merchant FastAPI + MCP service (port 8001)."""

from __future__ import annotations

import hmac
import ipaddress
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel
from starlette.applications import Starlette

from contracts.models import (
    CreateMerchantOrder,
    MerchantOrderResponse,
    Product,
    Quote,
)
from merchant.service import MerchantService, MerchantServiceError

service = MerchantService()
mcp = FastMCP("TrustCart merchant")


def _json(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _authorize_admin(
    request: Request,
    provided_secret: str | None,
    expected_secret: str,
) -> None:
    client = request.client
    if client is not None:
        try:
            if ipaddress.ip_address(client.host).is_loopback:
                return
        except ValueError:
            pass

    if (
        expected_secret
        and provided_secret
        and not expected_secret.casefold().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        )
        and hmac.compare_digest(expected_secret, provided_secret)
    ):
        return
    raise HTTPException(
        status_code=401,
        detail="Merchant admin authentication required.",
    )


@mcp.tool()
def search_products(query: str) -> list[dict[str, Any]]:
    """Search the three demo merchant catalogs."""
    return [_json(product) for product in service.search_products(query)]


@mcp.tool()
def get_product(id: str) -> dict[str, Any]:
    """Return one catalog product by its product id."""
    try:
        return _json(service.get_product(id))
    except KeyError as error:
        raise ValueError(str(error)) from None


@mcp.tool()
def get_quote(product_id: str) -> dict[str, Any]:
    """Create a ten-minute Ed25519-signed quote for a product."""
    try:
        return _json(service.get_quote(product_id))
    except (KeyError, MerchantServiceError) as error:
        raise ValueError(str(error)) from None


@mcp.tool()
def create_order(quote_id: str, escrow_ref: str) -> dict[str, Any]:
    """Create a merchant order from an existing quote and escrow reference."""
    try:
        quote = service.get_quote_by_id(UUID(quote_id))
        order = service.create_order(
            CreateMerchantOrder(
                control_order_id=UUID(int=0),
                merchant_id=quote.merchant_id,
                product_id=quote.product_id,
                quote_id=quote.quote_id,
                escrow_ref=escrow_ref,
            )
        )
        return _json(order)
    except (ValueError, KeyError) as error:
        raise ValueError(str(error)) from None


@mcp.tool()
def get_order_status(order_id: str) -> dict[str, Any]:
    """Read the status of an existing merchant order."""
    try:
        return _json(service.get_order_status(order_id))
    except KeyError as error:
        raise ValueError(str(error)) from None


def create_app(merchant_service: MerchantService | None = None) -> FastAPI:
    active_service = merchant_service or service
    mcp_app: Starlette = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="TrustCart Merchant", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"service": "merchant", "status": "ok"}

    @app.get("/products/search", response_model=list[Product])
    async def rest_search_products(query: str = Query(default="")) -> list[Product]:
        return active_service.search_products(query)

    @app.get("/products/{product_id}", response_model=Product)
    async def rest_get_product(product_id: str) -> Product:
        try:
            return active_service.get_product(product_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Product not found.") from None

    @app.post("/quotes/{product_id}", response_model=Quote)
    async def rest_get_quote(product_id: str) -> Quote:
        try:
            return active_service.get_quote(product_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Product not found.") from None
        except MerchantServiceError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None

    @app.get("/quotes/{quote_id}", response_model=Quote)
    async def rest_get_quote_by_id(quote_id: UUID) -> Quote:
        try:
            return active_service.get_quote_by_id(quote_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Quote not found.") from None

    @app.post("/orders", response_model=MerchantOrderResponse)
    async def rest_create_order(request: CreateMerchantOrder) -> MerchantOrderResponse:
        try:
            return active_service.create_order(request)
        except (KeyError, ValueError):
            raise HTTPException(status_code=409, detail="Quote cannot create this order.") from None

    @app.get("/orders/{order_id}", response_model=MerchantOrderResponse)
    async def rest_get_order(order_id: str) -> MerchantOrderResponse:
        try:
            return active_service.get_order_status(order_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Order not found.") from None

    @app.post("/admin/ship/{order_id}", response_model=MerchantOrderResponse)
    async def admin_ship(
        order_id: str,
        request: Request,
        secret: str | None = Header(default=None, alias="X-TrustCart-Admin-Secret"),
    ) -> MerchantOrderResponse:
        _authorize_admin(request, secret, active_service.config.admin_secret)
        try:
            return await active_service.set_order_status(order_id, "shipped")
        except (KeyError, ValueError):
            raise HTTPException(status_code=409, detail="Order cannot be shipped.") from None
        except MerchantServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None

    @app.post("/admin/deliver/{order_id}", response_model=MerchantOrderResponse)
    async def admin_deliver(
        order_id: str,
        request: Request,
        variant: str = Query(default="correct"),
        secret: str | None = Header(default=None, alias="X-TrustCart-Admin-Secret"),
    ) -> MerchantOrderResponse:
        _authorize_admin(request, secret, active_service.config.admin_secret)
        if variant not in {"correct", "wrong_model"}:
            raise HTTPException(status_code=422, detail="Unsupported delivery variant.")
        try:
            return await active_service.set_order_status(
                order_id, "delivered", variant=variant
            )
        except (KeyError, ValueError):
            raise HTTPException(status_code=409, detail="Order cannot be delivered.") from None
        except MerchantServiceError as error:
            raise HTTPException(status_code=502, detail=str(error)) from None

    app.mount("/", mcp_app)
    return app


app = create_app()
