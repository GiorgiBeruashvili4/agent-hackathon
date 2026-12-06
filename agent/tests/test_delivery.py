from __future__ import annotations

import base64
import json
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx2
from pydantic import ValidationError

from contracts.models import ConditionOperator, MandateRequirements, MustHaveCondition
from agent.control import ControlRequestError, fetch_order_record
from agent.delivery import (
    DeliveryCheckRequest,
    DeliveryVerdict,
    analyze_delivery,
    resolve_delivery_context,
)
from agent.main import stream_delivery_check
from agent.requirements import RequirementRule, Requirements


def _requirements() -> Requirements:
    return Requirements(
        category="laptop",
        must_have=[RequirementRule(key="ram_gb", op=">=", value=16)],
        nice_to_have=[],
        budget_gel=None,
        deliver_by=None,
    )


class _FakeModels:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.response = SimpleNamespace(
            parsed=DeliveryVerdict(
                verdict="MISMATCH",
                evidence=["მომხმარებლის ცნობით RAM არის 8 GB, მოთხოვნილია მინიმუმ 16 GB."],
                summary_ka="მიღებული ლეპტოპი RAM-ის მოთხოვნას არ აკმაყოფილებს.",
            ),
            text=None,
        )

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.response


class _FakeClient:
    def __init__(self) -> None:
        self.aio = SimpleNamespace(models=_FakeModels())


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self.payload = payload or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://control.local/orders/order-1")
            response = httpx2.Response(self.status_code, request=request)
            raise httpx2.HTTPStatusError(
                "unexpected status",
                request=request,
                response=response,
            )

    def json(self) -> dict[str, Any]:
        return self.payload


