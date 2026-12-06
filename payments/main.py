import asyncio
import hmac
import ipaddress
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from payments import db
from payments.solana_client import SolanaClient, SolanaRPCError


logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = PROJECT_ROOT / "registry.json"
DB_PATH = db.DB_PATH
DECIMALS_DEFAULT = 6
DEFAULT_PAYMENTS_SECRET = "trustcart-local-dev-payments-secret-change-before-deploy"


class LockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=128)
    amount_gel: float = Field(gt=0, allow_inf_nan=False)
    currency: Literal["GEL"] = "GEL"
    payout_wallet: str | None = None
    refund_at: AwareDatetime | None = None


class ReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=128)
    merchant_id: str = Field(min_length=1, max_length=128)


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="buyer_requested", min_length=1, max_length=500)


class MemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hash: str | None = Field(default=None, min_length=1, max_length=512)
    event_id: UUID | None = None
    entry_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_memo_reference(self) -> "MemoRequest":
        legacy_payload = self.hash is not None
        control_payload = self.event_id is not None and self.entry_hash is not None
        partial_control_payload = (self.event_id is None) != (self.entry_hash is None)
        if partial_control_payload or legacy_payload == control_payload:
            raise ValueError(
                "Provide either hash or both event_id and entry_hash."
            )
        return self

    @property
    def memo_hash(self) -> str:
        if self.entry_hash is not None:
            return self.entry_hash
        if self.hash is not None:
            return self.hash
        raise ValueError("Memo request has no audit hash.")


