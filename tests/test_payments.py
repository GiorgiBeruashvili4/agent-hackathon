import asyncio
import json
import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from solders.hash import Hash
from solders.keypair import Keypair
from solders.transaction import Transaction

from contracts.models import PaymentLockResponse
from payments import main
from payments.solana_client import MEMO_PROGRAM_ID, TOKEN_PROGRAM_ID, SolanaClient


class MockResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.body


class MockAsyncClient:
    def __init__(self, rpc: "MockRPC", timeout: int) -> None:
        self.rpc = rpc

    async def __aenter__(self) -> "MockAsyncClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def post(self, url: str, json: dict[str, Any]) -> MockResponse:
        return MockResponse(self.rpc.respond(json))


class MockRPC:
    def __init__(self) -> None:
        self.sent_transactions = 0
        self.sent_account_keys: list[list[str]] = []
        self.sent_instructions: list[list[dict[str, Any]]] = []
        self.latest_blockhash_calls = 0
        self.expire_first_send = False
        self.pending_first_send = False
        self.transaction_not_found = False
        self.rpc_methods: list[str] = []

    def respond(self, request: dict[str, Any]) -> dict[str, Any]:
        method = request["method"]
        self.rpc_methods.append(method)
        if method == "getLatestBlockhash":
            self.latest_blockhash_calls += 1
            result: Any = {
                "value": {
                    "blockhash": str(Hash.new_unique()),
                    "lastValidBlockHeight": self.latest_blockhash_calls * 100,
                }
            }
        elif method == "sendTransaction":
            self.sent_transactions += 1
            transaction = Transaction.from_bytes(base64.b64decode(request["params"][0]))
            account_keys = [str(key) for key in transaction.message.account_keys]
            self.sent_account_keys.append(account_keys)
            self.sent_instructions.append(
                [
                    {
                        "program_id": account_keys[instruction.program_id_index],
                        "data": bytes(instruction.data),
                        "accounts": [
                            account_keys[index] for index in instruction.accounts
                        ],
                    }
                    for instruction in transaction.message.instructions
                ]
            )
            result = "mock-signature"
        elif method == "getSignatureStatuses":
            status = (
                {
                    "confirmationStatus": (
                        "processed"
                        if self.pending_first_send and self.sent_transactions == 1
                        else "confirmed"
                    ),
                    "err": None,
                }
                if self.pending_first_send and self.sent_transactions == 1
                else (
                    None
                    if self.expire_first_send and self.sent_transactions == 1
                    else {"confirmationStatus": "confirmed", "err": None}
                )
            )
            result = {"value": [status]}
        elif method == "getBlockHeight":
            result = 101 if self.expire_first_send and self.sent_transactions == 1 else 1
        elif method == "getTransaction":
            result = None if self.transaction_not_found else {
                "slot": 42,
                "transaction": {
                    "message": {
                        "accountKeys": [{"pubkey": "recipient-token-account"}],
                        "instructions": [{"parsed": "audit:sample-hash"}],
                    }
                },
                "meta": {
                    "preTokenBalances": [
                        {
                            "accountIndex": 0,
                            "mint": "sample-mint",
                            "uiTokenAmount": {"amount": "5"},
                        }
                    ],
                    "postTokenBalances": [
                        {
                            "accountIndex": 0,
                            "mint": "sample-mint",
                            "uiTokenAmount": {"amount": "8"},
                        }
                    ],
                },
            }
        else:
            raise AssertionError(f"Unexpected RPC method: {method}")
        return {"jsonrpc": "2.0", "id": request["id"], "result": result}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    keys_dir = tmp_path / ".keys"
    keys_dir.mkdir()
    wallet_keys = {name: Keypair() for name in ("payer", "user", "escrow")}
    merchant_key = Keypair()
    for name, keypair in {**wallet_keys, "merchant_a": merchant_key}.items():
        (keys_dir / f"{name}.json").write_text(
            json.dumps(list(bytes(keypair))), encoding="utf-8"
        )
    registry = {
        "decimals": 6,
        "tgel_mint": str(Keypair().pubkey()),
        "token_accounts": {
            name: str(Keypair().pubkey()) for name in ("user", "escrow")
        },
        "merchants": {
            "shop_a": {
                "payout_wallet": str(merchant_key.pubkey()),
                "payout_token_account": str(Keypair().pubkey()),
            }
        },
    }
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(main, "REGISTRY_PATH", registry_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "payments.db")
    rpc = MockRPC()
    monkeypatch.setattr(
        "payments.solana_client.httpx.AsyncClient",
        lambda timeout: MockAsyncClient(rpc, timeout),
    )
    monkeypatch.setenv("INTERNAL_TOKEN", "test-token")
    monkeypatch.delenv("CONTROL_PAYMENTS_SECRET", raising=False)
    monkeypatch.setenv("PAYMENTS_HOST", "127.0.0.1")
    monkeypatch.setattr(
        main,
        "SolanaClient",
        lambda: SolanaClient(rpc_url="http://mock-rpc", keys_dir=keys_dir),
    )
    with TestClient(main.app) as test_client:
        test_client.headers.update({"X-Internal-Token": "test-token"})
        test_client.rpc = rpc
        test_client.registry = registry
        yield test_client


