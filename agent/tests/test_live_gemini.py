from __future__ import annotations

import asyncio
import os

import pytest
from google import genai

from agent.requirements import Requirements, extract_requirements


@pytest.mark.live_gemini
def test_live_gemini_extracts_georgian_requirements() -> None:
    if os.getenv("RUN_LIVE_GEMINI") != "1":
        pytest.skip("Set RUN_LIVE_GEMINI=1 to enable the live Gemini smoke test.")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        pytest.fail("GEMINI_API_KEY is required when RUN_LIVE_GEMINI=1.")

    async def extract() -> Requirements:
        client = genai.Client(api_key=api_key)
        try:
            return await extract_requirements(
                "მინდა შევიძინო ლეპტოპი მინიმუმ 16GB RAM-ით, თბილისში",
                client,
                os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            )
        finally:
            await client.aio.aclose()

    requirements = asyncio.run(extract())
    ram_rule = next(
        (
            rule
            for rule in requirements.must_have
            if rule.key == "ram_gb" and rule.op == ">="
        ),
        None,
    )

    assert requirements.category.casefold() == "laptop"
    assert requirements.city == "თბილისი"
    assert ram_rule is not None
    assert isinstance(ram_rule.value, (int, float))
    assert ram_rule.value >= 16
