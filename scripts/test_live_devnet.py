import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def checked(response):
    response.raise_for_status()
    return response.json()


def print_transaction(label, result):
    print(f"{label} signature: {result['signature']}")
    print(f"{label} explorer_url: {result['explorer_url']}")


def main():
    load_dotenv(PROJECT_ROOT / ".env")
    with httpx.Client(
        base_url="http://127.0.0.1:8003",
        headers={"X-Internal-Token": os.getenv("INTERNAL_TOKEN", "change-me")},
        timeout=60,
    ) as client:
        try:
            response = client.get("/docs")
            response.raise_for_status()
        except (httpx.RequestError, httpx.HTTPStatusError):
            print(
                "Payments service is not responding at http://127.0.0.1:8003.\n"
                "Start it with: python -m uvicorn payments.main:app --port 8003 --reload",
                file=sys.stderr,
            )
            sys.exit(1)
        print("Payments service is online.")

        release_order_id = f"live-rel-{int(time.time())}"
        lock = checked(
            client.post(
                "/lock",
                json={"order_id": release_order_id, "amount_gel": 2.0},
            )
        )
        print_transaction("Lock", lock)

        verification = checked(client.get(f"/verify/{lock['signature']}"))
        print(
            "Verification: "
            f"status={verification.get('confirmation_status')}, "
            f"recipient={verification.get('recipient_token_account')}, "
            f"memo={verification.get('memo_text')}, "
            f"deltas={verification.get('token_balance_deltas')}"
        )

        release = checked(
            client.post(
                "/release",
                json={
                    "order_id": release_order_id,
                    "merchant_id": "shop_a",
                },
            )
        )
        print_transaction("Release", release)

        refund_order_id = f"live-ref-{int(time.time())}"
        refund_lock = checked(
            client.post(
                "/lock",
                json={"order_id": refund_order_id, "amount_gel": 1.5},
            )
        )
        print_transaction("Refund flow lock", refund_lock)
        refund = checked(
            client.post("/refund", json={"order_id": refund_order_id})
        )
        print_transaction("Refund", refund)


if __name__ == "__main__":
    main()
