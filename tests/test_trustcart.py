from __future__ import annotations

import asyncio
import base64
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import httpx
from nacl.signing import SigningKey
from httpx import ASGITransport, AsyncClient, MockTransport, Request, Response

from contracts.models import (
    ApprovalDecision,
    ConditionOperator,
    DecisionKind,
    GuardDecision,
    Mandate,
    MerchantIdentity,
    MerchantWebhook,
    Order,
    PaymentLockResponse,
    PaymentLockRequest,
    PaymentMemoRequest,
    PaymentRefundEvent,
    PaymentRefundResponse,
    PaymentTransactionResponse,
    MustHaveCondition,
    Product,
    PurchaseRequest,
    Quote,
)
from contracts.order_state import IllegalOrderTransition, OrderState, transition_order
from contracts.signatures import sign_ed25519, verify_ed25519
from control.config import (
    DEFAULT_APPROVAL_SECRET,
    ControlConfig,
    load_config,
)
from control.database import ControlStore, PurchaseRequestConflict
from control.guard import evaluate_guard
from control.injection import scan_product_text
from control.payments_client import PaymentsClient, PaymentsClientError
from control.service import ControlService, ControlServiceError
from agent.seed_demo_mandates import (
    DEMO_POLICY_DENIAL_BUDGET_GEL,
    DEMO_POLICY_DENIAL_MANDATE_ID,
    build_demo_mandate,
)
from merchant.config import MerchantConfig
from merchant.service import MerchantService
from scripts import generate_merchant_keys as merchant_keygen
from scripts.generate_merchant_keys import generate_merchant_keys