def token_transfer(client: Any, transaction_index: int) -> dict[str, Any]:
    return next(
        instruction
        for instruction in client.rpc.sent_instructions[transaction_index]
        if instruction["program_id"] == str(TOKEN_PROGRAM_ID)
    )


def transaction_memos(client: Any, transaction_index: int) -> list[str]:
    return [
        instruction["data"].decode("utf-8")
        for instruction in client.rpc.sent_instructions[transaction_index]
        if instruction["program_id"] == str(MEMO_PROGRAM_ID)
    ]


def test_lock_happy_path_and_idempotency(client: Any) -> None:
    first = client.post("/lock", json={"order_id": "order-1", "amount_gel": 12.5})
    second = client.post("/lock", json={"order_id": "order-1", "amount_gel": 12.5})

    assert first.status_code == 200
    assert second.status_code == 200
    lock_response = PaymentLockResponse.model_validate(first.json())
    assert lock_response.escrow_ref == first.json()["signature"]
    assert lock_response.status == "ok"
    assert second.json()["signature"] == first.json()["signature"]
    assert first.json()["explorer_url"].endswith(
        f"/{first.json()['signature']}?cluster=devnet"
    )
    assert client.rpc.sent_transactions == 1
    instruction = token_transfer(client, 0)
    assert instruction["accounts"][0] == client.registry["token_accounts"]["user"]
    assert instruction["accounts"][2] == client.registry["token_accounts"]["escrow"]
    assert instruction["data"] == bytes([12]) + (12_500_000).to_bytes(8, "little") + bytes([6])
    assert transaction_memos(client, 0) == ["lock:order-1"]


def test_lock_rejects_different_amount_for_existing_order(client: Any) -> None:
    first = client.post("/lock", json={"order_id": "amount-conflict", "amount_gel": 2})
    response = client.post(
        "/lock", json={"order_id": "amount-conflict", "amount_gel": 3}
    )

    assert first.status_code == 200
    assert response.status_code == 409
    assert client.rpc.sent_transactions == 1


def test_lock_rejects_different_delivery_deadline_for_existing_order(
    client: Any,
) -> None:
    first_deadline = datetime.now(UTC) + timedelta(days=1)
    second_deadline = first_deadline + timedelta(days=1)
    first = client.post(
        "/lock",
        json={
            "order_id": "deadline-conflict",
            "amount_gel": 2,
            "refund_at": first_deadline.isoformat(),
        },
    )
    retry = client.post(
        "/lock",
        json={
            "order_id": "deadline-conflict",
            "amount_gel": 2,
            "refund_at": first_deadline.isoformat(),
        },
    )
    response = client.post(
        "/lock",
        json={
            "order_id": "deadline-conflict",
            "amount_gel": 2,
            "refund_at": second_deadline.isoformat(),
        },
    )

    assert first.status_code == 200
    assert retry.status_code == 200
    assert retry.json()["signature"] == first.json()["signature"]
    assert response.status_code == 409
    assert client.rpc.sent_transactions == 1


@pytest.mark.parametrize("amount", [0, -1, 0.0000001])
def test_lock_rejects_invalid_amounts(client: Any, amount: float) -> None:
    response = client.post(
        "/lock", json={"order_id": "invalid-amount", "amount_gel": amount}
    )

    assert response.status_code == 422
    assert client.rpc.sent_transactions == 0


