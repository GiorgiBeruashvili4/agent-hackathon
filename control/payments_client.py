"""HTTP-only client for Member 3's payments service."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from contracts.models import PaymentLockRequest, PaymentLockResponse, PaymentMemoRequest
from control.config import ControlConfig


class PaymentsClientError(RuntimeError):
    """Raised for payments-service failures without exposing response bodies."""


@dataclass(frozen=True)
class PaymentsClient:
    config: ControlConfig

    def _headers(self) -> dict[str, str]:
        secret = self.config.payments_secret
        if not secret or secret.lower().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        ):
            raise PaymentsClientError("Payments shared secret is not configured.")
        return {"X-Control-Secret": secret}

    async def lock(self, request: PaymentLockRequest) -> PaymentLockResponse:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.payments_base_url, timeout=5.0
            ) as client:
                response = await client.post(
                    "/lock",
                    json=request.model_dump(mode="json"),
                    headers=self._headers(),
                )
                response.raise_for_status()
            return PaymentLockResponse.model_validate(response.json())
        except (httpx.HTTPError, ValidationError, ValueError):
            raise PaymentsClientError("Payments escrow lock request failed.") from None

    async def memo(self, request: PaymentMemoRequest) -> bool:
        try:
            async with httpx.AsyncClient(
                base_url=self.config.payments_base_url, timeout=3.0
            ) as client:
                response = await client.post(
                    "/memo",
                    json=request.model_dump(mode="json"),
                    headers=self._headers(),
                )
                response.raise_for_status()
        except (PaymentsClientError, httpx.HTTPError, ValidationError, ValueError):
            return False
        return True