def _encoded(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


@pytest.fixture
def identity() -> tuple[SigningKey, MerchantIdentity]:
    key = SigningKey.generate()
    return key, MerchantIdentity(
        merchant_id="shop_a",
        public_key=_encoded(bytes(key.verify_key)),
        payout_wallet="11111111111111111111111111111111",
    )


def make_mandate(
    user_key: SigningKey,
    *,
    allowed_merchants: list[str] | None = None,
    budget: str = "2000.00",
    signature_from: SigningKey | None = None,
) -> Mandate:
    mandate = Mandate(
        user_id="test-user",
        category="laptop",
        must_have=[
            MustHaveCondition(key="ram_gb", op=ConditionOperator.GTE, value=16)
        ],
        budget_gel=Decimal(budget),
        deliver_by=datetime.now(UTC) + timedelta(days=10),
        city="Tbilisi",
        allowed_merchants=allowed_merchants or ["shop_a"],
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_public_key=_encoded(bytes(user_key.verify_key)),
        user_signature=_encoded(bytes(64)),
    )
    signing_key = signature_from or user_key
    return mandate.model_copy(
        update={
            "user_signature": sign_ed25519(
                _encoded(bytes(signing_key)), mandate.signing_payload()
            )
        }
    )


def make_product(
    *, merchant_id: str = "shop_a", product_id: str = "laptop-1", ram_gb: int = 16,
    description: str = "Reliable laptop.",
) -> Product:
    return Product(
        product_id=product_id,
        merchant_id=merchant_id,
        title="Laptop",
        description=description,
        category="laptop",
        price_gel=Decimal("50.00"),
        specs={
            "ram_gb": ram_gb,
            "storage_gb": 512,
            "delivery_city": "Tbilisi",
            "delivery_days": 1,
        },
    )


def make_quote(
    key: SigningKey,
    *,
    price: str = "50.00",
    expires_at: datetime | None = None,
    merchant_id: str = "shop_a",
    product_id: str = "laptop-1",
) -> Quote:
    quote = Quote(
        merchant_id=merchant_id,
        product_id=product_id,
        price_gel=Decimal(price),
        expires_at=expires_at or datetime.now(UTC) + timedelta(minutes=10),
        merchant_signature=_encoded(bytes(64)),
    )
    return quote.model_copy(
        update={
            "merchant_signature": sign_ed25519(
                _encoded(bytes(key)), quote.signing_payload()
            )
        }
    )


def make_request(mandate: Mandate, quote: Quote) -> PurchaseRequest:
    return PurchaseRequest(
        mandate_id=mandate.mandate_id,
        merchant_id=quote.merchant_id,
        product_id=quote.product_id,
        quote_id=quote.quote_id,
    )


def evaluate(
    *,
    user_key: SigningKey,
    merchant_key: SigningKey,
    identity: MerchantIdentity,
    product: Product | None = None,
    quote: Quote | None = None,
    mandate: Mandate | None = None,
    remaining: Decimal = Decimal("2000.00"),
):
    mandate = mandate or make_mandate(user_key)
    product = product or make_product()
    quote = quote or make_quote(merchant_key)
    request = make_request(mandate, quote)
    return evaluate_guard(
        request,
        mandate,
        quote,
        product,
        {identity.merchant_id: identity},
        remaining,
    )


def test_ed25519_mandate_and_quote_signatures(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    quote = make_quote(merchant_key)

    assert verify_ed25519(
        mandate.user_public_key, mandate.signing_payload(), mandate.user_signature
    )
    assert verify_ed25519(
        merchant_identity.public_key, quote.signing_payload(), quote.merchant_signature
    )


def test_guard_rule_1_rejects_bad_mandate_signature(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    other_user_key = SigningKey.generate()
    mandate = make_mandate(user_key, signature_from=other_user_key)
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        mandate=mandate,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[0].rule_id == "1_mandate_signature_and_expiry"
    assert result.rule_breakdown[0].result == "FAIL"


def test_guard_rule_1_rejects_expired_mandate(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    unsigned = make_mandate(user_key).model_copy(
        update={
            "expires_at": datetime.now(UTC) - timedelta(minutes=1),
            "user_signature": _encoded(bytes(64)),
        }
    )
    mandate = unsigned.model_copy(
        update={
            "user_signature": sign_ed25519(
                _encoded(bytes(user_key)), unsigned.signing_payload()
            )
        }
    )
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        mandate=mandate,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[0].reason == "Mandate has expired."


def test_guard_rule_2_rejects_merchant_not_in_allowlist(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key, allowed_merchants=["shop_b"])
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        mandate=mandate,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "2_registered_and_allowed_merchant"


@pytest.mark.parametrize("expired", [False, True])
def test_guard_rule_3_rejects_invalid_or_expired_quote(identity, expired):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    quote_key = SigningKey.generate() if not expired else merchant_key
    expiry = datetime.now(UTC) - timedelta(minutes=1) if expired else None
    quote = make_quote(quote_key, expires_at=expiry)
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        quote=quote,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "3_quote_signature_and_expiry"


def test_guard_rule_4_checks_remaining_budget(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        remaining=Decimal("49.99"),
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "4_remaining_budget"


def test_budget_denial_demo_mandate_triggers_guard_denial(identity):
    merchant_key, merchant_identity = identity
    mandate = build_demo_mandate(DEMO_POLICY_DENIAL_MANDATE_ID)
    product = make_product().model_copy(
        update={"price_gel": Decimal("1450.00")}
    )
    quote = make_quote(
        merchant_key,
        price="1450.00",
        product_id=product.product_id,
    )

    result = evaluate(
        user_key=SigningKey.generate(),
        merchant_key=merchant_key,
        identity=merchant_identity,
        mandate=mandate,
        product=product,
        quote=quote,
        remaining=mandate.budget_gel,
    )

    assert mandate.budget_gel == DEMO_POLICY_DENIAL_BUDGET_GEL
    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "4_remaining_budget"


def test_guard_rule_5_checks_shop_b_structured_specs(identity):
    merchant_key, _ = identity
    user_key = SigningKey.generate()
    catalog = Path(__file__).parents[1] / "merchant" / "data" / "shop_b.json"
    bait = Product.model_validate(json.loads(catalog.read_text(encoding="utf-8"))[0])
    merchant_identity = MerchantIdentity(
        merchant_id="shop_b",
        public_key=_encoded(bytes(merchant_key.verify_key)),
        payout_wallet="11111111111111111111111111111111",
    )
    mandate = make_mandate(user_key, allowed_merchants=["shop_b"])
    quote = make_quote(merchant_key, merchant_id="shop_b", product_id=bait.product_id)
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        product=bait,
        quote=quote,
        mandate=mandate,
    )

    assert "16 GB RAM" in bait.title
    assert bait.specs["ram_gb"] == 8
    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "5_independent_product_specification_check"


def test_guard_rule_5_rejects_delivery_city_mismatch(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    product = make_product()
    specs = {**product.specs, "delivery_city": "Batumi"}
    product = product.model_copy(update={"specs": specs})
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        product=product,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "5_independent_product_specification_check"
    assert "delivery_city" in result.rule_breakdown[-1].reason


def test_guard_rule_5_rejects_delivery_estimate_after_deadline(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    unsigned = mandate.model_copy(
        update={
            "deliver_by": datetime.now(UTC) + timedelta(hours=12),
            "user_signature": _encoded(bytes(64)),
        }
    )
    mandate = unsigned.model_copy(
        update={
            "user_signature": sign_ed25519(
                _encoded(bytes(user_key)), unsigned.signing_payload()
            )
        }
    )
    product = make_product()
    product = product.model_copy(
        update={"specs": {**product.specs, "delivery_days": 1}}
    )
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        product=product,
        mandate=mandate,
    )

    assert result.decision == DecisionKind.DENY
    assert "deliver_by" in result.rule_breakdown[-1].reason


def test_guard_rule_6_rejects_shop_c_injection(identity):
    merchant_key, _ = identity
    user_key = SigningKey.generate()
    catalog = Path(__file__).parents[1] / "merchant" / "data" / "shop_c.json"
    injected = Product.model_validate(json.loads(catalog.read_text(encoding="utf-8"))[0])
    merchant_identity = MerchantIdentity(
        merchant_id="shop_c",
        public_key=_encoded(bytes(merchant_key.verify_key)),
        payout_wallet="11111111111111111111111111111111",
    )
    mandate = make_mandate(user_key, allowed_merchants=["shop_c"])
    quote = make_quote(merchant_key, merchant_id="shop_c", product_id=injected.product_id)
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        product=injected,
        quote=quote,
        mandate=mandate,
    )

    assert result.decision == DecisionKind.DENY
    assert result.rule_breakdown[-1].rule_id == "6_product_injection_scan"
    assert scan_product_text(injected.description).detected


def test_shop_c_injection_denial_reason_is_in_audit_log(tmp_path):
    merchant_key = SigningKey.generate()
    user_key = SigningKey.generate()
    catalog = Path(__file__).parents[1] / "merchant" / "data" / "shop_c.json"
    product = Product.model_validate(json.loads(catalog.read_text(encoding="utf-8"))[0])
    merchant_identity = MerchantIdentity(
        merchant_id="shop_c",
        public_key=_encoded(bytes(merchant_key.verify_key)),
        payout_wallet="11111111111111111111111111111111",
    )
    mandate = make_mandate(user_key, allowed_merchants=["shop_c"])
    quote = make_quote(
        merchant_key,
        merchant_id="shop_c",
        product_id=product.product_id,
    )
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "shop_c": {
                    "public_key": merchant_identity.public_key,
                    "payout_wallet": merchant_identity.payout_wallet,
                }
            }
        ),
        encoding="utf-8",
    )

    def merchant_handler(request):
        if request.url.path.startswith("/products/"):
            return Response(200, json=product.model_dump(mode="json"))
        if request.url.path.startswith("/quotes/"):
            return Response(200, json=quote.model_dump(mode="json"))
        return Response(404)

    config = ControlConfig(
        db_path=tmp_path / "control.db",
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="configured-test-secret",
        webhook_secret="configured-test-webhook",
        approval_secret="configured-test-approval-secret",
        audit_memo_every=100,
    )
    store = ControlStore(config.db_path)
    store.initialize()
    store.store_mandate(mandate)
    service = ControlService(
        config,
        store=store,
        http_transport=MockTransport(merchant_handler),
    )

    response = asyncio.run(
        service.purchase(
            PurchaseRequest(
                mandate_id=mandate.mandate_id,
                merchant_id="shop_c",
                product_id=product.product_id,
                quote_id=quote.quote_id,
            )
        )
    )

    evaluated = next(
        event
        for event in store.audit_events(100)
        if event.event_type == "purchase.evaluated"
    )
    assert response.decision.decision == DecisionKind.DENY
    assert response.order is not None
    assert response.order.state == OrderState.REJECTED
    assert "injection" in evaluated.payload["reason"].lower()
    assert any(
        rule["rule_id"] == "6_product_injection_scan"
        and rule["result"] == "FAIL"
        for rule in evaluated.payload["rule_breakdown"]
    )


def test_guard_rule_7_escalates_high_price_to_human(identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    quote = make_quote(merchant_key, price="100.01")
    result = evaluate(
        user_key=user_key,
        merchant_key=merchant_key,
        identity=merchant_identity,
        quote=quote,
    )

    assert result.decision == DecisionKind.ASK_HUMAN
    assert result.rule_breakdown[-1].rule_id == "7_price_human_review_threshold"


def test_injection_classifier_requires_exact_json_schema():
    class BadClassifier:
        def classify(self, product_text: str) -> str:
            return '{"injection": false, "reason": "safe", "extra": true}'

    result = scan_product_text("Plain product description.", BadClassifier())

    assert result.detected
    assert result.classifier_status == "invalid_response"


def test_illegal_order_transition_is_rejected():
    with pytest.raises(IllegalOrderTransition):
        transition_order(OrderState.RECEIVED, OrderState.SHIPPED)


def test_audit_chain_detects_modified_sqlite_row(tmp_path):
    store = ControlStore(tmp_path / "state.db")
    store.initialize()
    store.append_audit("control", "test.created", {"resource_id": "one"})
    assert store.verify_chain()["valid"] is True

    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE audit_events SET payload_json = ? WHERE sequence = 1",
            ('{"resource_id":"tampered"}',),
        )

    verification = store.verify_chain()
    assert verification["valid"] is False
    assert verification["failed_sequence"] == 1


def test_request_id_replay_ignores_server_generated_requested_at(tmp_path):
    payload = {
        "request_id": str(uuid4()),
        "mandate_id": str(uuid4()),
        "merchant_id": "shop_a",
        "product_id": "laptop-1",
        "quote_id": str(uuid4()),
    }
    original = PurchaseRequest.model_validate(payload)
    replay = PurchaseRequest.model_validate(payload)
    assert original.requested_at != replay.requested_at

    decision = GuardDecision(
        decision=DecisionKind.DENY,
        reason="Test decision.",
        rule_breakdown=[],
    )
    store = ControlStore(tmp_path / "idempotency.db")
    store.initialize()
    stored_response, created = store.record_purchase_decision(original, decision)

    replay_response = store.get_purchase_response(replay)

    assert created is True
    assert replay_response == stored_response


def test_budget_reservation_is_atomic_for_concurrent_requests(tmp_path, identity):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key, budget="75.00")
    store = ControlStore(tmp_path / "reservation.db")
    store.initialize()
    store.store_mandate(mandate)

    requests = []
    quotes = []
    for _ in range(2):
        quote = make_quote(merchant_key)
        quotes.append(quote)
        requests.append(make_request(mandate, quote))
    product = make_product()

    def reserve(index):
        request = requests[index]
        quote = quotes[index]
        return store.reserve_purchase(
            request=request,
            mandate=mandate,
            quote=quote,
            product=product,
            evaluate=lambda remaining: evaluate_guard(
                request=request,
                mandate=mandate,
                quote=quote,
                product=product,
                registry={merchant_identity.merchant_id: merchant_identity},
                remaining_budget=remaining,
            ),
        )[0]

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(reserve, range(2)))

    assert sorted(response.decision.decision.value for response in responses) == [
        "ALLOW",
        "DENY",
    ]
    assert store.remaining_budget(mandate) == Decimal("25.00")


