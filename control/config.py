"""Control-service configuration loaded from environment and local .env."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_APPROVAL_SECRET = "trustcart-local-dev-approval-secret-change-before-deploy"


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


@dataclass(frozen=True)
class ControlConfig:
    db_path: Path
    registry_path: Path
    merchant_base_url: str
    payments_base_url: str
    payments_secret: str
    webhook_secret: str
    approval_secret: str
    audit_memo_every: int


def load_config() -> ControlConfig:
    load_dotenv(PROJECT_ROOT / ".env")
    control_host = os.getenv("CONTROL_HOST", "").strip() or "127.0.0.1"
    approval_secret = (
        os.getenv("CONTROL_APPROVAL_SECRET", "").strip()
        or DEFAULT_APPROVAL_SECRET
    )
    if (
        not _is_loopback_host(control_host)
        and approval_secret == DEFAULT_APPROVAL_SECRET
    ):
        raise ValueError(
            "Set a non-default CONTROL_APPROVAL_SECRET when CONTROL_HOST is not loopback."
        )

    def resolve_path(name: str, default: str) -> Path:
        path = Path(os.getenv(name, default)).expanduser()
        return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    try:
        memo_every = int(os.getenv("AUDIT_MEMO_EVERY", "10"))
    except ValueError:
        raise ValueError("AUDIT_MEMO_EVERY must be a positive integer.") from None
    if memo_every < 1:
        raise ValueError("AUDIT_MEMO_EVERY must be a positive integer.")

    return ControlConfig(
        db_path=resolve_path("TRUSTCART_DB_PATH", "data/trustcart.db"),
        registry_path=resolve_path(
            "MERCHANT_REGISTRY_PATH", "merchant/data/registry.json"
        ),
        merchant_base_url=os.getenv(
            "MERCHANT_BASE_URL", "http://127.0.0.1:8001"
        ).rstrip("/"),
        payments_base_url=os.getenv(
            "PAYMENTS_BASE_URL", "http://127.0.0.1:8003"
        ).rstrip("/"),
        payments_secret=(
<<<<<<< HEAD
            os.getenv("INTERNAL_TOKEN", "").strip()
            or os.getenv("CONTROL_PAYMENTS_SECRET", "").strip()
=======
            os.getenv("CONTROL_PAYMENTS_SECRET", "").strip()
            or os.getenv("INTERNAL_TOKEN", "").strip()
>>>>>>> origin/main
        ),
        webhook_secret=os.getenv("TRUSTCART_WEBHOOK_SECRET", ""),
        approval_secret=approval_secret,
        audit_memo_every=memo_every,
    )
