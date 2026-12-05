from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter

from contracts.models import (
    AuditEvent,
    GuardDecision,
    Mandate,
    Order,
    OrderState,
    Product,
    PurchaseRequest,
    Quote,
)


SCHEMA_MODELS = (
    AuditEvent,
    GuardDecision,
    Mandate,
    Order,
    Product,
    PurchaseRequest,
    Quote,
)


def main() -> None:
    schema_directory = Path(__file__).parent / "schemas"
    schema_directory.mkdir(exist_ok=True)

    for model in SCHEMA_MODELS:
        schema_path = schema_directory / f"{model.__name__}.schema.json"
        schema_path.write_text(
            json.dumps(model.model_json_schema(), indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {schema_path}")

    order_state_path = schema_directory / "OrderState.schema.json"
    order_state_path.write_text(
        json.dumps(TypeAdapter(OrderState).json_schema(), indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {order_state_path}")


if __name__ == "__main__":
    main()