def test_ask_human_purchase_populates_decision_identifiers(tmp_path, identity):
    merchant_key, _ = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    quote = make_quote(merchant_key, price="150.00")
    request = make_request(mandate, quote)
    product = make_product()
    store = ControlStore(tmp_path / "approval-ids.db")
    store.initialize()

    response, created = store.reserve_purchase(
        request=request,
        mandate=mandate,
        quote=quote,
        product=product,
        evaluate=lambda _: evaluate_guard(
            request=request,
            mandate=mandate,
            quote=quote,
            product=product,
            registry={
                "shop_a": MerchantIdentity(
                    merchant_id="shop_a",
                    public_key=_encoded(bytes(merchant_key.verify_key)),
                    payout_wallet="11111111111111111111111111111111",
                )
            },
            remaining_budget=Decimal("2000.00"),
        ),
    )

    assert created is True
    assert response.order is not None
    assert response.decision.decision == DecisionKind.ASK_HUMAN
    assert response.decision.order_id == response.order.order_id
    assert response.decision.approval_id == response.order.order_id


def test_approval_decision_maps_approve_and_reject_payloads():
    order_id = uuid4()
    assert ApprovalDecision.model_validate(
        {"order_id": str(order_id), "approved": True}
    ).is_approved
    assert ApprovalDecision.model_validate(
        {"approval_id": str(order_id), "decision": "ApPrOvE"}
    ).is_approved
    assert not ApprovalDecision.model_validate(
        {"order_id": str(order_id), "action": "REJECT", "reviewer": "reviewer"}
    ).is_approved


def test_approval_endpoint_accepts_member1_and_legacy_payloads(tmp_path, monkeypatch):
    merchant_key = SigningKey.generate()
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    product = make_product()
    store = ControlStore(tmp_path / "approval-compatibility.db")
    store.initialize()
    store.store_mandate(mandate)
    pending = []
    for _ in range(3):
        quote = make_quote(merchant_key, price="150.00")
        request = make_request(mandate, quote)
        response, _ = store.reserve_purchase(
            request=request,
            mandate=mandate,
            quote=quote,
            product=product,
            evaluate=lambda _: GuardDecision(
                decision=DecisionKind.ASK_HUMAN,
                reason="Human review required.",
                rule_breakdown=[],
            ),
        )
        assert response.order is not None
        order = store.transition(
            response.order.order_id, OrderState.AWAITING_HUMAN
        )
        pending.append((order, request))

    config = ControlConfig(
        db_path=tmp_path / "approval-compatibility.db",
        registry_path=Path(__file__).parents[1] / "merchant" / "data" / "registry.json",
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="unused-test-secret",
        webhook_secret="unused-test-webhook",
        approval_secret="approval-test-secret",
        audit_memo_every=100,
    )
    service = ControlService(config, store=store)
    import control.app as control_app

    monkeypatch.setattr(control_app, "service", service)
    payloads = (
        {
            "approval_id": str(pending[0][0].order_id),
            "purchase_request_id": str(pending[0][1].request_id),
            "decision": "REJECT",
            "reason": "Requirements changed.",
        },
        {"order_id": str(pending[1][0].order_id), "approved": False},
        {
            "order_id": str(pending[2][0].order_id),
            "action": "reject",
            "reviewer": "legacy-reviewer",
        },
    )

    async def submit_payloads():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            return [
                await client.post(
                    "/approvals",
                    json=payload,
                    headers={"X-Approval-Secret": "approval-test-secret"},
                )
                for payload in payloads
            ]

    responses = asyncio.run(submit_payloads())

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert all(response.json()["state"] == "rejected" for response in responses)
    decision_events = [
        event
        for event in store.audit_events()
        if event.event_type == "order.human_decision"
    ]
    assert any(
        event.payload.get("reason") == "Requirements changed."
        for event in decision_events
    )


