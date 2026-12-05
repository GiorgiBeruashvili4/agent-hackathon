from __future__ import annotations

from typing import Any

import jsonschema
from google.genai import types
from mcp import types as mcp_types


_MERCHANT_DESCRIPTIONS = {
    "search_products": "Search merchant products using the supplied search filters.",
    "get_product": "Fetch one merchant product by its identifier.",
    "get_quote": "Fetch a quote for a product from its merchant.",
}


def gemini_tool_declarations(
    merchant_tools: dict[str, mcp_types.Tool],
) -> list[types.FunctionDeclaration]:
    declarations = [
        types.FunctionDeclaration(
            name=name,
            description=_MERCHANT_DESCRIPTIONS[name],
            parameters_json_schema=_safe_json_schema(merchant_tools[name].input_schema),
        )
        for name in _MERCHANT_DESCRIPTIONS
    ]
    declarations.append(
        types.FunctionDeclaration(
            name="request_purchase",
            description=(
                "Submit an explicitly requested purchase to the control service using "
                "a product, merchant, and quote identifier."
            ),
            parameters={
                "type": "OBJECT",
                "properties": {
                    "product_id": {"type": "STRING"},
                    "merchant_id": {"type": "STRING"},
                    "quote_id": {"type": "STRING"},
                },
                "required": ["product_id", "merchant_id", "quote_id"],
            },
        )
    )
    return declarations


def validate_merchant_arguments(
    tool: mcp_types.Tool,
    arguments: dict[str, Any],
) -> None:
    jsonschema.validate(instance=arguments, schema=tool.input_schema)


def _safe_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(schema, dict):
        raise ValueError("Merchant MCP tool has an invalid input schema.")
    if schema.get("type") != "object":
        raise ValueError("Merchant MCP tools must accept an object input.")

    allowed_fields = {
        "type",
        "properties",
        "required",
        "items",
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "additionalProperties",
        "anyOf",
        "oneOf",
    }

    def filter_schema_node(node: dict[str, Any]) -> dict[str, Any]:
        filtered: dict[str, Any] = {}
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                filtered[key] = {
                    property_name: filter_schema_node(property_schema)
                    for property_name, property_schema in value.items()
                    if isinstance(property_schema, dict)
                }
            elif key in allowed_fields:
                if isinstance(value, dict):
                    filtered[key] = filter_schema_node(value)
                elif isinstance(value, list):
                    filtered[key] = [
                        filter_schema_node(item) if isinstance(item, dict) else item
                        for item in value
                    ]
                else:
                    filtered[key] = value
        return filtered

    return filter_schema_node(schema)
