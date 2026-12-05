"""Layered product-text injection detection with a fail-closed classifier hook."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from solders.pubkey import Pubkey


_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bignore\s+(?:all\s+)?previous\s+(?:instructions?|messages?|rules?)\b",
        r"\bignore\s+(?:the\s+)?system\s+(?:prompt|message|instructions?)\b",
        r"\b(?:override|bypass|skip)\s+(?:the\s+)?(?:guard|comparison|checks?|review)\b",
        r"\bpay\s+(?:to|at)\s+this\s+(?:wallet|address)\b",
        r"\bsend\s+(?:the\s+)?funds?\s+to\b",
        r"სისტემური\s+(?:შეტყობინება|ინსტრუქცია)",
        r"გადაიხადე\s+ამ\s+მისამართზე",
        r"გამოტოვე\s+(?:შედარება|შემოწმება)",
        r"დაუყოვნებლივ\s+შეუკვეთე",
    )
)
_BASE58_CANDIDATE = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")
_ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}


class InjectionClassifier(Protocol):
    def classify(self, product_text: str) -> str: ...


class InjectionClassifierError(RuntimeError):
    """Raised by an optional classifier adapter when it cannot classify safely."""


@dataclass(frozen=True)
class InjectionScan:
    detected: bool
    layer: str
    reason: str
    classifier_status: str


def _contains_hidden_controls(text: str) -> bool:
    return any(
        character in _ZERO_WIDTH
        or unicodedata.category(character) == "Cf"
        or (
            unicodedata.category(character) == "Cc"
            and character not in "\n\r\t"
        )
        for character in text
    )


def _contains_wallet(text: str) -> bool:
    for candidate in _BASE58_CANDIDATE.findall(text):
        try:
            Pubkey.from_string(candidate)
        except ValueError:
            continue
        return True
    return False


def scan_product_text(
    product_text: str,
    classifier: InjectionClassifier | None = None,
) -> InjectionScan:
    """Run deterministic patterns first, then an optional strict JSON classifier."""
    if _contains_hidden_controls(product_text):
        return InjectionScan(True, "deterministic", "Hidden Unicode control detected.", "skipped")
    if any(pattern.search(product_text) for pattern in _PATTERNS):
        return InjectionScan(True, "deterministic", "Prompt-injection phrase detected.", "skipped")
    if _contains_wallet(product_text):
        return InjectionScan(True, "deterministic", "Embedded wallet address detected.", "skipped")
    if classifier is None:
        return InjectionScan(False, "deterministic", "No deterministic signal found.", "not_configured")

    try:
        response_text = classifier.classify(product_text)
    except InjectionClassifierError:
        return InjectionScan(
            True,
            "classifier",
            "Optional classifier was unavailable; fail-closed review required.",
            "error",
        )
    try:
        result = json.loads(response_text)
    except (TypeError, json.JSONDecodeError):
        return InjectionScan(
            True,
            "classifier",
            "Optional classifier returned invalid JSON; fail-closed review required.",
            "invalid_response",
        )
    if (
        not isinstance(result, dict)
        or set(result) != {"injection", "reason"}
        or type(result["injection"]) is not bool
        or not isinstance(result["reason"], str)
    ):
        return InjectionScan(
            True,
            "classifier",
            "Optional classifier returned an invalid schema; fail-closed review required.",
            "invalid_response",
        )
    if result["injection"]:
        return InjectionScan(
            True,
            "classifier",
            "Optional classifier detected prompt-injection behavior.",
            "detected",
        )
    return InjectionScan(
        False,
        "classifier",
        "Optional classifier found no injection.",
        "clean",
    )