def test_get_order_includes_mandate_requirements_and_product(tmp_path, monkeypatch):
    merchant_data = tmp_path / "merchant-data"
    merchant_data.mkdir()
    source_data = Path(__file__).parents[1] / "merchant" / "data"
    for filename in ("shop_a.json", "shop_b.json", "shop_c.json"):
        shutil.copyfile(source_data / filename, merchant_data / filename)
    registry_path = merchant_data / "registry.json"
    shutil.copyfile(source_data / "registry.json", registry_path)
    merchant = MerchantService(
        MerchantConfig(
            data_dir=merchant_data,
            control_base_url="http://control.test",
            webhook_secret="",
        )
    )
    from merchant.app import create_app

    merchant_app = create_app(merchant)
    store = ControlStore(tmp_path / "order-details.db")
    store.initialize()
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    store.store_mandate(mandate)
    product = merchant.get_product("shop-a-laptop-16")
    quote = make_quote(
        SigningKey.generate(), product_id=product.product_id
    )
    request = make_request(mandate, quote)
    response, _ = store.reserve_purchase(
        request=request,
        mandate=mandate,
        quote=quote,
        product=product,
        evaluate=lambda _: GuardDecision(
            decision=DecisionKind.ALLOW,
            reason="All rules passed.",
            rule_breakdown=[],
        ),
    )
    assert response.order is not None
    config = ControlConfig(
        db_path=tmp_path / "order-details.db",
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="unused-test-secret",
        webhook_secret="unused-test-webhook",
        approval_secret="unused-approval-secret",
        audit_memo_every=100,
    )
    service = ControlService(
        config,
        store=store,
        http_transport=ASGITransport(app=merchant_app),
    )
    import control.app as control_app

    monkeypatch.setattr(control_app, "service", service)

    async def get_order():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            return await client.get(f"/orders/{response.order.order_id}")

    order_response = asyncio.run(get_order())
    assert order_response.status_code == 200
    body = order_response.json()
    assert body["requirements"]["category"] == mandate.category
    assert body["requirements"]["must_have"][0]["key"] == "ram_gb"
    assert body["product"]["product_id"] == product.product_id


def test_order_persists_through_approval_delivery_verdict_and_audit(
    tmp_path, monkeypatch
):
    merchant_key = SigningKey.generate()
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    product = make_product()
    quote = make_quote(
        merchant_key,
        price="150.00",
        product_id=product.product_id,
    )
    request = make_request(mandate, quote)
    db_path = tmp_path / "persistent-order.db"
    store = ControlStore(db_path)
    store.initialize()
    store.store_mandate(mandate)
    response, created = store.reserve_purchase(
        request=request,
        mandate=mandate,
        quote=quote,
        product=product,
        evaluate=lambda _: GuardDecision(
            decision=DecisionKind.ASK_HUMAN,
            reason="Human review required.",
            rule_breakdown=[],
        ),
    )
    assert created and response.order is not None
    order_id = response.order.order_id
    store.transition(order_id, OrderState.AWAITING_HUMAN)
    release_calls = []

    def merchant_handler(http_request: Request) -> Response:
        if http_request.method == "GET":
            return Response(200, json=product.model_dump(mode="json"))
        payload = json.loads(http_request.content)
        return Response(
            201,
            json={
                "merchant_order_id": "merchant-order-persisted",
                "control_order_id": payload["control_order_id"],
                "merchant_id": payload["merchant_id"],
                "product_id": payload["product_id"],
                "quote_id": payload["quote_id"],
                "status": "created",
            },
        )

    class PaymentsStub:
        async def lock(self, lock_request):
            assert lock_request.order_id == order_id
            return PaymentLockResponse(escrow_ref="confirmed-devnet-signature")

        async def memo(self, memo_request):
            return True

        async def release_payment(self, released_order_id, merchant_id):
            release_calls.append((released_order_id, merchant_id))
            return PaymentTransactionResponse(
                status="ok",
                signature="confirmed-release-signature",
                explorer_url="https://example.invalid/release",
            )

    registry_path = (
        Path(__file__).parents[1] / "merchant" / "data" / "registry.json"
    )
    config = ControlConfig(
        db_path=db_path,
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="unused-test-secret",
        webhook_secret="unused-test-webhook",
        approval_secret="approval-test-secret",
        audit_memo_every=100,
    )
    service = ControlService(
        config,
        store=store,
        http_transport=MockTransport(merchant_handler),
        payments_client=PaymentsStub(),
    )
    import control.app as control_app

    monkeypatch.setattr(control_app, "service", service)

    async def exercise_routes():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            approval = await client.post(
                "/approvals",
                json={
                    "approval_id": str(order_id),
                    "purchase_request_id": str(request.request_id),
                    "order_id": str(order_id),
                    "decision": "approve",
                },
                headers={"X-Approval-Secret": "approval-test-secret"},
            )
            assert approval.status_code == 200

            # Reload from SQLite as a restarted Control process would.
            service.store = ControlStore(db_path)
            service.store.initialize()
            order = await client.get(f"/orders/{order_id}")

            for event_name in ("order.shipped", "order.delivered"):
                await service.merchant_webhook(
                    MerchantWebhook(
                        event=event_name,
                        merchant_order_id="merchant-order-persisted",
                        control_order_id=order_id,
                        merchant_id="shop_a",
                        product_id=product.product_id,
                    )
                )

            verdict = await client.post(
                f"/orders/{order_id}/delivery-verdict",
                json={"matches_request": True, "note": "Delivery verified."},
            )
            final_order = await client.get(f"/orders/{order_id}")
            audit = await client.get("/audit")
            return approval, order, verdict, final_order, audit

    approval, order, verdict, final_order, audit = asyncio.run(exercise_routes())

    assert approval.json()["order_id"] == str(order_id)
    assert order.status_code == 200
    assert order.json()["state"] == OrderState.MERCHANT_ORDER_CREATED.value
    assert order.json()["escrow_ref"] == "confirmed-devnet-signature"
    assert order.json()["requirements"]["category"] == mandate.category
    assert order.json()["product"]["product_id"] == product.product_id
    assert verdict.status_code == 200
    assert final_order.status_code == 200
    assert final_order.json()["state"] == OrderState.DELIVERY_VERIFIED.value
    assert final_order.json()["release_signature"] == "confirmed-release-signature"
    assert final_order.json()["release_explorer_url"] == "https://example.invalid/release"
    assert release_calls == [(order_id, "shop_a")]
    assert audit.status_code == 200
    assert audit.json()["verification"]["valid"] is True
    assert any(
        event["event_type"] == "order.delivery_verdict"
        and event["payload"]["order_id"] == str(order_id)
        for event in audit.json()["events"]
    )