def test_release_uses_registered_merchant_account(client: Any) -> None:
    lock_response = client.post("/lock", json={"order_id": "order-2", "amount_gel": 1})
    first = client.post(
        "/release",
        json={
            "order_id": "order-2",
            "merchant_id": "shop_a",
        },
    )
    second = client.post(
        "/release",
        json={"order_id": "order-2", "merchant_id": "shop_a"},
    )

    assert lock_response.status_code == 200
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["signature"] == first.json()["signature"]
    assert client.rpc.sent_transactions == 2
    instruction = token_transfer(client, 1)
    assert instruction["accounts"][0] == client.registry["token_accounts"]["escrow"]
    expected_account = client.registry["merchants"]["shop_a"]["payout_token_account"]
    assert instruction["accounts"][2] == expected_account
    assert transaction_memos(client, 1) == ["release:order-2"]

    with main.db.connect(main.DB_PATH) as connection:
        row = connection.execute(
            "SELECT status, release_signature FROM payments WHERE order_id = ?",
            ("order-2",),
        ).fetchone()
    assert row["status"] == "RELEASED"
    assert row["release_signature"] == first.json()["signature"]


def test_release_rejects_extra_untrusted_payout_fields(client: Any) -> None:
    client.post("/lock", json={"order_id": "extra-payout", "amount_gel": 1})
    response = client.post(
        "/release",
        json={
            "order_id": "extra-payout",
            "merchant_id": "shop_a",
            "payout_token_account": str(Keypair().pubkey()),
        },
    )

    assert response.status_code == 422
    assert client.rpc.sent_transactions == 1


def test_release_unknown_merchant_returns_404(client: Any) -> None:
    client.post("/lock", json={"order_id": "unknown-merchant", "amount_gel": 1})
    response = client.post(
        "/release",
        json={"order_id": "unknown-merchant", "merchant_id": "unknown"},
    )

    assert response.status_code == 404
    assert client.rpc.sent_transactions == 1


def test_release_unknown_order_returns_404(client: Any) -> None:
    response = client.post(
        "/release",
        json={"order_id": "missing", "merchant_id": "shop_a"},
    )

    assert response.status_code == 404
    assert client.rpc.sent_transactions == 0


def test_release_rejects_client_supplied_account_and_uses_registry(client: Any) -> None:
    client.post("/lock", json={"order_id": "strict-recipient", "amount_gel": 1})
    untrusted_account = str(Keypair().pubkey())
    rejected = client.post(
        "/release",
        json={
            "order_id": "strict-recipient",
            "merchant_id": "shop_a",
            "payout_wallet": untrusted_account,
        },
    )
    assert rejected.status_code == 422

    response = client.post(
        "/release",
        json={"order_id": "strict-recipient", "merchant_id": "shop_a"},
    )

    assert response.status_code == 200
    assert client.rpc.sent_transactions == 2
    expected_account = client.registry["merchants"]["shop_a"]["payout_token_account"]
    assert token_transfer(client, 1)["accounts"][2] == expected_account
    assert untrusted_account not in token_transfer(client, 1)["accounts"]


def test_refund_transfers_once_and_is_idempotent(client: Any) -> None:
    lock_response = client.post("/lock", json={"order_id": "order-4", "amount_gel": 2})
    first = client.post("/refund", json={"order_id": "order-4"})
    second = client.post("/refund", json={"order_id": "order-4"})

    assert lock_response.status_code == 200
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["signature"] == first.json()["signature"]
    assert client.rpc.sent_transactions == 2
    instruction = token_transfer(client, 1)
    assert instruction["accounts"][0] == client.registry["token_accounts"]["escrow"]
    assert instruction["accounts"][2] == client.registry["token_accounts"]["user"]
    assert transaction_memos(client, 1) == ["refund:order-4"]


def test_refund_rejects_released_order_and_unknown_order(client: Any) -> None:
    missing = client.post("/refund", json={"order_id": "missing"})
    assert missing.status_code == 404

    client.post("/lock", json={"order_id": "released-order", "amount_gel": 2})
    release = client.post(
        "/release",
        json={"order_id": "released-order", "merchant_id": "shop_a"},
    )
    refund = client.post("/refund", json={"order_id": "released-order"})

    assert release.status_code == 200
    assert refund.status_code == 409
    assert client.rpc.sent_transactions == 2


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/lock", {"order_id": "auth-lock", "amount_gel": 1}),
        ("/release", {"order_id": "auth-release", "merchant_id": "shop_a"}),
        ("/refund", {"order_id": "auth-refund"}),
        ("/memo", {"hash": "auth-hash"}),
    ],
)
@pytest.mark.parametrize("token", [None, "wrong"])
def test_protected_posts_reject_missing_or_wrong_token(
    client: Any, path: str, payload: dict[str, Any], token: str | None
) -> None:
    client.headers.pop("X-Internal-Token")
    headers = {"X-Internal-Token": token} if token is not None else {}
    response = client.post(path, headers=headers, json=payload)

    assert response.status_code == 401
    assert client.rpc.sent_transactions == 0


