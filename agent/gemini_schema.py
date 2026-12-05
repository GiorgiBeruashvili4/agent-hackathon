from __future__ import annotations

from typing import Any

from pydantic import BaseModel


_SUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "$anchor",
        "$defs",
        "$id",
        "$ref",
        "anyOf",
        "description",
        "enum",
        "format",
        "items",
        "maxItems",
        "maximum",
        "minItems",
        "minimum",
        "oneOf",
        "prefixItems",
        "properties",
        "propertyOrdering",
        "required",
        "title",
        "type",
    }
)


def gemini_response_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Build the supported JSON Schema subset used by Gemini structured output."""

    def sanitize(node: Any) -> Any:
        if isinstance(node, list):
            return [sanitize(item) for item in node]
        if not isinstance(node, dict):
            return node

        result: dict[str, Any] = {}
        for key, value in node.items():
            if key not in _SUPPORTED_SCHEMA_KEYS:
                continue
            if key in {"$defs", "properties"} and isinstance(value, dict):
                result[key] = {
                    name: sanitize(schema) for name, schema in value.items()
                }
            elif key in {"anyOf", "oneOf", "prefixItems"} and isinstance(
                value, list
            ):
                result[key] = [sanitize(schema) for schema in value]
            elif key == "items" and isinstance(value, dict):
                result[key] = sanitize(value)
            else:
                result[key] = value
        return result

    return sanitize(model.model_json_schema())