def _shared_secret() -> str:
    return (
        os.getenv("CONTROL_PAYMENTS_SECRET", "").strip()
        or os.getenv("INTERNAL_TOKEN", "").strip()
        or DEFAULT_PAYMENTS_SECRET
    )


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().casefold().rstrip(".")
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_payments_config() -> None:
    host = os.getenv("PAYMENTS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    secret = _shared_secret()
    insecure_secret = (
        secret in {
            DEFAULT_PAYMENTS_SECRET,
            "change-me",
        }
        or secret.lower().startswith(
            ("replace_", "replace-", "your_", "your-", "placeholder")
        )
    )
    if not _is_loopback_host(host) and insecure_secret:
        raise RuntimeError(
            "Set a non-default CONTROL_PAYMENTS_SECRET when PAYMENTS_HOST is not loopback."
        )


def require_internal_token(
    x_control_secret: Annotated[
        str | None, Header(alias="X-Control-Secret")
    ] = None,
    x_internal_token: Annotated[
        str | None, Header(alias="X-Internal-Token")
    ] = None,
) -> None:
    provided = (
        x_control_secret
        if x_control_secret is not None
        else x_internal_token
    )
    if provided is None or not hmac.compare_digest(provided, _shared_secret()):
        raise HTTPException(status_code=401, detail="Invalid internal token")


def read_registry() -> dict[str, Any]:
    try:
        return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Payment registry is unavailable") from exc


def amount_to_raw(amount_gel: float, decimals: int) -> int:
    try:
        amount = Decimal(str(amount_gel))
        scale = Decimal(10) ** decimals
        scaled = amount * scale
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid GEL amount") from exc
    if scaled != scaled.to_integral_value() or scaled <= 0:
        raise HTTPException(
            status_code=422,
            detail=f"Amount must be positive and have at most {decimals} decimals",
        )
    raw_amount = int(scaled)
    if raw_amount >= 2**64:
        raise HTTPException(status_code=422, detail="Amount exceeds token limits")
    return raw_amount


def transaction_result(signature: str) -> dict[str, str]:
    return {
        "status": "ok",
        "signature": signature,
        "explorer_url": f"https://explorer.solana.com/tx/{signature}?cluster=devnet",
    }


def lock_transaction_result(signature: str) -> dict[str, str]:
    return {
        **transaction_result(signature),
        "escrow_ref": signature,
    }


async def execute_transfer(
    application: FastAPI,
    source_name: str,
    destination: str,
    amount_raw: int,
    memo: str,
) -> dict[str, str]:
    registry = read_registry()
    token_accounts = registry.get("token_accounts", {})
    source = token_accounts.get(source_name)
    mint = registry.get("tgel_mint")
    if not source or not destination or not mint:
        raise HTTPException(status_code=500, detail="Token account registry is incomplete")
    try:
        return await application.state.solana.transfer_checked(
            source=source,
            destination=destination,
            mint=mint,
            owner_name=source_name,
            amount_raw=amount_raw,
            decimals=int(registry.get("decimals", DECIMALS_DEFAULT)),
            memo=memo,
        )
    except SolanaRPCError as exc:
        logger.exception("Solana transfer failed for memo %s", memo)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_payments_config()
    db.init_db(DB_PATH)
    app.state.solana = SolanaClient()
    worker = asyncio.create_task(auto_refund_worker(app))
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


app = FastAPI(title="TrustCart Payments", lifespan=lifespan)
internal_auth = [Depends(require_internal_token)]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/lock", dependencies=internal_auth)
async def lock_funds(body: LockRequest, request: Request) -> dict[str, str]:
    registry = read_registry()
    decimals = int(registry.get("decimals", DECIMALS_DEFAULT))
    amount_raw = amount_to_raw(body.amount_gel, decimals)
    requested_refund_at = (
        body.refund_at.timestamp() if body.refund_at is not None else None
    )

    existing = db.get_payment(body.order_id, DB_PATH)
    if existing is not None:
        if existing["status"] in {"LOCKED", "RELEASING", "REFUNDING", "RELEASED", "REFUNDED"}:
            existing_refund_at = existing.get("refund_at")
            same_refund_at = (
                existing_refund_at is None and requested_refund_at is None
            ) or (
                existing_refund_at is not None
                and requested_refund_at is not None
                and abs(existing_refund_at - requested_refund_at) < 0.000001
            )
            if existing["amount_raw"] != amount_raw or not same_refund_at:
                raise HTTPException(
                    status_code=409,
                    detail="Order was already locked with different payment terms",
                )
            if existing["lock_signature"]:
                return lock_transaction_result(existing["lock_signature"])
        raise HTTPException(status_code=409, detail="Order lock is already being processed")

    if not db.create_payment(
        body.order_id,
        amount_raw,
        time.time(),
        DB_PATH,
        refund_at=requested_refund_at,
    ):
        raise HTTPException(status_code=409, detail="Order lock is already being processed")

    destination = registry.get("token_accounts", {}).get("escrow")
    try:
        result = await execute_transfer(
            request.app, "user", destination, amount_raw, f"lock:{body.order_id}"
        )
    except HTTPException:
        raise
    db.set_lock_signature(body.order_id, result["signature"], DB_PATH)
    return lock_transaction_result(result["signature"])


@app.post("/release", dependencies=internal_auth)
async def release_funds(body: ReleaseRequest, request: Request) -> dict[str, str]:
    payment = db.get_payment(body.order_id, DB_PATH)
    if payment is None:
        raise HTTPException(status_code=404, detail="Order is not locked")
    if payment["status"] == "RELEASED" and payment["release_signature"]:
        return transaction_result(payment["release_signature"])
    if payment["status"] != "LOCKED":
        raise HTTPException(status_code=409, detail="Order cannot be released")

    registry = read_registry()
    merchant = registry.get("merchants", {}).get(body.merchant_id)
    destination = merchant.get("payout_token_account") if merchant else None
    if not destination:
        raise HTTPException(status_code=404, detail="Merchant is not registered")
    if not db.claim_transition(body.order_id, "RELEASING", DB_PATH):
        raise HTTPException(status_code=409, detail="Order transition already in progress")

    try:
        result = await execute_transfer(
            request.app,
            "escrow",
            destination,
            payment["amount_raw"],
            f"release:{body.order_id}",
        )
    except HTTPException:
        db.restore_locked(body.order_id, "RELEASING", DB_PATH)
        raise
    db.finish_transition(
        body.order_id, "RELEASING", result["signature"], DB_PATH
    )
    return result


@app.post("/refund", dependencies=internal_auth)
async def refund_funds(body: RefundRequest, request: Request) -> dict[str, str]:
    return await refund_order(body.order_id, request.app, body.reason)


async def refund_order(
    order_id: str,
    application: FastAPI,
    reason: str = "escrow_timeout",
) -> dict[str, str]:
    payment = db.get_payment(order_id, DB_PATH)
    if payment is None:
        raise HTTPException(status_code=404, detail="Order is not locked")
    if payment["status"] == "REFUNDED" and payment["refund_signature"]:
        return {
            **transaction_result(payment["refund_signature"]),
            "reason": payment.get("refund_reason") or reason,
            "refunded_at": datetime.fromtimestamp(
                payment.get("refunded_at") or time.time(), tz=UTC
            ).isoformat(),
        }
    if payment["status"] != "LOCKED":
        raise HTTPException(status_code=409, detail="Order cannot be refunded")
    if not db.claim_transition(order_id, "REFUNDING", DB_PATH):
        raise HTTPException(status_code=409, detail="Order transition already in progress")

    registry = read_registry()
    destination = registry.get("token_accounts", {}).get("user")
    try:
        result = await execute_transfer(
            application,
            "escrow",
            destination,
            payment["amount_raw"],
            f"refund:{order_id}",
        )
    except HTTPException:
        db.restore_locked(order_id, "REFUNDING", DB_PATH)
        raise
    db.finish_transition(
        order_id,
        "REFUNDING",
        result["signature"],
        DB_PATH,
        reason=reason,
    )
    payment = db.get_payment(order_id, DB_PATH)
    if payment is None or payment.get("refunded_at") is None:
        raise HTTPException(
            status_code=500,
            detail="Refund completed but its confirmation could not be loaded.",
        )
    return {
        **result,
        "reason": payment.get("refund_reason") or reason,
        "refunded_at": datetime.fromtimestamp(
            payment["refunded_at"], tz=UTC
        ).isoformat(),
    }


@app.post("/memo", dependencies=internal_auth)
async def write_audit_memo(body: MemoRequest, request: Request) -> dict[str, str]:
    try:
        return await request.app.state.solana.write_memo(f"audit:{body.memo_hash}")
    except SolanaRPCError as exc:
        logger.exception("Solana audit memo transaction failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/verify/{signature}")
async def verify_transaction(signature: str, request: Request) -> dict[str, Any]:
    try:
        return await request.app.state.solana.verify_transaction(signature)
    except SolanaRPCError as exc:
        logger.exception("Solana transaction verification failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


async def auto_refund_worker(application: FastAPI) -> None:
    timeout_seconds = int(os.getenv("ESCROW_TIMEOUT_SEC", "120"))
    while True:
        now = time.time()
        for payment in db.list_expired_locks(now, timeout_seconds, DB_PATH):
            reason = (
                "delivery_deadline"
                if payment.get("refund_at") is not None
                else "escrow_timeout"
            )
            try:
                await refund_order(
                    payment["order_id"],
                    application,
                    reason,
                )
            except HTTPException as exc:
                logger.error(
                    "Automatic refund failed for order %s: %s",
                    payment["order_id"],
                    exc.detail,
                )
            except Exception:
                logger.exception(
                    "Unexpected automatic refund failure for order %s",
                    payment["order_id"],
                )
        await notify_control_of_refunds()
        await asyncio.sleep(15)


async def notify_control_of_refunds() -> None:
    control_url = os.getenv("CONTROL_BASE_URL", "http://127.0.0.1:8002").rstrip("/")
    secret = _shared_secret()
    for payment in db.list_unnotified_refunds(DB_PATH):
        refunded_at = payment.get("refunded_at")
        payload = {
            "order_id": payment["order_id"],
            "signature": payment["refund_signature"],
            "explorer_url": transaction_result(payment["refund_signature"])[
                "explorer_url"
            ],
            "reason": payment.get("refund_reason") or "escrow_timeout",
            "refunded_at": datetime.fromtimestamp(
                refunded_at or time.time(), tz=UTC
            ).isoformat(),
        }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(
                    f"{control_url}/webhooks/payments/refunded",
                    json=payload,
                    headers={"X-Internal-Token": secret},
                )
                response.raise_for_status()
        except httpx.HTTPError:
            logger.exception(
                "Control refund reconciliation failed for order %s",
                payment["order_id"],
            )
        else:
            db.mark_control_notified(payment["order_id"], DB_PATH)
