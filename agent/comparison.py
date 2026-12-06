from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from agent.requirements import RequirementRule, Requirements


ComparisonOutcome = Literal["match", "mismatch", "contradiction", "unverified"]

_GEORGIAN_LABELS = {
    "brand": "ბრენდი",
    "ram_gb": "ოპერატიული მეხსიერება (GB)",
    "storage_gb": "შიდა მეხსიერება (GB)",
    "screen_size_in": "ეკრანის ზომა (ინჩი)",
    "battery_mah": "ბატარეის ტევადობა (mAh)",
}
_SPEC_ALIASES = {
    "ram_gb": {"ram_gb", "ram", "memory_gb", "memory", "ოპერატიული მეხსიერება"},
    "storage_gb": {
        "storage_gb",
        "storage",
        "internal_storage",
        "capacity_gb",
        "შიდა მეხსიერება",
    },
    "screen_size_in": {"screen_size_in", "screen_size", "display_size", "ეკრანის ზომა"},
    "brand": {"brand", "manufacturer", "ბრენდი"},
}
_GB_VALUE_PATTERN = re.compile(
    r"(?<![\d.])(?P<value>\d+(?:[.,]\d+)?)\s*(?:GB|გბ)\b",
    re.IGNORECASE,
)


class RequirementComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label_ge: str
    op: str
    requested_value: Any
    title_value: Any | None
    spec_value: Any | None
    outcome: ComparisonOutcome
    outcome_ge: str
    explanation_ge: str


class ProductComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: str | None
    merchant_id: str | None
    title: str
    price_gel: str | int | float | None = None
    available: bool | None
    must_have: list[RequirementComparison]


class AgentReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reasoning: str
    comparison_table: list[ProductComparison]
    selected_product_id: str | None = None
    purchase_request: dict[str, Any] | None = None