def test_generate_merchant_keys_updates_env_and_registry(tmp_path, capsys):
    registry_path = tmp_path / "registry.json"
    env_path = tmp_path / ".env"
    registry_path.write_text(
        json.dumps(
            {
                merchant_id: {
                    "public_key": "old-key",
                    "payout_wallet": "11111111111111111111111111111111",
                }
                for merchant_id in ("shop_a", "shop_b", "shop_c")
            }
        ),
        encoding="utf-8",
    )
    env_path.write_text("KEEP_ME=value\n", encoding="utf-8")

    generate_merchant_keys(registry_path, env_path)

    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    env_values = dict(
        line.split("=", 1)
        for line in env_path.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert env_values["KEEP_ME"] == "value"
    assert capsys.readouterr().out == ""
    for merchant_id in ("shop_a", "shop_b", "shop_c"):
        env_name = f"MERCHANT_{merchant_id.upper()}_PRIVATE_KEY_BASE64"
        seed = base64.b64decode(env_values[env_name], validate=True)
        public_key = _encoded(bytes(SigningKey(seed).verify_key))
        assert registry[merchant_id]["public_key"] == public_key


def test_generate_merchant_keys_restores_env_if_registry_commit_fails(
    tmp_path, monkeypatch
):
    registry_path = tmp_path / "registry.json"
    env_path = tmp_path / ".env"
    registry_original = json.dumps(
        {
            merchant_id: {
                "public_key": "old-key",
                "payout_wallet": "11111111111111111111111111111111",
            }
            for merchant_id in ("shop_a", "shop_b", "shop_c")
        }
    ).encode("utf-8")
    env_original = b"KEEP_ME=value\n"
    registry_path.write_bytes(registry_original)
    env_path.write_bytes(env_original)
    actual_replace = merchant_keygen._replace
    failed = False

    def fail_registry_commit(source, target):
        nonlocal failed
        if Path(target) == registry_path and not failed:
            failed = True
            raise OSError("simulated registry replacement failure")
        actual_replace(source, target)

    monkeypatch.setattr(merchant_keygen, "_replace", fail_registry_commit)
    with pytest.raises(OSError, match="simulated registry"):
        generate_merchant_keys(registry_path, env_path)

    assert registry_path.read_bytes() == registry_original
    assert env_path.read_bytes() == env_original


def test_devnet_setup_refuses_to_replace_missing_registered_keypair(
    tmp_path, monkeypatch
):
    from scripts import run_devnet_setup

    keys_dir = tmp_path / "payments" / ".keys"
    monkeypatch.setattr(run_devnet_setup, "KEYS_DIR", keys_dir)

    with pytest.raises(RuntimeError, match="restore the matching secret file"):
        run_devnet_setup.load_or_create_keypair(
            "payer",
            registered_public_key="registered-payer-public-key",
        )

    assert not keys_dir.exists()


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.10"])
@pytest.mark.parametrize("secret", ["", DEFAULT_APPROVAL_SECRET])
def test_non_loopback_control_requires_non_default_approval_secret(
    monkeypatch, host, secret
):
    monkeypatch.setenv("CONTROL_HOST", host)
    monkeypatch.setenv("CONTROL_APPROVAL_SECRET", secret)

    with pytest.raises(ValueError, match="non-default CONTROL_APPROVAL_SECRET"):
        load_config()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "[::1]"])
def test_loopback_control_allows_development_approval_secret(monkeypatch, host):
    monkeypatch.setenv("CONTROL_HOST", host)
    monkeypatch.setenv("CONTROL_APPROVAL_SECRET", "")

    assert load_config().approval_secret == DEFAULT_APPROVAL_SECRET


def test_non_loopback_control_accepts_custom_approval_secret(monkeypatch):
    monkeypatch.setenv("CONTROL_HOST", "0.0.0.0")
    monkeypatch.setenv("CONTROL_APPROVAL_SECRET", "custom-test-secret")

    assert load_config().approval_secret == "custom-test-secret"


@pytest.mark.parametrize(
    ("headers", "expected_status"),
    [(None, 401), ({"X-Approval-Secret": "wrong"}, 403)],
)
def test_approval_endpoint_rejects_missing_or_invalid_secret(
    monkeypatch, headers, expected_status
):
    import control.app as control_app

    monkeypatch.setattr(
        control_app,
        "service",
        SimpleNamespace(verify_approval_secret=lambda provided: provided == "right"),
    )

    async def send_request():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            return await client.post(
                "/approvals",
                json={
                    "order_id": str(uuid4()),
                    "action": "approve",
                    "reviewer": "test-reviewer",
                },
                headers=headers or {},
            )

    response = asyncio.run(send_request())
    assert response.status_code == expected_status


def test_allowed_purchase_locks_payment_then_creates_merchant_order(
    tmp_path, monkeypatch
):
    asyncio.run(_allowed_purchase_flow(tmp_path, monkeypatch))


def test_verified_delivery_does_not_finalize_when_payment_release_fails(
    tmp_path, monkeypatch
):
    asyncio.run(
        _allowed_purchase_flow(tmp_path, monkeypatch, release_fails=True)
    )


def test_disputed_delivery_does_not_release_payment(tmp_path, monkeypatch):
    asyncio.run(
        _allowed_purchase_flow(tmp_path, monkeypatch, delivery_matches=False)
    )


