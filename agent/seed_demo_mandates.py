"""Register signed, local-only mandate fixtures for the web demo."""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
from nacl.signing import SigningKey

from contracts.models import ConditionOperator, Mandate, MustHaveCondition
from contracts.signatures import verify_ed25519

DEMO_MANDATE_IDS = (
    UUID("11111111-1111-4111-8111-111111111111"),
    UUID("22222222-2222-4222-8222-222222222223"),
    UUID("33333333-3333-4333-8333-333333333333"),
)
DEMO_POLICY_DENIAL_MANDATE_ID = DEMO_MANDATE_IDS[1]
DEMO_MERCHANTS = ("shop_a", "shop_b", "shop_c")
DEMO_BUDGET_GEL = Decimal("3000.00")
DEMO_POLICY_DENIAL_BUDGET_GEL = Decimal("50.00")


def build_demo_mandate(mandate_id: UUID) -> Mandate:
    now = datetime.now(UTC)
    signing_key = SigningKey.generate()
    public_key = base64.b64encode(signing_key.verify_key.encode()).decode("ascii")
    unsigned = Mandate(
        mandate_id=mandate_id,
        user_id="trustcart-demo-user",
        category="laptop",
        must_have=[
            MustHaveCondition(
                key="ram_gb",
                op=ConditionOperator.GTE,
                value=16,
            )
        ],
        nice_to_have=["storage_gb >= 512", "condition == new"],
        budget_gel=(
            DEMO_POLICY_DENIAL_BUDGET_GEL
            if mandate_id == DEMO_POLICY_DENIAL_MANDATE_ID
            else DEMO_BUDGET_GEL
        ),
        deliver_by=now + timedelta(days=14),
        city="Tbilisi",
        allowed_merchants=list(DEMO_MERCHANTS),
        expires_at=now + timedelta(days=30),
        user_public_key=public_key,
        user_signature=base64.b64encode(bytes(64)).decode("ascii"),
    )
    signature = base64.b64encode(
        signing_key.sign(unsigned.signing_payload()).signature
    ).decode("ascii")
    mandate = Mandate.model_validate(
        {**unsigned.model_dump(mode="python"), "user_signature": signature}
    )
    if not verify_ed25519(
        mandate.user_public_key,
        mandate.signing_payload(),
        mandate.user_signature,
    ):
        raise RuntimeError("Generated demo mandate signature did not verify.")
    return mandate


async def _registered_mandate_ids(client: httpx.AsyncClient) -> set[str]:
    response = await client.get("/audit?limit=1000")
    if not response.is_success:
        raise RuntimeError(f"Control audit lookup failed ({response.status_code}).")
    payload = response.json()
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise RuntimeError("Control audit response has an invalid format.")
    registered: set[str] = set()
    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "mandate.accepted":
            continue
        details = event.get("payload")
        if isinstance(details, dict) and isinstance(details.get("mandate_id"), str):
            registered.add(details["mandate_id"])
    return registered


async def register_demo_mandates(control_url: str) -> None:
    async with httpx.AsyncClient(base_url=control_url, timeout=10.0) as client:
        registered = await _registered_mandate_ids(client)
        for mandate_id in DEMO_MANDATE_IDS:
            mandate_id_text = str(mandate_id)
            if mandate_id_text in registered:
                print(f"Already registered: {mandate_id_text}")
                continue

            mandate = build_demo_mandate(mandate_id)
            response = await client.post(
                "/mandates",
                json=mandate.model_dump(mode="json"),
            )
            if response.status_code == 201:
                result = response.json()
                if result.get("mandate_id") != mandate_id_text:
                    raise RuntimeError("Control returned a different mandate ID.")
                print(f"Registered: {mandate_id_text}")
                registered.add(mandate_id_text)
                continue
            if response.status_code == 409:
                registered = await _registered_mandate_ids(client)
                if mandate_id_text in registered:
                    print(f"Already registered: {mandate_id_text}")
                    continue
            detail = response.text[:300]
            raise RuntimeError(
                f"Control mandate registration failed ({response.status_code}): {detail}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--control-url",
        default=os.getenv("CONTROL_URL", "http://127.0.0.1:8002"),
        help="Control service base URL (default: CONTROL_URL or localhost:8002)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and validate the signed mandates without registering them",
    )
    args = parser.parse_args()
    if args.dry_run:
        for mandate_id in DEMO_MANDATE_IDS:
            mandate = build_demo_mandate(mandate_id)
            print(
                f"Valid signed mandate: {mandate.mandate_id} "
                f"({mandate.budget_gel} GEL, {mandate.city}, "
                f"{len(mandate.allowed_merchants)} merchants)"
            )
        return
    asyncio.run(register_demo_mandates(args.control_url.rstrip("/")))


if __name__ == "__main__":
    main()
