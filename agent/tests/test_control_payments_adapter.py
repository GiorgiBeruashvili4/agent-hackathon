import asyncio
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from contracts.models import PaymentLockRequest, PaymentMemoRequest
from control.config import ControlConfig, load_config
from control.payments_client import PaymentsClient


class _Response:
    def __init__(self, payload: dict[str, str]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, str]:
        return self.payload


class _AsyncClient:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def __aenter__(self) -> "_AsyncClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def post(self, path: str, **kwargs: object) -> _Response:
        self.calls.append((path, kwargs))
        return self.response


def _config() -> ControlConfig:
    return ControlConfig(
        db_path=Path("unused.db"),
        registry_path=Path("unused.json"),
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="internal-token",
        webhook_secret="webhook-secret",
        approval_secret="approval-secret",
        audit_memo_every=10,
    )


def test_lock_adapts_control_contract_to_payments_api() -> None:
    order_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    client = _AsyncClient(_Response({"status": "ok", "signature": "devnet-signature"}))
    request = PaymentLockRequest(
        order_id=order_id,
        amount_gel=Decimal("1450.00"),
        payout_wallet="must-not-be-sent-to-payments",
    )

    with patch("control.payments_client.httpx.AsyncClient", return_value=client):
        response = asyncio.run(PaymentsClient(_config()).lock(request))

    assert response.escrow_ref == "devnet-signature"
    assert client.calls == [
        (
            "/lock",
            {
                "json": {"order_id": str(order_id), "amount_gel": 1450.0},
                "headers": {"X-Internal-Token": "internal-token"},
            },
        )
    ]


def test_audit_memo_adapts_hash_field_to_payments_api() -> None:
    client = _AsyncClient(_Response({"status": "ok", "signature": "memo-signature"}))
    request = PaymentMemoRequest(
        event_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        entry_hash="a" * 64,
    )

    with patch("control.payments_client.httpx.AsyncClient", return_value=client):
        success = asyncio.run(PaymentsClient(_config()).memo(request))

    assert success
    assert client.calls == [
        (
            "/memo",
            {
                "json": {"hash": "a" * 64},
                "headers": {"X-Internal-Token": "internal-token"},
            },
        )
    ]


def test_control_prefers_control_payments_secret_with_internal_token_fallback(
    monkeypatch,
) -> None:
    monkeypatch.setenv("INTERNAL_TOKEN", "payments-internal-token")
    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", "legacy-control-secret")

    assert load_config().payments_secret == "legacy-control-secret"

    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", "")
    assert load_config().payments_secret == "payments-internal-token"