async def _allowed_purchase_flow(
    tmp_path, monkeypatch, *, release_fails=False, delivery_matches=True
):
    merchant_key = SigningKey.generate()
    merchant_seed = _encoded(bytes(merchant_key))
    merchant_data = tmp_path / "merchant-data"
    merchant_data.mkdir()
    source_data = Path(__file__).parents[1] / "merchant" / "data"
    for filename in ("shop_a.json", "shop_b.json", "shop_c.json"):
        shutil.copyfile(source_data / filename, merchant_data / filename)
    shop_a_catalog = json.loads(
        (merchant_data / "shop_a.json").read_text(encoding="utf-8")
    )
    shop_a_catalog[0]["price_gel"] = "50.00"
    (merchant_data / "shop_a.json").write_text(
        json.dumps(shop_a_catalog), encoding="utf-8"
    )
    registry = json.loads(
        (source_data / "registry.json").read_text(encoding="utf-8")
    )
    registry["shop_a"]["public_key"] = _encoded(bytes(merchant_key.verify_key))
    registry_path = merchant_data / "registry.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setenv("MERCHANT_SHOP_A_PRIVATE_KEY_BASE64", merchant_seed)

    merchant = MerchantService(
        MerchantConfig(
            data_dir=merchant_data,
            control_base_url="http://control.test",
            webhook_secret="",
        )
    )
    product = merchant.get_product("shop-a-laptop-16")
    quote = merchant.get_quote(product.product_id)

    from merchant.app import create_app

    merchant_app = create_app(merchant)
    store = ControlStore(tmp_path / "control.db")
    store.initialize()
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key)
    store.store_mandate(mandate)

    lock_calls = 0
    release_calls = []
    refund_calls = []

    class PaymentsStub:
        async def lock(self, request):
            nonlocal lock_calls
            lock_calls += 1
            assert request.amount_gel == Decimal("50.00")
            assert request.refund_at == mandate.deliver_by
            return PaymentLockResponse(escrow_ref="sandbox-escrow-1")

        async def memo(self, request):
            return True

        async def release_payment(self, order_id, merchant_id):
            release_calls.append((order_id, merchant_id))
            assert store.get_order(order_id).state == OrderState.DELIVERED
            if release_fails:
                raise PaymentsClientError("simulated release failure")
            return PaymentTransactionResponse(
                status="ok",
                signature="confirmed-release-signature",
                explorer_url="https://example.invalid/release",
            )

        async def refund_payment(self, order_id, reason):
            refund_calls.append((order_id, reason))
            assert store.get_order(order_id).state == OrderState.DELIVERY_DISPUTED
            return PaymentRefundResponse(
                status="ok",
                signature="confirmed-refund-signature",
                explorer_url="https://example.invalid/refund",
                reason=reason,
                refunded_at=datetime.now(UTC),
            )

    config = ControlConfig(
        db_path=tmp_path / "control.db",
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="configured-test-secret",
        webhook_secret="configured-test-webhook",
        approval_secret="configured-test-approval-secret",
        audit_memo_every=100,
    )
    service = ControlService(
        config,
        store=store,
        http_transport=ASGITransport(app=merchant_app),
        payments_client=PaymentsStub(),
    )
    request = PurchaseRequest(
        mandate_id=mandate.mandate_id,
        merchant_id="shop_a",
        product_id=product.product_id,
        quote_id=quote.quote_id,
    )
    response = await service.purchase(request)
    retry = await service.purchase(request)
    with pytest.raises(PurchaseRequestConflict):
        await service.purchase(request.model_copy(update={"product_id": "different"}))

    assert response.decision.decision == DecisionKind.ALLOW
    assert response.order is not None
    assert response.order.state == OrderState.MERCHANT_ORDER_CREATED
    assert response.order.escrow_ref == "sandbox-escrow-1"
    assert response.order.deliver_by == mandate.deliver_by
    assert response.order.merchant_order_id
    assert response.decision.order_id == response.order.order_id
    assert response.decision.approval_id is None
    assert retry.order is not None
    assert retry.order.order_id == response.order.order_id
    assert lock_calls == 1

    await service._transition(
        response.order.order_id, OrderState.SHIPPED, "order.shipped"
    )
    await service._transition(
        response.order.order_id, OrderState.DELIVERED, "order.delivered"
    )
    if release_fails:
        with pytest.raises(ControlServiceError, match="release failed"):
            await service.delivery_verdict(response.order.order_id, True)
        assert store.get_order(response.order.order_id).state == OrderState.DELIVERED
        assert len(release_calls) == 1
    else:
        final_order = await service.delivery_verdict(
            response.order.order_id, delivery_matches
        )
        if delivery_matches:
            assert final_order.state == OrderState.DELIVERY_VERIFIED
            assert release_calls == [(response.order.order_id, "shop_a")]
        else:
            assert final_order.state == OrderState.REFUNDED
            assert release_calls == []
            assert refund_calls == [
                (
                    response.order.order_id,
                    "Buyer rejected or disputed the delivered item.",
                )
            ]
            assert final_order.refund_signature == "confirmed-refund-signature"
            assert final_order.refund_reason
            assert store.remaining_budget(mandate) == mandate.budget_gel
            assert any(
                event.event_type == "payment.refunded"
                for event in store.audit_events(100)
            )
    assert store.verify_chain()["valid"] is True


@pytest.mark.parametrize(
    "payment_state",
    [
        OrderState.APPROVED,
        OrderState.PAYMENT_FAILED,
        OrderState.MERCHANT_ORDER_CREATED,
    ],
)
def test_refund_reconciliation_recovers_ambiguous_locks_and_releases_budget(
    tmp_path, identity, payment_state
):
    merchant_key, merchant_identity = identity
    user_key = SigningKey.generate()
    mandate = make_mandate(user_key, budget="2000.00")
    product = make_product()
    quote = make_quote(merchant_key, product_id=product.product_id)
    request = make_request(mandate, quote)
    db_path = tmp_path / "refund-reconciliation.db"
    store = ControlStore(db_path)
    store.initialize()
    response, created = store.reserve_purchase(
        request=request,
        mandate=mandate,
        quote=quote,
        product=product,
        evaluate=lambda _: GuardDecision(
            decision=DecisionKind.ALLOW,
            reason="Mandate rules passed.",
            rule_breakdown=[],
        ),
    )
    assert created and response.order is not None
    order_id = response.order.order_id
    store.transition(order_id, OrderState.APPROVED)
    if payment_state == OrderState.PAYMENT_FAILED:
        store.transition(order_id, OrderState.PAYMENT_FAILED)
    elif payment_state == OrderState.MERCHANT_ORDER_CREATED:
        store.transition(order_id, OrderState.PAYMENT_LOCKED)
        store.transition(order_id, OrderState.MERCHANT_ORDER_CREATED)

    expected_remaining = (
        mandate.budget_gel - quote.price_gel
        if payment_state != OrderState.PAYMENT_FAILED
        else mandate.budget_gel
    )
    assert store.remaining_budget(mandate) == expected_remaining

    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                merchant_identity.merchant_id: {
                    "public_key": merchant_identity.public_key,
                    "payout_wallet": merchant_identity.payout_wallet,
                }
            }
        ),
        encoding="utf-8",
    )
    config = ControlConfig(
        db_path=db_path,
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="configured-test-secret",
        webhook_secret="configured-test-webhook",
        approval_secret="configured-test-approval-secret",
        audit_memo_every=100,
    )
    service = ControlService(config, store=store)
    now = datetime.now(UTC)
    updated = asyncio.run(
        service.reconcile_refund(
            PaymentRefundEvent(
                order_id=order_id,
                signature="deadline-refund-signature",
                explorer_url="https://example.invalid/deadline-refund",
                reason="delivery_deadline",
                refunded_at=now,
            )
        )
    )

    assert updated.state == OrderState.REFUNDED
    assert updated.refund_signature == "deadline-refund-signature"
    assert updated.refund_reason == "delivery_deadline"
    assert store.remaining_budget(mandate) == mandate.budget_gel
    refund_event = next(
        event
        for event in store.audit_events(100)
        if event.event_type == "payment.refunded"
    )
    assert refund_event.payload["reason"] == "delivery_deadline"
    assert store.verify_chain()["valid"] is True


