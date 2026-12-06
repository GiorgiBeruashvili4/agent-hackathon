from __future__ import annotations

import os
import re
from typing import Any, Literal
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ConfigDict

from contracts.models import ApprovalDecision, PurchaseRequest


class ControlRequestError(RuntimeError):
    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


class ControlPurchaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str | None = None
    approval_id: str | None = None
    order_id: str | None = None
    status: Literal[
        "submitted",
        "pending_approval",
        "approved",
        "rejected",
        "cancelled",
        "denied",
        "ask_human",
    ] = "submitted"


_PURCHASE_INTENT = re.compile(
    r"\b(?:buy|purchase|place\s+an\s+order|order\s+(?:it|this|that|the|a|an))\b|"
    r"შეძენა|შევიძინო|მიყიდე|იყიდე|ყიდვ(?:ა|ას|ით|ის)?|"
    r"შეკვეთ(?:ა|ე|ის|ის\s+გაფორმება)",
    re.IGNORECASE,
)
_NEGATED_PURCHASE = re.compile(
    r"\b(?:don't|do\s+not|never)\s+(?:want\s+to\s+)?"
    r"(?:buy|purchase|order)\b|"
    r"არ\s+(?:(?:მინდა|მსურს)\s+)?"
    r"(?:შევიძინო|შეძენა|იყიდო|ყიდვა|შეკვეთა)|"
    r"არ\s+(?:მინდა|მსურს)\s+(?:[\w-]+\s+){0,4}"
    r"(?:შევიძინო|შეძენა|იყიდო|ყიდვა|შეკვეთა)|"
    r"(?:შეძენა|ყიდვა|შეკვეთა)\s+არ\s+(?:მინდა|მსურს)",
    re.IGNORECASE,
)


def has_explicit_purchase_intent(user_prompt: str) -> bool:
    return (
        _PURCHASE_INTENT.search(user_prompt) is not None
        and _NEGATED_PURCHASE.search(user_prompt) is None
    )


async def submit_purchase_request(
    purchase: PurchaseRequest,
    control_url: str,
) -> ControlPurchaseResult:
    try:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{control_url.rstrip('/')}/purchase-requests",
                json=purchase.model_dump(mode="json"),
            )
        response.raise_for_status()
    except httpx2.TimeoutException as exc:
        raise ControlRequestError(
            "Control purchase request timed out.",
            timed_out=True,
        ) from exc
    except httpx2.HTTPStatusError as exc:
        detail = _response_detail(exc.response)
        message = f"Control returned HTTP {exc.response.status_code}"
        if detail:
            message = f"{message}: {detail}"
        raise ControlRequestError(message) from exc
    except httpx2.HTTPError as exc:
        raise ControlRequestError(
            "Control purchase request failed because Control could not be reached."
        ) from exc

    if not response.content:
        return ControlPurchaseResult()
    try:
        payload = response.json()
    except ValueError as exc:
        raise ControlRequestError("Control returned an invalid response.") from exc
    if not isinstance(payload, dict):
        raise ControlRequestError("Control returned an invalid response.")

    approval = _as_dict(payload.get("approval"))
    order = _as_dict(payload.get("order"))
    decision = payload.get("decision")
    decision_data = _as_dict(decision)
    purchase_request = _as_dict(payload.get("purchase_request"))
    decision_value = decision_data.get("decision", decision)
    normalized_decision = _normalize_status(decision_value)
    status_map = {
        "pending": "pending_approval",
        "pending_approval": "pending_approval",
        "requires_approval": "pending_approval",
        "needs_approval": "pending_approval",
        "awaiting_approval": "pending_approval",
        "allow": "approved",
        "allowed": "approved",
        "approved": "approved",
        "rejected": "rejected",
        "cancelled": "cancelled",
        "deny": "denied",
        "denied": "denied",
        "ask_human": "ask_human",
    }
    if normalized_decision in {"allow", "allowed", "deny", "denied", "ask_human"}:
        status = status_map[normalized_decision]
    else:
        raw_status = (
            payload.get("approval_status")
            or approval.get("status")
            or payload.get("status")
            or payload.get("state")
            or decision_data.get("status")
            or decision
            or order.get("status")
        )
        normalized_raw_status = _normalize_status(raw_status)
        if payload.get("approval_required") is True and normalized_raw_status not in {
            "deny",
            "denied",
            "ask_human",
        }:
            normalized_raw_status = "pending_approval"
        status = status_map.get(normalized_raw_status, "submitted")

    request_id = _first_value(
        payload.get("purchase_request_id"),
        payload.get("request_id"),
        purchase_request.get("purchase_request_id"),
        purchase_request.get("request_id"),
        purchase_request.get("id"),
        payload.get("id"),
    )
    order_id = _first_value(
        payload.get("order_id"),
        order.get("order_id"),
        decision_data.get("order_id"),
        approval.get("order_id"),
        purchase_request.get("order_id"),
    )
    approval_id = _first_value(
        payload.get("approval_id"),
        approval.get("approval_id"),
        approval.get("id"),
        decision_data.get("approval_id"),
        order.get("approval_id"),
    )
    if approval_id is None and (
        status == "ask_human" or order_id is not None
    ):
        approval_id = order_id
    return ControlPurchaseResult(
        request_id=str(request_id) if request_id is not None else None,
        approval_id=str(approval_id) if approval_id is not None else None,
        order_id=str(order_id) if order_id is not None else None,
        status=status,
    )


