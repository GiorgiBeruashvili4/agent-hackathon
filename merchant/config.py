"""Merchant service configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class MerchantConfig:
    data_dir: Path
    control_base_url: str
    webhook_secret: str
    admin_secret: str = ""


def load_config() -> MerchantConfig:
    load_dotenv(PROJECT_ROOT / ".env")
    return MerchantConfig(
        data_dir=Path(__file__).resolve().parent / "data",
        control_base_url=os.getenv("CONTROL_BASE_URL", "http://127.0.0.1:8002").rstrip("/"),
        webhook_secret=os.getenv("TRUSTCART_WEBHOOK_SECRET", ""),
        admin_secret=os.getenv("MERCHANT_ADMIN_SECRET", "").strip(),
    )