def test_memo_writes_audit_prefix_on_chain(client: Any) -> None:
    response = client.post("/memo", json={"hash": "invoice-hash-123"})

    assert response.status_code == 200
    assert response.json()["signature"]
    assert client.rpc.sent_transactions == 1
    assert transaction_memos(client, 0) == ["audit:invoice-hash-123"]


def test_health_is_public_and_reports_ok(client: Any) -> None:
    client.headers.pop("X-Internal-Token")

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_lock_accepts_control_contract_metadata(client: Any) -> None:
    response = client.post(
        "/lock",
        json={
            "order_id": "control-contract-lock",
            "amount_gel": 1,
            "currency": "GEL",
            "payout_wallet": "registered-wallet",
        },
    )

    assert response.status_code == 200
    assert response.json()["escrow_ref"] == response.json()["signature"]


def test_control_secret_header_authorizes_lock_release_refund_and_memo(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", "control-test-token")
    client.headers.pop("X-Internal-Token")
    headers = {"X-Control-Secret": "control-test-token"}

    locked_release = client.post(
        "/lock",
        headers=headers,
        json={"order_id": "control-release", "amount_gel": 1},
    )
    released = client.post(
        "/release",
        headers=headers,
        json={"order_id": "control-release", "merchant_id": "shop_a"},
    )
    locked_refund = client.post(
        "/lock",
        headers=headers,
        json={"order_id": "control-refund", "amount_gel": 1},
    )
    refunded = client.post(
        "/refund",
        headers=headers,
        json={"order_id": "control-refund"},
    )
    memo = client.post(
        "/memo",
        headers=headers,
        json={"hash": "control-audit-hash"},
    )

    assert [
        locked_release.status_code,
        released.status_code,
        locked_refund.status_code,
        refunded.status_code,
        memo.status_code,
    ] == [200, 200, 200, 200, 200]


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.10"])
@pytest.mark.parametrize("secret", ["", "change-me", main.DEFAULT_PAYMENTS_SECRET])
def test_non_loopback_payments_rejects_default_or_missing_secret(
    monkeypatch: pytest.MonkeyPatch, host: str, secret: str
) -> None:
    monkeypatch.setenv("PAYMENTS_HOST", host)
    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", secret)
    monkeypatch.delenv("INTERNAL_TOKEN", raising=False)

    with pytest.raises(RuntimeError, match="non-default CONTROL_PAYMENTS_SECRET"):
        main.validate_payments_config()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "[::1]"])
def test_loopback_payments_allows_development_secret(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setenv("PAYMENTS_HOST", host)
    monkeypatch.delenv("CONTROL_PAYMENTS_SECRET", raising=False)
    monkeypatch.delenv("INTERNAL_TOKEN", raising=False)

    main.validate_payments_config()


def test_non_loopback_payments_accepts_custom_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PAYMENTS_HOST", "0.0.0.0")
    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", "custom-control-token")

    main.validate_payments_config()


def test_verify_returns_balance_delta_and_memo(client: Any) -> None:
    response = client.get("/verify/mock-signature")

    assert response.status_code == 200
    assert response.json()["confirmation_status"] == "confirmed"
    assert response.json()["token_balance_deltas"][0]["delta_raw"] == 3
    assert response.json()["recipient_token_account"] == "recipient-token-account"
    assert response.json()["memo_text"] == "audit:sample-hash"


def test_verify_missing_transaction_returns_502(client: Any) -> None:
    client.rpc.transaction_not_found = True

    response = client.get("/verify/missing-signature")

    assert response.status_code == 502


def test_auto_refund_worker_refunds_expired_locked_orders(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_id = "expired-lock"
    lock_response = client.post(
        "/lock", json={"order_id": order_id, "amount_gel": 2}
    )
    assert lock_response.status_code == 200
    with main.db.connect(main.DB_PATH) as connection:
        connection.execute(
            "UPDATE payments SET created_at = 0 WHERE order_id = ?",
            (order_id,),
        )
    monkeypatch.setenv("ESCROW_TIMEOUT_SEC", "0")

    original_sleep = asyncio.sleep

    async def skip_control_notification() -> None:
        return None

    monkeypatch.setattr(main, "notify_control_of_refunds", skip_control_notification)

    async def stop_after_one_iteration(delay: float) -> None:
        if delay == 15:
            raise asyncio.CancelledError
        await original_sleep(0)

    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one_iteration)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_refund_worker(client.app))

    payment = main.db.get_payment(order_id, main.DB_PATH)
    assert payment is not None
    assert payment["status"] == "REFUNDED"
    assert payment["refund_signature"]
    assert client.rpc.sent_transactions == 2
    refund_instruction = token_transfer(client, 1)
    assert refund_instruction["accounts"][0] == client.registry["token_accounts"]["escrow"]
    assert refund_instruction["accounts"][2] == client.registry["token_accounts"]["user"]
    assert transaction_memos(client, 1) == [f"refund:{order_id}"]


