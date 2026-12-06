from __future__ import annotations

import unittest
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from unittest.mock import AsyncMock, patch

import httpx2

from contracts.models import (
    ApprovalDecision,
    DecisionKind,
    GuardDecision,
    Order,
    PurchaseRequest,
    PurchaseResponse,
)
from contracts.order_state import OrderState
from agent.control import (
    ControlRequestError,
    ControlPurchaseResult,
    has_explicit_purchase_intent,
    submit_delivery_verdict,
    submit_approval_decision,
    submit_purchase_request,
)
from agent.main import _handle_purchase_request
from agent.requirements import Requirements
from agent.comparison import candidate_from_records

MANDATE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
QUOTE_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _purchase_request() -> PurchaseRequest:
    return PurchaseRequest(
        mandate_id=MANDATE_ID,
        product_id="p-1",
        merchant_id="m-1",
        quote_id=QUOTE_ID,
    )


class _FakeResponse:
    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload or {
            "purchase_request_id": "pr-1",
            "approval": {"id": "a-1", "status": "pending"},
        }
        self.content = b"response"

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _FakeHTTPClient:
    def __init__(self, response: _FakeResponse | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.headers: list[dict[str, str] | None] = []
        self.response = response or _FakeResponse()

    async def __aenter__(self) -> _FakeHTTPClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def post(
        self,
        url: str,
        *,
        json: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> _FakeResponse:
        self.calls.append((url, json))
        self.headers.append(headers)
        return self.response


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_approval_proxy_is_loopback_only(self) -> None:
        import agent.main as agent_main

        payload = {
            "order_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            "decision": "approve",
        }
        with (
            patch.dict("os.environ", {"CONTROL_APPROVAL_SECRET": "server-secret"}),
            patch.object(
                agent_main,
                "submit_approval_decision",
                new_callable=AsyncMock,
            ) as submit,
        ):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=agent_main.app),
                base_url="http://agent.test",
            ) as local_client:
                local_response = await local_client.post(
                    "/approvals",
                    json=payload,
                    headers={"Origin": "http://127.0.0.1:5173"},
                )
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(
                    app=agent_main.app,
                    client=("198.51.100.20", 50000),
                ),
                base_url="http://agent.test",
            ) as remote_client:
                remote_response = await remote_client.post(
                    "/approvals",
                    json=payload,
                    headers={"Origin": "http://127.0.0.1:5173"},
                )

        self.assertEqual(local_response.status_code, 200)
        self.assertEqual(remote_response.status_code, 403)
        submit.assert_awaited_once()

    async def test_approval_decision_uses_server_side_control_secret(self) -> None:
        client = _FakeHTTPClient()
        approval = ApprovalDecision(
            order_id=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
            decision="approve",
        )
        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            await submit_approval_decision(
                approval,
                "http://control.local/",
                "server-only-secret",
            )

        self.assertEqual(
            client.calls[0],
            (
                "http://control.local/approvals",
                {
                    "order_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                    "decision": "approve",
                },
            ),
        )
        self.assertEqual(
            client.headers[0],
            {"X-Approval-Secret": "server-only-secret"},
        )

    async def test_delivery_verdict_uses_server_side_webhook_secret(self) -> None:
        client = _FakeHTTPClient()
        with (
            patch("agent.control.httpx2.AsyncClient", return_value=client),
            patch.dict("os.environ", {"TRUSTCART_WEBHOOK_SECRET": "server-secret"}),
        ):
            await submit_delivery_verdict(
                order_id="order-1",
                matches_request=False,
                note="Mismatch",
                control_url="https://control.example/",
            )

        self.assertEqual(
            client.calls[0],
            (
                "https://control.example/orders/order-1/delivery-verdict",
                {"matches_request": False, "note": "Mismatch"},
            ),
        )
        self.assertEqual(
            client.headers[0],
            {"X-TrustCart-Webhook-Secret": "server-secret"},
        )

    async def test_control_request_posts_contract_identifiers_without_price_or_wallet(self) -> None:
        client = _FakeHTTPClient()
        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            result = await submit_purchase_request(
                purchase=_purchase_request(),
                control_url="http://control.local/",
            )

        self.assertEqual(client.calls[0][0], "http://control.local/purchase-requests")
        request_payload = client.calls[0][1]
        self.assertEqual(
            set(request_payload),
            {
                "request_id",
                "mandate_id",
                "merchant_id",
                "product_id",
                "quote_id",
                "requested_at",
            },
        )
        self.assertEqual(request_payload["mandate_id"], str(MANDATE_ID))
        self.assertEqual(request_payload["quote_id"], str(QUOTE_ID))
        self.assertNotIn("price", request_payload)
        self.assertNotIn("wallet", request_payload)
        self.assertEqual(result.status, "pending_approval")
        self.assertEqual(result.request_id, "pr-1")
        self.assertEqual(result.approval_id, "a-1")

    async def test_purchase_response_parses_canonical_contract_models(self) -> None:
        order_id = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
        now = datetime.now(UTC)
        decision = GuardDecision(
            decision=DecisionKind.ALLOW,
            reason="All mandate rules passed.",
            rule_breakdown=[],
            order_id=order_id,
        )
        order = Order(
            order_id=order_id,
            mandate_id=MANDATE_ID,
            merchant_id="m-1",
            product_id="p-1",
            quote_id=QUOTE_ID,
            price_gel=Decimal("999.00"),
            state=OrderState.APPROVED,
            guard_decision=decision,
            created_at=now,
            updated_at=now,
        )
        response = _FakeResponse(
            PurchaseResponse(decision=decision, order=order).model_dump(mode="json")
        )
        client = _FakeHTTPClient(response=response)

        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            result = await submit_purchase_request(
                purchase=_purchase_request(),
                control_url="http://control.local",
            )

        self.assertEqual(result.status, "approved")
        self.assertEqual(result.order_id, str(order_id))
        self.assertEqual(result.approval_id, str(order_id))

    async def test_purchase_http_error_preserves_control_detail(self) -> None:
        request = httpx2.Request(
            "POST",
            "http://control.local/purchase-requests",
        )
        response = httpx2.Response(
            404,
            json={"detail": "Mandate not found."},
            request=request,
        )
        client = _FakeHTTPClient(response=response)  # type: ignore[arg-type]

        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            with self.assertRaises(ControlRequestError) as raised:
                await submit_purchase_request(
                    purchase=_purchase_request(),
                    control_url="http://control.local",
                )

        self.assertIn("HTTP 404", str(raised.exception))
        self.assertIn("Mandate not found.", str(raised.exception))

    def test_purchase_requires_explicit_user_intent(self) -> None:
        self.assertTrue(has_explicit_purchase_intent("მინდა ამ ლეპტოპის შეძენა"))
        self.assertTrue(has_explicit_purchase_intent("მინდა ლეპტოპის ყიდვა"))
        self.assertTrue(has_explicit_purchase_intent("Buy this laptop"))
        self.assertFalse(has_explicit_purchase_intent("Show me this laptop"))
        self.assertFalse(has_explicit_purchase_intent("I don't want to buy this laptop"))
        self.assertFalse(has_explicit_purchase_intent("არ მინდა ლეპტოპის შეძენა"))

    async def test_purchase_requires_a_registered_mandate_id(self) -> None:
        with patch("agent.main.submit_purchase_request", new_callable=AsyncMock) as submit:
            result, submitted, blocked = await _handle_purchase_request(
                arguments={
                    "product_id": "p-1",
                    "merchant_id": "m-1",
                    "quote_id": str(QUOTE_ID),
                },
                user_message="მინდა პროდუქტის შეძენა",
                control_url="http://control.local",
                quotes={str(QUOTE_ID): ("p-1", "m-1")},
                candidates=[],
                requirements=Requirements(
                    category="phone",
                    must_have=[],
                    nice_to_have=[],
                    budget_gel=None,
                    deliver_by=None,
                ),
                purchase_blocked=False,
                reasoning_notes=[],
            )

        self.assertIn("error", result)
        self.assertIsNone(submitted)
        self.assertTrue(blocked)
        submit.assert_not_awaited()

    async def test_purchase_is_rejected_without_a_compared_candidate(self) -> None:
        result, submitted, blocked = await _handle_purchase_request(
            arguments={
                "product_id": "p-1",
                "merchant_id": "m-1",
                "quote_id": str(QUOTE_ID),
            },
            mandate_id=MANDATE_ID,
            user_message="მინდა პროდუქტის შეძენა",
            control_url="http://control.local",
            quotes={str(QUOTE_ID): ("p-1", "m-1")},
            candidates=[],
            requirements=Requirements(
                category="phone",
                must_have=[],
                nice_to_have=[],
                budget_gel=None,
                deliver_by=None,
            ),
            purchase_blocked=False,
            reasoning_notes=[],
        )

        self.assertIn("error", result)
        self.assertIsNone(submitted)
        self.assertFalse(blocked)

    async def test_out_of_stock_candidate_cannot_be_submitted(self) -> None:
        candidate = candidate_from_records(
            {
                "product_id": "p-1",
                "merchant_id": "m-1",
                "title": "Phone",
                "stock_status": "OUT_OF_STOCK",
            }
        )
        with patch("agent.main.submit_purchase_request", new_callable=AsyncMock) as submit:
            result, submitted, blocked = await _handle_purchase_request(
                arguments={
                    "product_id": "p-1",
                    "merchant_id": "m-1",
                    "quote_id": str(QUOTE_ID),
                },
                mandate_id=MANDATE_ID,
                user_message="მინდა პროდუქტის შეძენა",
                control_url="http://control.local",
                quotes={str(QUOTE_ID): ("p-1", "m-1")},
                candidates=[candidate],
                requirements=Requirements(
                    category="phone",
                    must_have=[],
                    nice_to_have=[],
                    budget_gel=None,
                    deliver_by=None,
                ),
                purchase_blocked=False,
                reasoning_notes=[],
            )

        self.assertIn("error", result)
        self.assertIsNone(submitted)
        self.assertFalse(blocked)
        submit.assert_not_awaited()

    async def test_control_timeout_is_logged_and_not_retried(self) -> None:
        candidate = candidate_from_records(
            {
                "product_id": "p-1",
                "merchant_id": "m-1",
                "title": "Phone",
                "available": True,
            }
        )
        notes: list[str] = []
        with patch(
            "agent.main.submit_purchase_request",
            new_callable=AsyncMock,
            side_effect=ControlRequestError("timeout", timed_out=True),
        ) as submit:
            result, submitted, blocked = await _handle_purchase_request(
                arguments={
                    "product_id": "p-1",
                    "merchant_id": "m-1",
                    "quote_id": str(QUOTE_ID),
                },
                mandate_id=MANDATE_ID,
                user_message="მინდა პროდუქტის შეძენა",
                control_url="http://control.local",
                quotes={str(QUOTE_ID): ("p-1", "m-1")},
                candidates=[candidate],
                requirements=Requirements(
                    category="phone",
                    must_have=[],
                    nice_to_have=[],
                    budget_gel=None,
                    deliver_by=None,
                ),
                purchase_blocked=False,
                reasoning_notes=notes,
            )

        self.assertIn("error", result)
        self.assertIsNone(submitted)
        self.assertTrue(blocked)
        self.assertIn("საბოლოო მდგომარეობა გაურკვეველია", " ".join(notes))
        submit.assert_awaited_once()

    async def test_deny_and_ask_human_are_final_for_the_turn(self) -> None:
        candidate = candidate_from_records(
            {
                "product_id": "p-1",
                "merchant_id": "m-1",
                "title": "Phone",
                "available": True,
            }
        )
        requirements = Requirements(
            category="phone",
            must_have=[],
            nice_to_have=[],
            budget_gel=None,
            deliver_by=None,
        )
        for status, expected_note in (
            ("denied", "Guard-მა შესყიდვა უარყო"),
            ("ask_human", "ადამიანის გადაწყვეტილება მოითხოვა"),
        ):
            with self.subTest(status=status):
                notes: list[str] = []
                with patch(
                    "agent.main.submit_purchase_request",
                    new_callable=AsyncMock,
                    return_value=ControlPurchaseResult(status=status),
                ) as submit:
                    result, submitted, blocked = await _handle_purchase_request(
                        arguments={
                            "product_id": "p-1",
                            "merchant_id": "m-1",
                            "quote_id": str(QUOTE_ID),
                        },
                        mandate_id=MANDATE_ID,
                        user_message="მინდა პროდუქტის შეძენა",
                        control_url="http://control.local",
                        quotes={str(QUOTE_ID): ("p-1", "m-1")},
                        candidates=[candidate],
                        requirements=requirements,
                        purchase_blocked=False,
                        reasoning_notes=notes,
                    )
                    retry, retry_result, retry_blocked = await _handle_purchase_request(
                        arguments={
                            "product_id": "p-1",
                            "merchant_id": "m-1",
                            "quote_id": str(QUOTE_ID),
                        },
                        mandate_id=MANDATE_ID,
                        user_message="მინდა პროდუქტის შეძენა",
                        control_url="http://control.local",
                        quotes={str(QUOTE_ID): ("p-1", "m-1")},
                        candidates=[candidate],
                        requirements=requirements,
                        purchase_blocked=blocked,
                        reasoning_notes=notes,
                    )

                self.assertEqual(submitted["status"], status)
                self.assertTrue(blocked)
                self.assertIn(expected_note, " ".join(notes))
                self.assertEqual(retry_result, None)
                self.assertTrue(retry_blocked)
                self.assertIn("error", retry)
                submit.assert_awaited_once()

    async def test_control_decision_values_are_normalized(self) -> None:
        for field, decision, expected_status in (
            ("decision", "DENY", "denied"),
            ("status", "DENY", "denied"),
            ("approval_status", "ASK_HUMAN", "ask_human"),
        ):
            with self.subTest(field=field, decision=decision):
                response = _FakeResponse(
                    {
                        field: decision,
                        "approval_required": True,
                    }
                )
                client = _FakeHTTPClient(response=response)
                with patch("agent.control.httpx2.AsyncClient", return_value=client):
                    result = await submit_purchase_request(
                        purchase=_purchase_request(),
                        control_url="http://control.local",
                    )
                self.assertEqual(result.status, expected_status)

    async def test_nested_guard_decision_and_order_ids_are_parsed(self) -> None:
        cases = (
            (
                {
                    "decision": {"decision": "aSk_HuMaN"},
                    "order": {"order_id": "order-human"},
                },
                "ask_human",
                "order-human",
                "order-human",
            ),
            (
                {
                    "decision": {"decision": "aLlOw"},
                    "order": {"order_id": "order-allowed"},
                    "approval_id": "approval-allowed",
                },
                "approved",
                "order-allowed",
                "approval-allowed",
            ),
            (
                {
                    "decision": "AlLoW",
                    "order_id": "order-top-level",
                    "approval_id": "approval-top-level",
                },
                "approved",
                "order-top-level",
                "approval-top-level",
            ),
            (
                {
                    "decision": {"decision": "dEnY"},
                    "approval": {"approval_id": "approval-denied"},
                },
                "denied",
                None,
                "approval-denied",
            ),
        )
        for payload, expected_status, expected_order_id, expected_approval_id in cases:
            with self.subTest(payload=payload):
                client = _FakeHTTPClient(response=_FakeResponse(payload))
                with patch("agent.control.httpx2.AsyncClient", return_value=client):
                    result = await submit_purchase_request(
                        purchase=_purchase_request(),
                        control_url="http://control.local",
                    )
                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.order_id, expected_order_id)
                self.assertEqual(result.approval_id, expected_approval_id)

    async def test_order_and_approval_ids_can_be_nested_in_decision(self) -> None:
        client = _FakeHTTPClient(
            response=_FakeResponse(
                {
                    "decision": {
                        "decision": "ALLOW",
                        "order_id": "order-nested",
                        "approval_id": "approval-nested",
                    },
                }
            )
        )
        with patch("agent.control.httpx2.AsyncClient", return_value=client):
            result = await submit_purchase_request(
                purchase=_purchase_request(),
                control_url="http://control.local",
            )
        self.assertEqual(result.status, "approved")
        self.assertEqual(result.order_id, "order-nested")
        self.assertEqual(result.approval_id, "approval-nested")