def candidate_from_records(
    search_record: dict[str, Any],
    detail_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = dict(search_record)
    if detail_record is not None:
        merged.update(detail_record)
    product_id = _first(merged, "product_id", "productId", "id")
    merchant_id = _first(merged, "merchant_id", "merchantId")
    title = _first(merged, "title", "name", "product_name", "productName")
    specs = _first(merged, "specs", "specifications", "attributes")
    search_availability = _availability(search_record)
    detail_availability = _availability(detail_record or {})
    available = (
        False
        if record_is_out_of_stock(search_record)
        or record_is_out_of_stock(detail_record or {})
        else detail_availability
        if detail_availability is not None
        else search_availability
    )
    return {
        "product_id": str(product_id) if product_id is not None else None,
        "merchant_id": str(merchant_id) if merchant_id is not None else None,
        "title": str(title) if title is not None else "",
        "price_gel": _price_value(_first(merged, "price_gel", "price")),
        "available": available,
        "specs": _normalize_specs(specs, merged),
    }


def build_comparison_table(
    candidates: list[dict[str, Any]],
    requirements: Requirements,
) -> list[ProductComparison]:
    rows: list[ProductComparison] = []
    for candidate in candidates:
        requirement_rows = [
            _compare_requirement(
                rule,
                str(candidate.get("title", "")),
                candidate.get("specs", {}),
            )
            for rule in requirements.must_have
        ]
        rows.append(
            ProductComparison(
                product_id=candidate.get("product_id"),
                merchant_id=candidate.get("merchant_id"),
                title=str(candidate.get("title", "")),
                price_gel=candidate.get("price_gel"),
                available=candidate.get("available"),
                must_have=requirement_rows,
            )
        )
    return rows


def build_agent_reply(
    comparisons: list[ProductComparison],
    purchase_request: dict[str, Any] | None = None,
    reasoning_notes: list[str] | None = None,
) -> AgentReply:
    eligible = [
        candidate
        for candidate in comparisons
        if candidate.available is not False
        and all(row.outcome == "match" for row in candidate.must_have)
    ]
    selected = None
    if purchase_request:
        selected = next(
            (
                candidate
                for candidate in eligible
                if candidate.product_id == purchase_request.get("product_id")
            ),
            None,
        )
    elif len(eligible) == 1:
        selected = eligible[0]
    if purchase_request:
        status = purchase_request.get("status")
        status_text = {
            "pending_approval": "დამტკიცებას ელოდება",
            "approved": "დამტკიცდა",
            "rejected": "უარყოფილია",
            "denied": "Guard-ის მიერ უარყოფილია",
            "ask_human": "ადამიანის გადაწყვეტილებას ელოდება",
            "cancelled": "გაუქმებულია",
        }.get(str(status), "გაიგზავნა კონტროლის სერვისში")
        reasoning = f"შესყიდვის მოთხოვნა კონტროლის სერვისში {status_text}."
    elif selected is not None and selected.must_have:
        reasoning = (
            f"„{selected.title}“ აკმაყოფილებს დადასტურებულ სავალდებულო მოთხოვნებს."
        )
    elif selected is not None:
        reasoning = (
            f"სავალდებულო მოთხოვნები მითითებული არ არის; შესადარებლად ხელმისაწვდომია "
            f"„{selected.title}“."
        )
    elif len(eligible) > 1:
        reasoning = (
            f"მოთხოვნებს {len(eligible)} პროდუქტი აკმაყოფილებს; "
            "აირჩიე სასურველი ვარიანტი შესყიდვის მოთხოვნამდე."
        )
    elif comparisons and all(candidate.available is False for candidate in comparisons):
        reasoning = "მოძიებული ყველა პროდუქტი მარაგში აღარ არის."
    elif comparisons:
        reasoning = (
            "სავალდებულო მოთხოვნებთან სრული შესაბამისობა ვერ დადასტურდა; "
            "შედარების ცხრილში ნაჩვენებია შეუსაბამობები და დაუდასტურებელი მონაცემები."
        )
    else:
        reasoning = "მოთხოვნებთან შესადარებელი პროდუქტი ვერ მოიძებნა."
    if reasoning_notes:
        reasoning = f"{reasoning} {' '.join(reasoning_notes)}"
    return AgentReply(
        reasoning=reasoning,
        comparison_table=comparisons,
        selected_product_id=selected.product_id if selected else None,
        purchase_request=purchase_request,
    )


def _compare_requirement(
    requirement: RequirementRule,
    title: str,
    specs: dict[str, Any],
) -> RequirementComparison:
    title_value = _title_value(title, requirement)
    spec_value = _spec_value(specs, requirement.key)
    if title_value is not None and spec_value is not None and not _values_equal(
        title_value, spec_value
    ):
        outcome: ComparisonOutcome = "contradiction"
        outcome_ge = "წინააღმდეგობა"
        explanation = (
            f"სათაურში მითითებულია „{title_value}“, ხოლო სპეციფიკაციაში "
            f"„{spec_value}“."
        )
    else:
        observed = spec_value if spec_value is not None else title_value
        if observed is None:
            outcome = "unverified"
            outcome_ge = "დაუდასტურებელია"
            explanation = "სათაურსა და სპეციფიკაციებში შესაბამისი მონაცემი ვერ მოიძებნა."
        elif spec_value is None and title_value is not None and _satisfies(
            title_value, requirement
        ):
            outcome = "unverified"
            outcome_ge = "დაუდასტურებელია"
            explanation = (
                f"სათაურში მითითებულია „{title_value}“, მაგრამ სპეციფიკაციაში "
                "მოთხოვნა დადასტურებული არ არის."
            )
        elif _satisfies(observed, requirement):
            outcome = "match"
            outcome_ge = "შესაბამისია"
            explanation = "მითითებული მონაცემი სავალდებულო მოთხოვნას აკმაყოფილებს."
        else:
            outcome = "mismatch"
            outcome_ge = "არ შეესაბამება"
            explanation = "მითითებული მონაცემი სავალდებულო მოთხოვნას არ აკმაყოფილებს."

    return RequirementComparison(
        key=requirement.key,
        label_ge=_GEORGIAN_LABELS.get(requirement.key, requirement.key),
        op=requirement.op,
        requested_value=requirement.value,
        title_value=title_value,
        spec_value=spec_value,
        outcome=outcome,
        outcome_ge=outcome_ge,
        explanation_ge=explanation,
    )


def _first(source: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = source.get(name)
        if value is not None:
            return value
    return None


def _price_value(value: Any) -> str | int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        return value
    return None


def _availability(source: dict[str, Any]) -> bool | None:
    normalized_source = {str(key).casefold(): value for key, value in source.items()}
    explicit_values: list[bool] = []
    for key in ("in_stock", "instock", "available", "is_available", "isavailable"):
        value = normalized_source.get(key)
        if isinstance(value, bool):
            explicit_values.append(value)
        elif isinstance(value, (int, float)) and value in {0, 1}:
            explicit_values.append(bool(value))
        if isinstance(value, str):
            normalized = value.casefold().replace("-", "_").replace(" ", "_")
            if normalized in {"false", "no", "unavailable", "out_of_stock", "sold_out"}:
                explicit_values.append(False)
            if normalized in {"true", "yes", "available", "in_stock"}:
                explicit_values.append(True)
    if False in explicit_values:
        return False
    if True in explicit_values:
        return True
    quantity = _first(
        normalized_source,
        "stock_quantity",
        "stockquantity",
        "inventory_count",
        "stock",
    )
    if isinstance(quantity, (int, float)) and quantity <= 0:
        return False
    status = _first(
        normalized_source,
        "status",
        "availability",
        "stock_status",
        "stockstatus",
        "stock",
    )
    if isinstance(status, str):
        normalized_status = status.casefold().replace("-", "_").replace(" ", "_")
        if normalized_status in {"out_of_stock", "unavailable", "sold_out"}:
            return False
        if normalized_status in {"in_stock", "available"}:
            return True
    return None


def record_is_out_of_stock(value: Any) -> bool:
    if isinstance(value, list):
        return any(record_is_out_of_stock(item) for item in value)
    if not isinstance(value, dict):
        return False
    if _availability(value) is False:
        return True
    return any(
        record_is_out_of_stock(value[key])
        for key in (
            "product",
            "products",
            "items",
            "results",
            "data",
            "result",
            "quote",
            "stock",
            "inventory",
        )
        if key in value
    )


def _normalize_specs(specs: Any, source: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    if isinstance(specs, dict):
        _flatten_specs(specs, normalized)
    elif isinstance(specs, list):
        for item in specs:
            if isinstance(item, dict):
                key = _first(item, "key", "name", "label")
                value = _first(item, "value", "val")
                if key is not None and value is not None:
                    normalized[str(key)] = value
    for key in (
        "ram_gb",
        "ram",
        "memory_gb",
        "storage_gb",
        "storage",
        "brand",
        "screen_size_in",
        "battery_mah",
    ):
        if key in source and key not in normalized:
            normalized[key] = source[key]
    return normalized


def _flatten_specs(specs: dict[str, Any], result: dict[str, Any]) -> None:
    for key, value in specs.items():
        if isinstance(value, dict):
            _flatten_specs(value, result)
        else:
            result[str(key)] = value


def _title_value(title: str, requirement: RequirementRule) -> Any | None:
    key = requirement.key.casefold()
    if key in {"ram_gb", "storage_gb"}:
        label = (
            r"(?:RAM|DDR|ოპერატიული(?:\s+მეხსიერება)?)"
            if key == "ram_gb"
            else r"(?:storage|ROM|შიდა\s+მეხსიერება)"
        )
        labeled_value = re.search(
            rf"(?P<value>\d+(?:[.,]\d+)?)\s*(?:GB|გბ)\s*{label}\b|"
            rf"{label}\s*(?P<value_after>\d+(?:[.,]\d+)?)\s*(?:GB|გბ)\b",
            title,
            re.IGNORECASE,
        )
        if labeled_value:
            return _number(
                labeled_value.group("value") or labeled_value.group("value_after")
            )
        values = list(_GB_VALUE_PATTERN.finditer(title))
        if len(values) == 1:
            return _number(values[0].group("value"))
    if key == "screen_size_in":
        match = re.search(
            r"(?P<value>\d+(?:[.,]\d+)?)\s*(?:inch|inches|in|\"|″)",
            title,
            re.IGNORECASE,
        )
        if match:
            return _number(match.group("value"))
    if key == "battery_mah":
        match = re.search(
            r"(?P<value>\d+(?:[.,]\d+)?)\s*(?:mAh|მაჰ)",
            title,
            re.IGNORECASE,
        )
        if match:
            return _number(match.group("value"))
    if key == "brand" and isinstance(requirement.value, str):
        if requirement.value.casefold() in title.casefold():
            return requirement.value
    if isinstance(requirement.value, str) and requirement.value.casefold() in title.casefold():
        return requirement.value
    return None


def _spec_value(specs: dict[str, Any], key: str) -> Any | None:
    aliases = _SPEC_ALIASES.get(key.casefold(), {key.casefold()})
    for spec_key, value in specs.items():
        if str(spec_key).casefold() in aliases:
            return value
    return None


def _satisfies(value: Any, requirement: RequirementRule) -> bool:
    if requirement.op == "in":
        allowed = requirement.value if isinstance(requirement.value, list) else [requirement.value]
        return any(_values_equal(value, option) for option in allowed)
    expected = requirement.value
    if requirement.op in {">=", "<="}:
        actual_number = _number(value)
        expected_number = _number(expected)
        if actual_number is None or expected_number is None:
            return False
        return (
            actual_number >= expected_number
            if requirement.op == ">="
            else actual_number <= expected_number
        )
    return _values_equal(value, expected)


def _values_equal(left: Any, right: Any) -> bool:
    left_number = _strict_number(left)
    right_number = _strict_number(right)
    if left_number is not None and right_number is not None:
        return left_number == right_number
    return str(left).casefold() == str(right).casefold()


def _strict_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.fullmatch(
        r"\s*(\d+(?:[.,]\d+)?)\s*(?:GB|გბ|inch|in|mAh)?\s*",
        str(value),
        re.IGNORECASE,
    )
    return float(match.group(1).replace(",", ".")) if match else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"\d+(?:[.,]\d+)?", str(value))
    return float(match.group().replace(",", ".")) if match else None
