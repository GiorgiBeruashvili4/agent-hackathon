from __future__ import annotations

import re
from typing import Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field

from agent.gemini_schema import gemini_response_json_schema


RequirementOperator = Literal[">=", "<=", "==", "in"]
RequirementValue = str | int | float | bool | list[str]


class RequirementRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    key: str = Field(min_length=1, description="Canonical product attribute.")
    op: RequirementOperator
    value: RequirementValue


class Requirements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    category: str = Field(min_length=1)
    must_have: list[RequirementRule]
    nice_to_have: list[RequirementRule]
    budget_gel: float | None
    deliver_by: str | None
    city: str | None = None


_UNIT_PATTERN = re.compile(
    r"(?<![\w])(?P<number>\d+(?:[.,]\d+)?)\s*"
    r"(?:gb|გბ|გიგა(?:ბაიტ(?:ი|ის)?)?|giga(?:bytes?)?)(?![\w])",
    re.IGNORECASE,
)
_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?<![\w])(?:აიფონ(?:ი|ის|ს|ზე|ად)?|aifon(?:i|is|s|ze|ad)?)(?![\w])",
            re.I,
        ),
        "iPhone",
    ),
    (re.compile(r"(?<![\w])iphone(?![\w])", re.I), "iPhone"),
    (
        re.compile(
            r"(?<![\w])(?:ლეპტოპ(?:ი|ის|ს|ზე|ად)?|leptop(?:i|is|s|ze|ad)?)(?![\w])",
            re.I,
        ),
        "laptop",
    ),
    (
        re.compile(
            r"(?<![\w])(?:ნოუთბუქ(?:ი|ის|ს|ზე|ად)?|notbuk(?:i|is|s|ze|ad)?)(?![\w])",
            re.I,
        ),
        "laptop",
    ),
    (re.compile(r"(?<![\w])laptop(?![\w])", re.I), "laptop"),
    (
        re.compile(r"(?<![\w])თბილის(?:ი|ში|ის|ს|იდან|თან|ზე|ად)?(?![\w])", re.I),
        "თბილისი",
    ),
    (
        re.compile(r"(?<![\w])tbilisi(?:shi|s|dan|tan|ze|ad)?(?![\w])", re.I),
        "თბილისი",
    ),
)
_CURRENCY_PATTERN = re.compile(
    r"(?<![\w])(?P<amount>\d+(?:[.,]\d+)?)\s*"
    r"(?:₾|gel|lari|ლარი|ლარის|ლარს|ლარამდე)(?![\w])",
    re.IGNORECASE,
)
_CITY_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?<![\w])(?:თბილის(?:ი|ში|ის|ს|იდან|თან|ზე)?|"
            r"tbilisi(?:shi|s|dan|tan|ze)?)(?![\w])",
            re.I,
        ),
        "თბილისი",
    ),
    (
        re.compile(
            r"(?<![\w])(?:ბათუმ(?:ი|ში|ის|ს|იდან|თან|ზე)?|"
            r"batumi(?:shi|s|dan|tan|ze)?)(?![\w])",
            re.I,
        ),
        "ბათუმი",
    ),
    (
        re.compile(
            r"(?<![\w])(?:ქუთაის(?:ი|ში|ის|ს|იდან|თან|ზე)?|"
            r"kutaisi(?:shi|s|dan|tan|ze)?)(?![\w])",
            re.I,
        ),
        "ქუთაისი",
    ),
    (
        re.compile(
            r"(?<![\w])(?:რუსთავ(?:ი|ში|ის|ს|იდან|თან|ზე)?|"
            r"rustavi(?:shi|s|dan|tan|ze)?)(?![\w])",
            re.I,
        ),
        "რუსთავი",
    ),
    (
        re.compile(
            r"(?<![\w])(?:გორ(?:ი|ში|ის|ს|იდან|თან|ზე)?|"
            r"gori(?:shi|s|dan|tan|ze)?)(?![\w])",
            re.I,
        ),
        "გორი",
    ),
)
_IMPLIED_TBILISI_PATTERN = re.compile(
    r"(?<![\w])(?:აქ|აქვე|ჩემთან|here)(?![\w])|"
    r"ჩემს\s+(?:მისამართზე|სახლში|ადგილზე|ქალაქში)|"
    r"\b(?:to me|at my (?:address|place|home))\b",
    re.IGNORECASE,
)


def normalize_georgian_prompt(user_prompt: str) -> str:
    """Canonicalize common Georgian and transliterated product terms in user text."""
    normalized = _UNIT_PATTERN.sub(
        lambda match: f"{match.group('number').replace(',', '.')} GB",
        user_prompt,
    )
    normalized = _CURRENCY_PATTERN.sub(
        lambda match: f"{match.group('amount').replace(',', '.')} GEL",
        normalized,
    )
    for pattern, canonical in _ALIASES:
        normalized = pattern.sub(canonical, normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _ground_city(requirements: Requirements, user_prompt: str) -> Requirements:
    city = next(
        (
            canonical
            for pattern, canonical in _CITY_ALIASES
            if pattern.search(user_prompt)
        ),
        None,
    )
    if city is None and requirements.city:
        if re.search(re.escape(requirements.city), user_prompt, re.IGNORECASE):
            city = requirements.city
    if city is None and _IMPLIED_TBILISI_PATTERN.search(user_prompt):
        city = "თბილისი"
    return requirements.model_copy(update={"city": city})


async def extract_requirements(
    user_prompt: str,
    client: genai.Client,
    model: str,
) -> Requirements:
    normalized_prompt = normalize_georgian_prompt(user_prompt)
    config = types.GenerateContentConfig(
        temperature=0.1,
        response_mime_type="application/json",
        response_json_schema=gemini_response_json_schema(Requirements),
        system_instruction=(
            "Extract only product requirements explicitly stated or clearly implied by "
            "the user's message. This call receives only user-authored text; do not invent "
            "specifications, prices, delivery dates, or cities. Use canonical attribute "
            "keys such as ram_gb, storage_gb, brand, and screen_size_in. Express size "
            "values such as 16 GB as numeric values in GB. Return null for absent budget, "
            "delivery date, or city. Use Georgian city names when a city is stated."
        ),
    )
    response = await client.aio.models.generate_content(
        model=model,
        contents=normalized_prompt,
        config=config,
    )
    parsed = response.parsed
    if parsed is None:
        if not response.text:
            raise ValueError("Gemini returned no structured requirements.")
        parsed = Requirements.model_validate_json(response.text)
    requirements = Requirements.model_validate(parsed)
    return _ground_city(requirements, normalized_prompt)