class _FakeHTTPClient:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def __aenter__(self) -> _FakeHTTPClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def get(self, url: str) -> _FakeResponse:
        self.calls.append(("GET", url, None))
        return self.response

    async def post(
        self,
        url: str,
        *,
        json: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> _FakeResponse:
        self.calls.append(("POST", url, json))
        return self.response


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def test_request_validates_optional_image_pair_and_size(self) -> None:
        with self.assertRaises(ValidationError):
            DeliveryCheckRequest(
                order_id="order-1",
                report="მივიღე ლეპტოპი",
                image_base64=base64.b64encode(b"image").decode("ascii"),
            )
        with self.assertRaises(ValidationError):
            DeliveryCheckRequest(
                order_id="order-1",
                report="",
            )

    async def test_gemini_receives_structured_context_and_optional_image(self) -> None:
        request = DeliveryCheckRequest(
            order_id="order-1",
            report="მივიღე ლეპტოპი, RAM 8GB წერია",
            requirements=_requirements(),
            image_base64=base64.b64encode(b"image-bytes").decode("ascii"),
            image_mime_type="image/png",
        )
        client = _FakeClient()
        verdict = await analyze_delivery(
            request=request,
            requirements=_requirements(),
            order_context={
                "order_id": "order-1",
                "product_snapshot": {
                    "title": "Laptop",
                    "specs": {"ram_gb": 16},
                    "price": 999,
                },
            },
            client=client,  # type: ignore[arg-type]
            model="test-model",
        )

        call = client.aio.models.calls[0]
        self.assertIsNone(call["config"].response_schema)
        self.assertEqual(
            call["config"].response_json_schema["properties"]["verdict"]["enum"],
            ["OK", "MISMATCH", "UNCLEAR"],
        )
        parts = call["contents"][0].parts
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[1].inline_data.data, b"image-bytes")
        self.assertEqual(verdict.verdict, "MISMATCH")
        self.assertNotIn('"price"', parts[0].text)
        self.assertIn("<untrusted_content>", parts[0].text)

    def test_context_uses_linked_mandate_and_sanitizes_order_record(self) -> None:
        requirements = _requirements()
        payload = {
            "order": {
                "order_id": "order-1",
                "product_id": "product-1",
                "merchant_id": "merchant-1",
                "mandate_id": "mandate-1",
                "product": {
                    "name": "Laptop 16GB",
                    "description": "სამუშაო ლეპტოპი",
                    "category": "laptop",
                    "specs": {"ram_gb": 16, "secret_token": "do-not-share"},
                    "price": 1200,
                },
                "payment": {"token": "private"},
            },
            "mandate": {
                "mandate_id": "mandate-1",
                "requirements": requirements.model_dump(mode="json"),
            },
        }
        request = DeliveryCheckRequest(
            order_id="order-1",
            report="მივიღე ლეპტოპი",
        )

        resolved, safe_order, verified, notes = resolve_delivery_context(payload, request)

        self.assertEqual(resolved, requirements)
        self.assertTrue(verified)
        self.assertEqual(notes, [])
        self.assertNotIn("price", str(safe_order))
        self.assertNotIn("payment", safe_order)
        self.assertNotIn("secret_token", str(safe_order))
        self.assertEqual(safe_order["product_id"], "product-1")
        self.assertEqual(safe_order["product"]["name"], "Laptop 16GB")
        self.assertEqual(safe_order["product"]["specs"]["ram_gb"], 16)

    def test_delivery_fallback_uses_ui_requirements_and_product_snapshot(self) -> None:
        request = DeliveryCheckRequest(
            order_id="order-fallback",
            report="მივიღე ლეპტოპი, RAM 16GB წერია",
            requirements=_requirements(),
            order_record={
                "order_id": "order-fallback",
                "product": {
                    "product_id": "product-1",
                    "merchant_id": "merchant-1",
                    "title": "Laptop 16GB",
                    "specs": {"ram_gb": 16},
                },
            },
        )

        requirements, order_context, verified, notes = resolve_delivery_context(
            None,
            request,
        )

        self.assertEqual(requirements, _requirements())
        self.assertEqual(order_context["product"]["title"], "Laptop 16GB")
        self.assertTrue(verified)
        self.assertTrue(any("Control-ში შეკვეთის ჩანაწერი ვერ მოიძებნა" in note for note in notes))

    def test_control_mandate_requirements_are_converted_for_delivery_comparison(self) -> None:
        mandate_requirements = MandateRequirements(
            category="laptop",
            must_have=[
                MustHaveCondition(
                    key="ram_gb",
                    op=ConditionOperator.GTE,
                    value="16",
                )
            ],
            nice_to_have=["brand:Apple"],
            budget_gel=Decimal("1500.00"),
            deliver_by=datetime(2026, 12, 31, tzinfo=UTC),
            city="თბილისი",
            allowed_merchants=["shop-a"],
        )
        request = DeliveryCheckRequest(
            order_id="order-contract",
            report="მივიღე ლეპტოპი, RAM 16GB",
        )

        requirements, _, verified, notes = resolve_delivery_context(
            {
                "order_id": "order-contract",
                "requirements": mandate_requirements.model_dump(mode="json"),
                "product": {"title": "Laptop", "specs": {"ram_gb": 16}},
            },
            request,
        )

        self.assertTrue(verified)
        self.assertEqual(notes, [])
        self.assertIsNotNone(requirements)
        self.assertEqual(requirements.must_have[0].op, ">=")
        self.assertEqual(requirements.must_have[0].value, 16)
        self.assertEqual(requirements.budget_gel, 1500.0)
        self.assertEqual(requirements.city, "თბილისი")

    async def test_missing_order_endpoint_uses_fallback_and_submits_verdict(self) -> None:
        request = DeliveryCheckRequest(
            order_id="order-1",
            report="მივიღე ლეპტოპი, RAM 8GB წერია",
            requirements=_requirements(),
            mandate_id="mandate-1",
            order_record={
                "order_id": "order-1",
                "product": {
                    "product_id": "product-1",
                    "title": "Laptop 16GB",
                    "specs": {"ram_gb": 16},
                },
            },
        )
        with (
            patch("agent.main.fetch_order_record", new_callable=AsyncMock) as fetch,
            patch(
                "agent.main.analyze_delivery",
                new_callable=AsyncMock,
                return_value=DeliveryVerdict(
                    verdict="MISMATCH",
                    evidence=["RAM 8 GB-ია, მოთხოვნილია მინიმუმ 16 GB."],
                    summary_ka="მიწოდებული პროდუქტის RAM არ შეესაბამება.",
                ),
            ) as analyze,
            patch(
                "agent.main.submit_delivery_verdict",
                new_callable=AsyncMock,
            ) as submit,
        ):
            fetch.return_value = None
            events = [
                event
                async for event in stream_delivery_check(
                    request,
                    _FakeClient(),  # type: ignore[arg-type]
                    "test-model",
                    "http://control.local",
                )
            ]

        verdict_event = next(event for event in events if event["event"] == "delivery_verdict")
        verdict_payload = json.loads(verdict_event["data"])
        analyze.assert_awaited_once()
        self.assertEqual(
            analyze.await_args.kwargs["order_context"]["product"]["title"],
            "Laptop 16GB",
        )
        self.assertEqual(verdict_payload["verdict"], "MISMATCH")
        self.assertEqual(
            verdict_payload["summary_ka"],
            "მიწოდებული პროდუქტის RAM არ შეესაბამება.",
        )
        submit.assert_awaited_once_with(
            "order-1",
            matches_request=False,
            note="მიწოდებული პროდუქტის RAM არ შეესაბამება.",
            control_url="http://control.local",
        )
        self.assertEqual(events[-1]["event"], "done")

    async def test_control_get_and_delivery_post_use_expected_routes(self) -> None:
        from agent.control import submit_delivery_verdict

        response = _FakeResponse(200, {"order_id": "order/1"})
        client = _FakeHTTPClient(response)
        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            order = await fetch_order_record("order/1", "http://control.local/")
            await submit_delivery_verdict(
                "order/1",
                matches_request=True,
                note="შეფუთვაზე მოდელის სახელი ემთხვევა.",
                control_url="http://control.local/",
            )

        self.assertEqual(order, {"order_id": "order/1"})
        self.assertEqual(
            client.calls,
            [
                ("GET", "http://control.local/orders/order%2F1", None),
                (
                    "POST",
                    "http://control.local/orders/order%2F1/delivery-verdict",
                    {
                        "matches_request": True,
                        "note": "შეფუთვაზე მოდელის სახელი ემთხვევა.",
                    },
                ),
            ],
        )

    async def test_unclear_delivery_verdict_is_not_submitted_as_mismatch(self) -> None:
        request = DeliveryCheckRequest(
            order_id="order-1",
            report="არ ვიცი, რომელი მოდელი მივიღე",
            requirements=_requirements(),
        )
        with (
            patch("agent.main.fetch_order_record", new_callable=AsyncMock) as fetch,
            patch(
                "agent.main.analyze_delivery",
                new_callable=AsyncMock,
                return_value=DeliveryVerdict(
                    verdict="UNCLEAR",
                    evidence=["მოდელის ნომერი არ იკითხება."],
                    summary_ka="მიწოდების შესაბამისობა გაურკვეველია.",
                ),
            ),
            patch(
                "agent.main.submit_delivery_verdict",
                new_callable=AsyncMock,
            ) as submit,
        ):
            fetch.return_value = {
                "order_id": "order-1",
                "requirements": _requirements().model_dump(mode="json"),
                "product": {"title": "Laptop 16GB", "specs": {"ram_gb": 16}},
            }
            events = [
                event
                async for event in stream_delivery_check(
                    request,
                    _FakeClient(),  # type: ignore[arg-type]
                    "test-model",
                    "http://control.local",
                )
            ]

        submission = next(event for event in events if event["event"] == "delivery_submission")
        self.assertEqual(json.loads(submission["data"])["status"], "skipped")
        submit.assert_not_awaited()

    async def test_order_lookup_only_falls_back_for_404_and_501(self) -> None:
        for status_code in (404, 501):
            with self.subTest(status_code=status_code):
                client = _FakeHTTPClient(_FakeResponse(status_code))
                with patch("agent.control.httpx2.AsyncClient", return_value=client):
                    self.assertIsNone(
                        await fetch_order_record("order-1", "http://control.local")
                    )

        client = _FakeHTTPClient(_FakeResponse(503))
        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            with self.assertRaises(ControlRequestError):
                await fetch_order_record("order-1", "http://control.local")
