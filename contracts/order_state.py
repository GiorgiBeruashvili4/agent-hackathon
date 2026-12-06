"""Order states and the single authoritative transition table."""

from __future__ import annotations

from enum import Enum


class OrderState(str, Enum):
    RECEIVED = "received"
    AWAITING_HUMAN = "awaiting_human"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAYMENT_LOCKED = "payment_locked"
    PAYMENT_FAILED = "payment_failed"
    MERCHANT_ORDER_CREATED = "merchant_order_created"
    MERCHANT_ORDER_FAILED = "merchant_order_failed"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    DELIVERY_VERIFIED = "delivery_verified"
    DELIVERY_DISPUTED = "delivery_disputed"
    REFUNDED = "refunded"


ORDER_TRANSITIONS: dict[OrderState, frozenset[OrderState]] = {
    OrderState.RECEIVED: frozenset(
        {
            OrderState.AWAITING_HUMAN,
            OrderState.APPROVED,
            OrderState.REJECTED,
        }
    ),
    OrderState.AWAITING_HUMAN: frozenset(
        {OrderState.APPROVED, OrderState.REJECTED}
    ),
    OrderState.APPROVED: frozenset(
        {OrderState.PAYMENT_LOCKED, OrderState.PAYMENT_FAILED, OrderState.REFUNDED}
    ),
    OrderState.PAYMENT_LOCKED: frozenset(
        {
            OrderState.MERCHANT_ORDER_CREATED,
            OrderState.MERCHANT_ORDER_FAILED,
            OrderState.REFUNDED,
        }
    ),
    OrderState.MERCHANT_ORDER_CREATED: frozenset(
        {OrderState.SHIPPED, OrderState.REFUNDED}
    ),
    OrderState.SHIPPED: frozenset({OrderState.DELIVERED, OrderState.REFUNDED}),
    OrderState.DELIVERED: frozenset(
        {
            OrderState.DELIVERY_VERIFIED,
            OrderState.DELIVERY_DISPUTED,
            OrderState.REFUNDED,
        }
    ),
    OrderState.REJECTED: frozenset(),
    OrderState.PAYMENT_FAILED: frozenset({OrderState.REFUNDED}),
    OrderState.MERCHANT_ORDER_FAILED: frozenset({OrderState.REFUNDED}),
    OrderState.DELIVERY_VERIFIED: frozenset(),
    OrderState.DELIVERY_DISPUTED: frozenset({OrderState.REFUNDED}),
    OrderState.REFUNDED: frozenset(),
}


class IllegalOrderTransition(ValueError):
    """Raised when an order transition is not present in the explicit table."""


def transition_order(current: OrderState, target: OrderState) -> OrderState:
    if target not in ORDER_TRANSITIONS[current]:
        raise IllegalOrderTransition(
            f"Cannot transition order from {current.value} to {target.value}."
        )
    return target
