"""HTTP-only client for Member 3's payments service."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import ValidationError

from contracts.models import (
    PaymentLockRequest,
    PaymentLockResponse,
    PaymentMemoRequest,
    PaymentTransactionResponse,
)
from control.config import ControlConfig


class PaymentsClientError(RuntimeError):
    """Raised for payments-service failures without exposing response bodies."""


@dataclass(frozen=True)
class PaymentsClient:
    config: ControlConfig
    http_transport: httpx.AsyncBaseTransport | None = None

    def _headers(self) -> dict[str, str]:
        secret = self.config.payments_secret
        if not secret or secret.lower().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        ):
            raise PaymentsClientError("Payments shared secret is not configured.")
        return {"X-Internal-Token": secret}

    async def lock(self, request: PaymentLockRequest) -> PaymentLockResponse:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.payments_base_url,
                timeout=5.0,
                transport=self.http_transport,
            ) as client:
                response = await client.post(
                    "/lock",
                    json={
                        "order_id": str(request.order_id),
                        "amount_gel": float(request.amount_gel),
                    },
                    headers=self._headers(),
                )
                response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise PaymentsClientError("Payments returned an invalid escrow response.")
            escrow_ref = payload.get("escrow_ref") or payload.get("signature")
            if not isinstance(escrow_ref, str) or not escrow_ref:
                raise PaymentsClientError("Payments returned no escrow transaction signature.")
            return PaymentLockResponse(escrow_ref=escrow_ref)
        except (httpx.HTTPError, ValidationError, ValueError):
            raise PaymentsClientError("Payments escrow lock request failed.") from None

    async def memo(self, request: PaymentMemoRequest) -> bool:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.payments_base_url,
                timeout=3.0,
                transport=self.http_transport,
            ) as client:
                response = await client.post(
                    "/memo",
                    json={"hash": request.entry_hash},
                    headers=self._headers(),
                )
                response.raise_for_status()
        except (PaymentsClientError, httpx.HTTPError, ValidationError, ValueError):
            return False
        return True

    async def release_payment(
        self, order_id: UUID, merchant_id: str
    ) -> PaymentTransactionResponse:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.payments_base_url,
                timeout=5.0,
                transport=self.http_transport,
            ) as client:
                response = await client.post(
                    "/release",
                    json={"order_id": str(order_id), "merchant_id": merchant_id},
                    headers=self._headers(),
                )
                response.raise_for_status()
            return PaymentTransactionResponse.model_validate(response.json())
        except (httpx.HTTPError, ValidationError, ValueError):
            raise PaymentsClientError("Payments escrow release request failed.") from None