def test_auto_refund_worker_refunds_after_delivery_deadline(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_id = "delivery-deadline"
    deadline = datetime.now(UTC) - timedelta(seconds=1)
    response = client.post(
        "/lock",
        json={
            "order_id": order_id,
            "amount_gel": 2,
            "refund_at": deadline.isoformat(),
        },
    )
    assert response.status_code == 200
    monkeypatch.setenv("ESCROW_TIMEOUT_SEC", "999999")

    original_sleep = asyncio.sleep

    async def skip_control_notification() -> None:
        return None

    monkeypatch.setattr(main, "notify_control_of_refunds", skip_control_notification)

    async def stop_after_one_iteration(delay: float) -> None:
        if delay == 15:
            raise asyncio.CancelledError
        await original_sleep(0)

    monkeypatch.setattr(main.asyncio, "sleep", stop_after_one_iteration)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.auto_refund_worker(client.app))

    payment = main.db.get_payment(order_id, main.DB_PATH)
    assert payment is not None
    assert payment["status"] == "REFUNDED"
    assert payment["refund_reason"] == "delivery_deadline"
    assert payment["refund_signature"]


def test_refund_outbox_notifies_control_and_marks_success(client: Any, monkeypatch):
    order_id = "outbox-order"
    assert client.post(
        "/lock", json={"order_id": order_id, "amount_gel": 1}
    ).status_code == 200
    refunded = client.post(
        "/refund",
        json={"order_id": order_id, "reason": "delivery_mismatch"},
    )
    assert refunded.status_code == 200

    requests = []

    class ControlResponse:
        def raise_for_status(self) -> None:
            return None

    class ControlClient:
        def __init__(self, timeout: float) -> None:
            assert timeout == 5.0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *, json, headers):
            requests.append((url, json, headers))
            return ControlResponse()

    monkeypatch.setattr(main.httpx, "AsyncClient", ControlClient)
    monkeypatch.setenv("CONTROL_BASE_URL", "http://control.test/")
    asyncio.run(main.notify_control_of_refunds())

    payment = main.db.get_payment(order_id, main.DB_PATH)
    assert payment is not None
    assert payment["control_notified"] == 1
    assert requests[0][0] == "http://control.test/webhooks/payments/refunded"
    assert requests[0][1]["order_id"] == order_id
    assert requests[0][1]["signature"] == refunded.json()["signature"]
    assert requests[0][1]["reason"] == "delivery_mismatch"
    assert requests[0][1]["refunded_at"] == refunded.json()["refunded_at"]
    assert requests[0][2] == {"X-Internal-Token": "test-token"}


def test_retry_checks_previous_signature_before_new_blockhash(client: Any) -> None:
    client.rpc.expire_first_send = True

    response = client.post(
        "/lock", json={"order_id": "retry-order", "amount_gel": 1}
    )

    assert response.status_code == 200
    assert client.rpc.sent_transactions == 2
    first_send = client.rpc.rpc_methods.index("sendTransaction")
    second_blockhash = client.rpc.rpc_methods.index("getLatestBlockhash", first_send + 1)
    assert "getSignatureStatuses" in client.rpc.rpc_methods[first_send + 1 : second_blockhash]


def test_retry_does_not_duplicate_a_processed_transaction(client: Any) -> None:
    client.rpc.expire_first_send = True
    client.rpc.pending_first_send = True

    response = client.post(
        "/lock", json={"order_id": "pending-order", "amount_gel": 1}
    )

    assert response.status_code == 502
    assert client.rpc.sent_transactions == 1
