from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from mcp import types as mcp_types

from agent.merchant import (
    MerchantToolError,
    call_merchant_tool,
    merchant_session,
)


class _FakeToolSession:
    def __init__(self, result: mcp_types.CallToolResult) -> None:
        self.result = result

    async def call_tool(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
    ) -> mcp_types.CallToolResult:
        return self.result


def test_call_merchant_tool_reads_camel_case_result_fields() -> None:
    async def run() -> dict[str, Any]:
        result = mcp_types.CallToolResult(
            content=[],
            structuredContent={"product_id": "p-1"},
            isError=False,
        )
        return await call_merchant_tool(
            _FakeToolSession(result),  # type: ignore[arg-type]
            "get_product",
            {"product_id": "p-1"},
        )

    assert asyncio.run(run()) == {"product_id": "p-1"}


def test_call_merchant_tool_preserves_bounded_is_error_detail() -> None:
    async def run() -> None:
        result = mcp_types.CallToolResult(
            content=[
                mcp_types.TextContent(
                    type="text",
                    text="Error executing tool get_quote: Merchant signing key is not configured.",
                )
            ],
            isError=True,
        )
        await call_merchant_tool(
            _FakeToolSession(result),  # type: ignore[arg-type]
            "get_quote",
            {"product_id": "p-1"},
        )

    with pytest.raises(
        MerchantToolError,
        match="Merchant tool failed: get_quote: Merchant signing key is not configured.",
    ):
        asyncio.run(run())


def test_merchant_session_accepts_streamable_http_extra_values_and_duration() -> None:
    captured: dict[str, Any] = {}

    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def initialize(self) -> None:
            return None

    @asynccontextmanager
    async def fake_streamable_http_client(url: str):
        assert url == "http://merchant.local/mcp"
        yield "read-stream", "write-stream", object()

    def fake_client_session(
        read_stream: Any,
        write_stream: Any,
        *,
        read_timeout_seconds: timedelta,
    ) -> FakeSession:
        captured["streams"] = (read_stream, write_stream)
        captured["timeout"] = read_timeout_seconds
        return FakeSession()

    async def run() -> None:
        with (
            patch(
                "agent.merchant.streamable_http_client",
                fake_streamable_http_client,
            ),
            patch("agent.merchant.ClientSession", fake_client_session),
        ):
            async with merchant_session("http://merchant.local/mcp"):
                pass

    asyncio.run(run())

    assert captured["streams"] == ("read-stream", "write-stream")
    assert captured["timeout"] == timedelta(seconds=10)
