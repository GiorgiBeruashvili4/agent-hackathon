"""Catalog, signed quotes, merchant orders, and demo webhook actions."""

from __future__ import annotations

import base64
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from nacl.signing import SigningKey

from contracts.models import (
    CreateMerchantOrder,
    MerchantIdentity,
    MerchantOrderResponse,
    MerchantWebhook,
    Product,
    Quote,
)
from contracts.signatures import ED25519_SEED_BYTES, decode_base64_key, sign_ed25519
from merchant.config import MerchantConfig, load_config

_CATALOG_FILES = ("shop_a.json", "shop_b.json", "shop_c.json")
_SIGNING_ENV = {
    "shop_a": "MERCHANT_SHOP_A_PRIVATE_KEY_BASE64",
    "shop_b": "MERCHANT_SHOP_B_PRIVATE_KEY_BASE64",
    "shop_c": "MERCHANT_SHOP_C_PRIVATE_KEY_BASE64",
}


class MerchantServiceError(RuntimeError):
    """Raised for invalid merchant operations without exposing configuration."""


class MerchantService:
    def __init__(self, config: MerchantConfig | None = None) -> None:
        self.config = config or load_config()
        self.products: dict[str, Product] = {}
        self.registry: dict[str, MerchantIdentity] = {}
        self.quotes: dict[UUID, Quote] = {}
        self.orders: dict[str, MerchantOrderResponse] = {}
        self._load_catalogs()
        self._load_registry()

    def _load_catalogs(self) -> None:
        for filename in _CATALOG_FILES:
            path = self.config.data_dir / filename
            for record in json.loads(path.read_text(encoding="utf-8")):
                product = Product.model_validate(record)
                if product.product_id in self.products:
                    raise ValueError("Merchant catalog contains a duplicate product id.")
                self.products[product.product_id] = product

    def _load_registry(self) -> None:
        raw = json.loads(
            (self.config.data_dir / "registry.json").read_text(encoding="utf-8")
        )
        self.registry = {
            merchant_id: MerchantIdentity(
                merchant_id=merchant_id,
                **identity,
            )
            for merchant_id, identity in raw.items()
        }

    def search_products(self, query: str) -> list[Product]:
        terms = query.casefold().split()
        if not terms:
            return list(self.products.values())
        matches = []
        for product in self.products.values():
            searchable = " ".join(
                (product.title, product.description, product.category)
            ).casefold()
            if all(term in searchable for term in terms):
                matches.append(product)
        return matches

    def get_product(self, product_id: str) -> Product:
        product = self.products.get(product_id)
        if product is None:
            raise KeyError("Product not found.")
        return product

    def _signing_seed(self, merchant_id: str) -> str:
        env_name = _SIGNING_ENV.get(merchant_id)
        if env_name is None:
            raise MerchantServiceError("Merchant signing identity is not configured.")
        seed = os.getenv(env_name, "").strip()
        if not seed or seed.lower().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        ):
            raise MerchantServiceError("Merchant signing key is not configured.")
        try:
            seed_bytes = decode_base64_key(seed, ED25519_SEED_BYTES)
        except ValueError:
            raise MerchantServiceError("Merchant signing key is invalid.") from None

        identity = self.registry.get(merchant_id)
        if identity is None:
            raise MerchantServiceError("Merchant is not registered.")
        actual_public_key = base64.b64encode(
            SigningKey(seed_bytes).verify_key.encode()
        ).decode("ascii")
        if actual_public_key != identity.public_key:
            raise MerchantServiceError("Merchant signing key does not match the registry.")
        return seed

    def get_quote(self, product_id: str) -> Quote:
        product = self.get_product(product_id)
        seed = self._signing_seed(product.merchant_id)
        unsigned = Quote(
            merchant_id=product.merchant_id,
            product_id=product.product_id,
            price_gel=product.price_gel,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            merchant_signature=base64.b64encode(bytes(64)).decode("ascii"),
        )
        signature = sign_ed25519(seed, unsigned.signing_payload())
        quote = unsigned.model_copy(update={"merchant_signature": signature})
        self.quotes[quote.quote_id] = quote
        return quote

    def get_quote_by_id(self, quote_id: UUID) -> Quote:
        quote = self.quotes.get(quote_id)
        if quote is None:
            raise KeyError("Quote not found.")
        return quote

    def create_order(self, request: CreateMerchantOrder) -> MerchantOrderResponse:
        quote = self.get_quote_by_id(request.quote_id)
        if quote.is_expired():
            raise ValueError("Quote has expired.")
        if (
            quote.merchant_id != request.merchant_id
            or quote.product_id != request.product_id
        ):
            raise ValueError("Order details do not match the signed quote.")
        order_id = str(uuid4())
        order = MerchantOrderResponse(
            merchant_order_id=order_id,
            control_order_id=request.control_order_id,
            merchant_id=request.merchant_id,
            product_id=request.product_id,
            quote_id=request.quote_id,
            status="created",
        )
        self.orders[order_id] = order
        return order

    def get_order_status(self, order_id: str) -> MerchantOrderResponse:
        order = self.orders.get(order_id)
        if order is None:
            raise KeyError("Merchant order not found.")
        return order

    async def set_order_status(
        self, order_id: str, target: str, variant: str = "correct"
    ) -> MerchantOrderResponse:
        order = self.get_order_status(order_id)
        expected = "created" if target == "shipped" else "shipped"
        if order.status != expected:
            raise ValueError("Merchant order is not in the required state.")
        if variant not in {"correct", "wrong_model"}:
            raise ValueError("Unsupported delivery variant.")
        updated = order.model_copy(update={"status": target})

        event = "order.shipped" if target == "shipped" else "order.delivered"
        webhook = MerchantWebhook(
            event=event,
            merchant_order_id=order.merchant_order_id,
            control_order_id=order.control_order_id,
            merchant_id=order.merchant_id,
            product_id=order.product_id,
            variant=variant,
        )
        await self._send_webhook(webhook)
        self.orders[order_id] = updated
        return updated

    async def _send_webhook(self, webhook: MerchantWebhook) -> None:
        if not self.config.webhook_secret or self.config.webhook_secret.lower().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        ):
            raise MerchantServiceError("Merchant webhook secret is not configured.")
        try:
            async with httpx.AsyncClient(
                base_url=self.config.control_base_url, timeout=5.0
            ) as client:
                response = await client.post(
                    "/webhooks/merchant",
                    json=webhook.model_dump(mode="json"),
                    headers={"X-TrustCart-Webhook-Secret": self.config.webhook_secret},
                )
                response.raise_for_status()
        except httpx.HTTPError:
            raise MerchantServiceError("Control webhook delivery failed.") from None