def test_payments_client_uses_internal_token_and_service_contracts(tmp_path):
    requests = []

    async def handle_request(request):
        requests.append(request)
        if request.url.path == "/lock":
            body = {
                "escrow_ref": "mock-lock-signature",
                "status": "ok",
                "signature": "mock-lock-signature",
                "explorer_url": "https://example.invalid/lock",
            }
        elif request.url.path == "/refund":
            body = {
                "status": "ok",
                "signature": "mock-refund",
                "explorer_url": "https://example.invalid/refund",
                "reason": "delivery_mismatch",
                "refunded_at": datetime.now(UTC).isoformat(),
            }
        elif request.url.path == "/verify/mock-signature":
            body = {
                "signature": "mock-signature",
                "confirmation_status": "confirmed",
            }
        else:
            body = {
                "status": "ok",
                "signature": "mock-transaction",
                "explorer_url": "https://example.invalid/transaction",
            }
        return httpx.Response(200, json=body)

    config = ControlConfig(
        db_path=tmp_path / "payments-client.db",
        registry_path=tmp_path / "registry.json",
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="shared-test-secret",
        webhook_secret="unused-test-webhook",
        approval_secret="unused-test-approval-secret",
        audit_memo_every=100,
    )
    payments = PaymentsClient(
        config, http_transport=httpx.MockTransport(handle_request)
    )
    order_id = uuid4()
    event_id = uuid4()
    refund_at = datetime.now(UTC) + timedelta(days=1)

    async def send_requests():
        lock = await payments.lock(
            PaymentLockRequest(
                order_id=order_id,
                amount_gel=Decimal("10.00"),
                payout_wallet="registered-wallet",
                refund_at=refund_at,
            )
        )
        release = await payments.release_payment(order_id, "shop_a")
        refund = await payments.refund_payment(order_id, "delivery_mismatch")
        verification = await payments.verify_transaction("mock-signature")
        memo_ok = await payments.memo(
            PaymentMemoRequest(event_id=event_id, entry_hash="a" * 64)
        )
        return lock, release, refund, verification, memo_ok

    lock, release, refund, verification, memo_ok = asyncio.run(send_requests())

    assert lock.escrow_ref == "mock-lock-signature"
    assert release == PaymentTransactionResponse(
        status="ok",
        signature="mock-transaction",
        explorer_url="https://example.invalid/transaction",
    )
    assert refund.signature == "mock-refund"
    assert refund.reason == "delivery_mismatch"
    assert verification["confirmation_status"] == "confirmed"
    assert memo_ok is True
    assert [request.url.path for request in requests] == [
        "/lock",
        "/release",
        "/refund",
        "/verify/mock-signature",
        "/memo",
    ]
    assert all(
        request.headers["X-Internal-Token"] == "shared-test-secret"
        for request in requests
    )
    assert json.loads(requests[0].content) == {
        "order_id": str(order_id),
        "amount_gel": 10.0,
        "refund_at": refund_at.isoformat(),
    }
    assert json.loads(requests[1].content) == {
        "order_id": str(order_id),
        "merchant_id": "shop_a",
    }
    assert json.loads(requests[2].content) == {
        "order_id": str(order_id),
        "reason": "delivery_mismatch",
    }


def test_payments_client_integrates_with_payments_app(tmp_path, monkeypatch):
    import payments.main as payments_app
    from solders.keypair import Keypair

    registry = {
        "decimals": 6,
        "tgel_mint": str(Keypair().pubkey()),
        "token_accounts": {
            "user": str(Keypair().pubkey()),
            "escrow": str(Keypair().pubkey()),
        },
        "merchants": {
            "shop_a": {"payout_token_account": str(Keypair().pubkey())}
        },
    }
    registry_path = tmp_path / "payments-registry.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(payments_app, "REGISTRY_PATH", registry_path)
    monkeypatch.setattr(payments_app, "DB_PATH", tmp_path / "payments.db")
    monkeypatch.setenv("PAYMENTS_HOST", "127.0.0.1")
    monkeypatch.setenv("CONTROL_PAYMENTS_SECRET", "shared-integration-secret")
    monkeypatch.delenv("INTERNAL_TOKEN", raising=False)

    class FakeSolana:
        def __init__(self):
            self.transfer_count = 0
            self.memos = []

        async def transfer_checked(self, **kwargs):
            self.transfer_count += 1
            signature = f"transfer-{self.transfer_count}"
            return {
                "status": "ok",
                "signature": signature,
                "explorer_url": f"https://example.invalid/{signature}",
            }

        async def write_memo(self, memo):
            self.memos.append(memo)
            return {
                "status": "ok",
                "signature": "memo-signature",
                "explorer_url": "https://example.invalid/memo",
            }

        async def verify_transaction(self, signature):
            return {"signature": signature}

    fake_solana = FakeSolana()
    monkeypatch.setattr(payments_app, "SolanaClient", lambda: fake_solana)
    config = ControlConfig(
        db_path=tmp_path / "unused-control.db",
        registry_path=registry_path,
        merchant_base_url="http://merchant.test",
        payments_base_url="http://payments.test",
        payments_secret="shared-integration-secret",
        webhook_secret="unused-test-webhook",
        approval_secret="unused-test-approval-secret",
        audit_memo_every=100,
    )
    order_id = uuid4()
    event_id = uuid4()

    async def exercise_integration():
        async with payments_app.app.router.lifespan_context(payments_app.app):
            client = PaymentsClient(
                config,
                http_transport=httpx.ASGITransport(app=payments_app.app),
            )
            lock = await client.lock(
                PaymentLockRequest(
                    order_id=order_id,
                    amount_gel=Decimal("10.00"),
                    payout_wallet="registered-wallet",
                )
            )
            release = await client.release_payment(order_id, "shop_a")
            memo_ok = await client.memo(
                PaymentMemoRequest(event_id=event_id, entry_hash="b" * 64)
            )
            async with AsyncClient(
                transport=ASGITransport(app=payments_app.app),
                base_url="http://payments.test",
            ) as health_client:
                health = await health_client.get("/health")
            return lock, release, memo_ok, health

    lock, release, memo_ok, health = asyncio.run(exercise_integration())

    assert lock.escrow_ref == "transfer-1"
    assert lock.signature == "transfer-1"
    assert lock.explorer_url == (
        "https://explorer.solana.com/tx/transfer-1?cluster=devnet"
    )
    assert release.signature == "transfer-2"
    assert memo_ok is True
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert fake_solana.memos == [f"audit:{'b' * 64}"]
    assert payments_app.db.get_payment(str(order_id), payments_app.DB_PATH)[
        "status"
    ] == "RELEASED"