async def submit_approval_decision(
    approval: ApprovalDecision,
    control_url: str,
    secret: str,
) -> None:
    try:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{control_url.rstrip('/')}/approvals",
                json=approval.model_dump(mode="json", exclude_none=True),
                headers={"X-Approval-Secret": secret},
            )
        response.raise_for_status()
    except httpx2.TimeoutException as exc:
        raise ControlRequestError(
            "Control approval request timed out.",
            timed_out=True,
        ) from exc
    except httpx2.HTTPStatusError as exc:
        detail = _response_detail(exc.response)
        message = f"Control returned HTTP {exc.response.status_code}"
        if detail:
            message = f"{message}: {detail}"
        raise ControlRequestError(message) from exc
    except httpx2.HTTPError as exc:
        raise ControlRequestError(
            "Control approval request failed because Control could not be reached."
        ) from exc


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _response_detail(response: httpx2.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    if not isinstance(detail, str) or not detail.strip():
        return None
    return " ".join(detail.split())[:300]


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def _normalize_status(value: Any) -> str:
    return str(value).strip().casefold().replace("-", "_").replace(" ", "_")


async def fetch_order_record(
    order_id: str,
    control_url: str,
) -> dict[str, object] | None:
    encoded_order_id = quote(order_id, safe="")
    try:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{control_url.rstrip('/')}/orders/{encoded_order_id}",
            )
        if response.status_code in {404, 501}:
            return None
        response.raise_for_status()
    except httpx2.TimeoutException as exc:
        raise ControlRequestError(
            "Control order lookup timed out.",
            timed_out=True,
        ) from exc
    except httpx2.HTTPError as exc:
        raise ControlRequestError("Control order lookup failed.") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise ControlRequestError("Control returned an invalid order record.") from exc
    if not isinstance(payload, dict):
        raise ControlRequestError("Control returned an invalid order record.")
    return payload


async def submit_delivery_verdict(
    order_id: str,
    matches_request: bool,
    note: str,
    control_url: str,
) -> None:
    encoded_order_id = quote(order_id, safe="")
    secret = os.getenv("TRUSTCART_WEBHOOK_SECRET", "").strip()
    headers = (
        {"X-TrustCart-Webhook-Secret": secret}
        if secret
        else {}
    )
    try:
        async with httpx2.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{control_url.rstrip('/')}/orders/{encoded_order_id}/delivery-verdict",
                json={"matches_request": matches_request, "note": note[:500]},
                headers=headers,
            )
        response.raise_for_status()
    except httpx2.TimeoutException as exc:
        raise ControlRequestError(
            "Control delivery verdict submission timed out.",
            timed_out=True,
        ) from exc
    except httpx2.HTTPError as exc:
        raise ControlRequestError(
            "Control delivery verdict submission failed."
        ) from exc
