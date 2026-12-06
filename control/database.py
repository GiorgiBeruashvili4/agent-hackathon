"""SQLite persistence for mandates, orders, state transitions, and audit chain."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from contracts.models import (
    AuditEvent,
    DecisionKind,
    GuardDecision,
    Mandate,
    Order,
    Product,
    PurchaseResponse,
    PurchaseRequest,
    Quote,
)
from contracts.order_state import OrderState, transition_order
from contracts.signatures import canonical_json

GENESIS_HASH = "0" * 64
_BUDGET_COMMIT_STATES = (
    "received",
    "awaiting_human",
    "approved",
    "payment_locked",
    "merchant_order_created",
    "merchant_order_failed",
    "shipped",
    "delivered",
    "delivery_verified",
    "delivery_disputed",
)
_SENSITIVE_PARTS = ("apikey", "privatekey", "secret", "token", "password")


class PurchaseRequestConflict(ValueError):
    """Raised when an idempotency key is reused for a different request."""


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        output = {}
        for key, item in value.items():
            normalized = "".join(
                character for character in str(key).lower() if character.isalnum()
            )
            output[str(key)] = (
                "[REDACTED]"
                if any(part in normalized for part in _SENSITIVE_PARTS)
                else _redact(item)
            )
        return output
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


class ControlStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            with connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS mandates (
                        mandate_id TEXT PRIMARY KEY,
                        mandate_json TEXT NOT NULL,
                        stored_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS orders (
                        order_id TEXT PRIMARY KEY,
                        mandate_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        order_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_orders_mandate_state
                        ON orders(mandate_id, state);
                    CREATE TABLE IF NOT EXISTS purchase_requests (
                        request_id TEXT PRIMARY KEY,
                        request_json TEXT NOT NULL,
                        decision_json TEXT NOT NULL,
                        order_id TEXT UNIQUE
                    );
                    CREATE TABLE IF NOT EXISTS audit_events (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_id TEXT NOT NULL UNIQUE,
                        timestamp TEXT NOT NULL,
                        actor TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL
                    );
                    """
                )

    def store_mandate(self, mandate: Mandate) -> None:
        with closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO mandates (mandate_id, mandate_json, stored_at)
                    VALUES (?, ?, ?)
                    """,
                    (
                        str(mandate.mandate_id),
                        mandate.model_dump_json(),
                        datetime.now(UTC).isoformat(),
                    ),
                )

    def get_mandate(self, mandate_id: UUID) -> Mandate | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT mandate_json FROM mandates WHERE mandate_id = ?",
                (str(mandate_id),),
            ).fetchone()
        return Mandate.model_validate_json(row["mandate_json"]) if row else None

    @staticmethod
    def _remaining_budget(
        connection: sqlite3.Connection, mandate: Mandate
    ) -> Decimal:
        placeholders = ",".join("?" for _ in _BUDGET_COMMIT_STATES)
        rows = connection.execute(
            f"""
            SELECT state, order_json FROM orders
            WHERE mandate_id = ? AND state IN ({placeholders})
            """,
            (str(mandate.mandate_id), *_BUDGET_COMMIT_STATES),
        ).fetchall()
        committed = Decimal("0")
        for row in rows:
            order = json.loads(row["order_json"])
            if (
                row["state"] == OrderState.RECEIVED.value
                and order["guard_decision"]["decision"] == "DENY"
            ):
                continue
            committed += Decimal(order["price_gel"])
        return mandate.budget_gel - committed

    def remaining_budget(self, mandate: Mandate) -> Decimal:
        with closing(self._connect()) as connection:
            return self._remaining_budget(connection, mandate)

    @staticmethod
    def _purchase_response(
        connection: sqlite3.Connection, row: sqlite3.Row
    ) -> PurchaseResponse:
        order = None
        if row["order_id"] is not None:
            order_row = connection.execute(
                "SELECT order_json FROM orders WHERE order_id = ?",
                (row["order_id"],),
            ).fetchone()
            if order_row is None:
                raise RuntimeError("Stored purchase request references a missing order.")
            order = Order.model_validate_json(order_row["order_json"])
        return PurchaseResponse(
            decision=GuardDecision.model_validate_json(row["decision_json"]),
            order=order,
        )

    @classmethod
    def _existing_purchase_response(
        cls, connection: sqlite3.Connection, request: PurchaseRequest
    ) -> PurchaseResponse | None:
        row = connection.execute(
            """
            SELECT request_json, decision_json, order_id
            FROM purchase_requests WHERE request_id = ?
            """,
            (str(request.request_id),),
        ).fetchone()
        if row is None:
            return None
        stored_request = PurchaseRequest.model_validate_json(row["request_json"])
        stored_business_fields = stored_request.model_dump(
            mode="json", exclude={"requested_at"}
        )
        incoming_business_fields = request.model_dump(
            mode="json", exclude={"requested_at"}
        )
        if stored_business_fields != incoming_business_fields:
            raise PurchaseRequestConflict(
                "request_id has already been used for a different purchase request."
            )
        return cls._purchase_response(connection, row)

    def get_purchase_response(
        self, request: PurchaseRequest
    ) -> PurchaseResponse | None:
        with closing(self._connect()) as connection:
            return self._existing_purchase_response(connection, request)

    @staticmethod
    def _begin_immediate(connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")

    def record_purchase_decision(
        self, request: PurchaseRequest, decision: GuardDecision
    ) -> tuple[PurchaseResponse, bool]:
        with closing(self._connect()) as connection:
            self._begin_immediate(connection)
            try:
                existing = self._existing_purchase_response(connection, request)
                if existing is not None:
                    connection.commit()
                    return existing, False
                response = PurchaseResponse(decision=decision)
                connection.execute(
                    """
                    INSERT INTO purchase_requests
                        (request_id, request_json, decision_json, order_id)
                    VALUES (?, ?, ?, NULL)
                    """,
                    (
                        str(request.request_id),
                        request.model_dump_json(),
                        decision.model_dump_json(),
                    ),
                )
                connection.commit()
                return response, True
            except BaseException:
                connection.rollback()
                raise

    def reserve_purchase(
        self,
        request: PurchaseRequest,
        mandate: Mandate,
        quote: Quote,
        product: Product,
        evaluate: Callable[[Decimal], GuardDecision],
    ) -> tuple[PurchaseResponse, bool]:
        with closing(self._connect()) as connection:
            self._begin_immediate(connection)
            try:
                existing = self._existing_purchase_response(connection, request)
                if existing is not None:
                    connection.commit()
                    return existing, False

                remaining = self._remaining_budget(connection, mandate)
                decision = evaluate(remaining)
                now = datetime.now(UTC)
                order_id = uuid4()
                decision = decision.model_copy(
                    update={
                        "order_id": order_id,
                        "approval_id": (
                            order_id
                            if decision.decision == DecisionKind.ASK_HUMAN
                            else None
                        ),
                    }
                )
                order = Order(
                    order_id=order_id,
                    mandate_id=request.mandate_id,
                    merchant_id=request.merchant_id,
                    product_id=product.product_id,
                    quote_id=quote.quote_id,
                    price_gel=quote.price_gel,
                    state=OrderState.RECEIVED,
                    guard_decision=decision,
                    deliver_by=mandate.deliver_by,
                    created_at=now,
                    updated_at=now,
                )
                connection.execute(
                    """
                    INSERT INTO orders
                        (order_id, mandate_id, state, order_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(order.order_id),
                        str(order.mandate_id),
                        order.state.value,
                        order.model_dump_json(),
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO purchase_requests
                        (request_id, request_json, decision_json, order_id)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        str(request.request_id),
                        request.model_dump_json(),
                        decision.model_dump_json(),
                        str(order.order_id),
                    ),
                )
                connection.commit()
                return PurchaseResponse(decision=decision, order=order), True
            except BaseException:
                connection.rollback()
                raise

    def get_order(self, order_id: UUID) -> Order | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT order_json FROM orders WHERE order_id = ?",
                (str(order_id),),
            ).fetchone()
        return Order.model_validate_json(row["order_json"]) if row else None

    def transition(
        self,
        order_id: UUID,
        target: OrderState,
        changes: Mapping[str, Any] | None = None,
    ) -> Order:
        with closing(self._connect()) as connection:
            with connection:
                row = connection.execute(
                    "SELECT order_json FROM orders WHERE order_id = ?",
                    (str(order_id),),
                ).fetchone()
                if row is None:
                    raise KeyError("Order not found.")
                current = Order.model_validate_json(row["order_json"])
                next_state = transition_order(current.state, target)
                updated = Order.model_validate(
                    {
                        **current.model_dump(mode="python"),
                        **(changes or {}),
                        "state": next_state,
                        "updated_at": datetime.now(UTC),
                    }
                )
                connection.execute(
                    """
                    UPDATE orders SET state = ?, order_json = ?, updated_at = ?
                    WHERE order_id = ?
                    """,
                    (
                        updated.state.value,
                        updated.model_dump_json(),
                        updated.updated_at.isoformat(),
                        str(order_id),
                    ),
                )
        return updated

    def append_audit(
        self, actor: str, event_type: str, payload: Mapping[str, Any]
    ) -> tuple[AuditEvent, int]:
        safe_payload = _redact(payload)
        with closing(self._connect()) as connection:
            with connection:
                previous = connection.execute(
                    "SELECT entry_hash FROM audit_events ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                prev_hash = previous["entry_hash"] if previous else GENESIS_HASH
                event = AuditEvent.create(
                    actor=actor,
                    event_type=event_type,
                    payload=safe_payload,
                    prev_hash=prev_hash,
                )
                cursor = connection.execute(
                    """
                    INSERT INTO audit_events
                        (event_id, timestamp, actor, event_type, payload_json,
                         prev_hash, entry_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(event.event_id),
                        event.timestamp.isoformat(),
                        event.actor,
                        event.event_type,
                        canonical_json(safe_payload),
                        event.prev_hash,
                        event.entry_hash,
                    ),
                )
                sequence = int(cursor.lastrowid)
        return event, sequence

    def audit_events(self, limit: int = 100) -> list[AuditEvent]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events ORDER BY sequence DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            AuditEvent(
                event_id=row["event_id"],
                timestamp=row["timestamp"],
                actor=row["actor"],
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"]),
                prev_hash=row["prev_hash"],
                entry_hash=row["entry_hash"],
            )
            for row in reversed(rows)
        ]

    def verify_chain(self) -> dict[str, Any]:
        expected_prev = GENESIS_HASH
        checked = 0
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events ORDER BY sequence ASC"
            ).fetchall()
        for row in rows:
            try:
                event = AuditEvent(
                    event_id=row["event_id"],
                    timestamp=row["timestamp"],
                    actor=row["actor"],
                    event_type=row["event_type"],
                    payload=json.loads(row["payload_json"]),
                    prev_hash=row["prev_hash"],
                    entry_hash=row["entry_hash"],
                )
            except (ValueError, TypeError, json.JSONDecodeError):
                return {"valid": False, "checked": checked, "failed_sequence": row["sequence"]}
            if (
                event.prev_hash != expected_prev
                or event.expected_entry_hash() != event.entry_hash
            ):
                return {"valid": False, "checked": checked, "failed_sequence": row["sequence"]}
            expected_prev = event.entry_hash
            checked += 1
        return {"valid": True, "checked": checked, "failed_sequence": None}