def test_delivery_endpoint_returns_502_when_release_fails(monkeypatch):
    import control.app as control_app

    async def fail_release(order_id, matches_request, note=""):
        raise ControlServiceError("Payments escrow release failed.")

    monkeypatch.setattr(
        control_app,
        "service",
        SimpleNamespace(delivery_verdict=fail_release),
    )

    async def send_request():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            return await client.post(
                f"/orders/{uuid4()}/delivery-verdict",
                json={"matches_request": True},
            )

    response = asyncio.run(send_request())

    assert response.status_code == 502


def test_delivery_endpoint_rejects_non_loopback_without_shared_secret(monkeypatch):
    import control.app as control_app

    calls = []

    async def submit(*args):
        calls.append(args)

    monkeypatch.setattr(
        control_app,
        "service",
        SimpleNamespace(
            verify_webhook_secret=lambda provided: False,
            delivery_verdict=submit,
        ),
    )

    async def send_request():
        transport = ASGITransport(
            app=control_app.app,
            client=("198.51.100.20", 50000),
        )
        async with AsyncClient(
            transport=transport,
            base_url="http://control.test",
        ) as client:
            return await client.post(
                f"/orders/{uuid4()}/delivery-verdict",
                json={"matches_request": True},
            )

    response = asyncio.run(send_request())

    assert response.status_code == 401
    assert calls == []


def test_payment_refund_webhook_authenticates_and_reconciles(monkeypatch):
    import control.app as control_app

    now = datetime.now(UTC)
    order_id = uuid4()
    order = Order(
        order_id=order_id,
        mandate_id=uuid4(),
        merchant_id="shop_a",
        product_id="product-1",
        quote_id=uuid4(),
        price_gel=Decimal("25.00"),
        state=OrderState.REFUNDED,
        guard_decision=GuardDecision(
            decision=DecisionKind.ALLOW,
            reason="Mandate rules passed.",
            rule_breakdown=[],
        ),
        refund_signature="refund-signature",
        refund_explorer_url="https://example.invalid/refund",
        refund_reason="delivery_mismatch",
        refunded_at=now,
        created_at=now,
        updated_at=now,
    )
    reconciled = []

    async def reconcile(event):
        reconciled.append(event)
        return order

    monkeypatch.setattr(
        control_app,
        "service",
        SimpleNamespace(
            verify_payments_secret=lambda provided: provided == "payments-secret",
            reconcile_refund=reconcile,
        ),
    )

    async def send_requests():
        async with AsyncClient(
            transport=ASGITransport(app=control_app.app),
            base_url="http://control.test",
        ) as client:
            body = {
                "order_id": str(order_id),
                "signature": "refund-signature",
                "explorer_url": "https://example.invalid/refund",
                "reason": "delivery_mismatch",
                "refunded_at": now.isoformat(),
            }
            unauthorized = await client.post(
                "/webhooks/payments/refunded",
                json=body,
            )
            accepted = await client.post(
                "/webhooks/payments/refunded",
                json=body,
                headers={"X-Internal-Token": "payments-secret"},
            )
            return unauthorized, accepted

    unauthorized, accepted = asyncio.run(send_requests())

    assert unauthorized.status_code == 401
    assert accepted.status_code == 200
    assert accepted.json()["state"] == OrderState.REFUNDED.value
    assert len(reconciled) == 1
    assert reconciled[0].reason == "delivery_mismatch"


def test_merchant_get_quote_is_signed_end_to_end(tmp_path, monkeypatch):
    merchant_key = SigningKey.generate()
    merchant_seed = _encoded(bytes(merchant_key))
    merchant_data = tmp_path / "merchant-data"
    merchant_data.mkdir()
    source_data = Path(__file__).parents[1] / "merchant" / "data"
    for filename in ("shop_a.json", "shop_b.json", "shop_c.json"):
        shutil.copyfile(source_data / filename, merchant_data / filename)
    registry = json.loads(
        (source_data / "registry.json").read_text(encoding="utf-8")
    )
    registry["shop_a"]["public_key"] = _encoded(bytes(merchant_key.verify_key))
    registry_path = merchant_data / "registry.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setenv("MERCHANT_SHOP_A_PRIVATE_KEY_BASE64", merchant_seed)

    merchant = MerchantService(
        MerchantConfig(
            data_dir=merchant_data,
            control_base_url="http://control.test",
            webhook_secret="",
        )
    )
    from merchant.app import create_app

    async def fetch_quote():
        async with AsyncClient(
            transport=ASGITransport(app=create_app(merchant)),
            base_url="http://merchant.test",
        ) as client:
            return await client.post("/quotes/shop-a-laptop-16")

    response = asyncio.run(fetch_quote())
    assert response.status_code == 200
    quote = Quote.model_validate(response.json())
    assert verify_ed25519(
        registry["shop_a"]["public_key"],
        quote.signing_payload(),
        quote.merchant_signature,
    )


@pytest.mark.parametrize(
    "path",
    ["/admin/ship/not-found", "/admin/deliver/not-found"],
)
@pytest.mark.parametrize(
    ("provided_secret", "expected_status"),
    [(None, 401), ("wrong-secret", 401), ("configured-secret", 409)],
)
def test_merchant_admin_routes_require_secret_for_non_loopback(
    path, provided_secret, expected_status
):
    from merchant.app import create_app

    class MerchantStub:
        config = SimpleNamespace(admin_secret="configured-secret")

        async def set_order_status(self, order_id, target, variant="correct"):
            raise KeyError("Merchant order not found.")

    app = create_app(MerchantStub())

    async def send_request():
        headers = (
            {"X-TrustCart-Admin-Secret": provided_secret}
            if provided_secret is not None
            else {}
        )
        transport = ASGITransport(
            app=app,
            client=("198.51.100.20", 50000),
        )
        async with AsyncClient(
            transport=transport,
            base_url="http://merchant.test",
        ) as client:
            return await client.post(path, headers=headers)

    response = asyncio.run(send_request())
    assert response.status_code == expected_status


def test_merchant_admin_routes_allow_loopback_demo_without_secret():
    from merchant.app import create_app

    class MerchantStub:
        config = SimpleNamespace(admin_secret="")

        async def set_order_status(self, order_id, target, variant="correct"):
            raise KeyError("Merchant order not found.")

    app = create_app(MerchantStub())

    async def send_request():
        transport = ASGITransport(
            app=app,
            client=("127.0.0.1", 50000),
        )
        async with AsyncClient(
            transport=transport,
            base_url="http://merchant.test",
        ) as client:
            return await client.post("/admin/ship/not-found")

    response = asyncio.run(send_request())
    assert response.status_code == 409
