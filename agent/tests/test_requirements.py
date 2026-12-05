from __future__ import annotations

import unittest
from typing import Any

from pydantic import ValidationError

from agent.requirements import (
    RequirementRule,
    Requirements,
    extract_requirements,
    normalize_georgian_prompt,
)
from agent.gemini_schema import gemini_response_json_schema


class _FakeModels:
    def __init__(self, parsed: Requirements) -> None:
        self.parsed = parsed
        self.calls: list[dict[str, Any]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return type("Response", (), {"parsed": self.parsed, "text": None})()


class _FakeClient:
    def __init__(self, parsed: Requirements) -> None:
        self.aio = type("Aio", (), {"models": _FakeModels(parsed)})()


class RequirementsTests(unittest.IsolatedAsyncioTestCase):
    def test_normalizes_georgian_specs_and_transliterations(self) -> None:
        self.assertEqual(
            normalize_georgian_prompt(
                "აიფონი 16 გიგა, aifoni 16GB, leptopi 16 გბ და ლეპტოპი"
            ),
            "iPhone 16 GB, iPhone 16 GB, laptop 16 GB და laptop",
        )

    async def test_structured_extraction_uses_only_normalized_user_prompt(self) -> None:
        parsed = Requirements(
            category="phone",
            must_have=[RequirementRule(key="ram_gb", op=">=", value=16)],
            nice_to_have=[],
            budget_gel=None,
            deliver_by=None,
            city="ქუთაისი",
        )
        client = _FakeClient(parsed)

        result = await extract_requirements(
            "მინდა აიფონი 16 გიგა",
            client,  # type: ignore[arg-type]
            "test-model",
        )

        call = client.aio.models.calls[0]
        self.assertEqual(call["contents"], "მინდა iPhone 16 GB")
        schema = gemini_response_json_schema(Requirements)
        self.assertIsNone(call["config"].response_schema)
        self.assertEqual(call["config"].response_json_schema, schema)
        self.assertIn(
            {"items": {"type": "string"}, "type": "array"},
            schema["$defs"]["RequirementRule"]["properties"]["value"]["anyOf"],
        )

        def assert_no_additional_properties(value: Any) -> None:
            if isinstance(value, dict):
                self.assertNotIn("additionalProperties", value)
                for nested in value.values():
                    assert_no_additional_properties(nested)
            elif isinstance(value, list):
                for nested in value:
                    assert_no_additional_properties(nested)

        assert_no_additional_properties(schema)
        self.assertEqual(call["config"].response_mime_type, "application/json")
        self.assertIsNone(result.city)

    async def test_city_is_grounded_or_defaults_to_tbilisi_when_implied(self) -> None:
        no_city = Requirements(
            category="laptop",
            must_have=[],
            nice_to_have=[],
            budget_gel=None,
            deliver_by=None,
        )
        direct = await extract_requirements(
            "მომიტანე თბილისში",
            _FakeClient(no_city),  # type: ignore[arg-type]
            "test-model",
        )
        implied = await extract_requirements(
            "მომიტანე აქ",
            _FakeClient(no_city),  # type: ignore[arg-type]
            "test-model",
        )

        self.assertEqual(direct.city, "თბილისი")
        self.assertEqual(implied.city, "თბილისი")

    def test_schema_rejects_unknown_fields_and_operators(self) -> None:
        with self.assertRaises(ValidationError):
            Requirements(
                category="phone",
                must_have=[],
                nice_to_have=[],
                budget_gel=None,
                deliver_by=None,
                merchant_claim="do not include",
            )
        with self.assertRaises(ValidationError):
            RequirementRule(key="ram_gb", op=">", value=16)

