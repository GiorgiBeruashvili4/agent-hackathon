"""Run the in-scope TrustCart merchant and control services together."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv


async def main() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    merchant = uvicorn.Server(
        uvicorn.Config(
            "merchant.app:app",
            host=os.getenv("MERCHANT_HOST", "127.0.0.1"),
            port=int(os.getenv("MERCHANT_PORT", "8001")),
            log_level="info",
        )
    )
    control = uvicorn.Server(
        uvicorn.Config(
            "control.app:app",
            host=os.getenv("CONTROL_HOST", "127.0.0.1"),
            port=int(os.getenv("CONTROL_PORT", "8002")),
            log_level="info",
        )
    )
    await asyncio.gather(merchant.serve(), control.serve())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
