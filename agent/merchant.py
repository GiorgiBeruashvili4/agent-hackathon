from __future__ import annotations

import asyncio
import html
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from mcp import types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


MERCHANT_TOOL_NAMES = ("search_products", "get_product", "get_quote")
MERCHANT_TIMEOUT_SECONDS = 10.0


class MerchantToolError(RuntimeError):
    def __init__(self, message: str, *, out_of_stock: bool = False) -> None:
        super().__init__(message)
        self.out_of_stock = out_of_stock


@asynccontextmanager
async def merchant_session(url: str) -> AsyncGenerator[ClientSession, None]:
    async with streamable_http_client(url) as (read_stream, write_stream, *_):
        async with ClientSession(
            read_stream,
            write_stream,
            read_timeout_seconds=timedelta(seconds=MERCHANT_TIMEOUT_SECONDS),
        ) as session:
            await asyncio.wait_for(
                session.initialize(),
                timeout=MERCHANT_TIMEOUT_SECONDS,
            )
            yield session


async def discover_merchant_tools(
    session: ClientSession,
) -> dict[str, mcp_types.Tool]:
    result = await asyncio.wait_for(
        session.list_tools(),
        timeout=MERCHANT_TIMEOUT_SECONDS,
    )
    discovered = {tool.name: tool for tool in result.tools}
    missing = set(MERCHANT_TOOL_NAMES) - discovered.keys()
    if missing:
        raise MerchantToolError(
            f"Merchant MCP server is missing required tools: {', '.join(sorted(missing))}"
        )
    return {
        name: discovered[name]
        for name in MERCHANT_TOOL_NAMES
    }


async def call_merchant_tool(
    session: ClientSession,
    name: str,
    arguments: dict[str, Any],
) -> Any:
    result = await asyncio.wait_for(
        session.call_tool(name=name, arguments=arguments),
        timeout=MERCHANT_TIMEOUT_SECONDS,
    )
    if result.isError:
        text = "\n".join(
            item.text
            for item in result.content
            if isinstance(item, mcp_types.TextContent)
        )
        out_of_stock = _is_out_of_stock_response(result.structuredContent) or any(
            marker in text.casefold()
            for marker in (
                "out of stock",
                "out_of_stock",
                "sold out",
                "sold_out",
                "მარაგში არ არის",
            )
        )
        detail = " ".join(text.split())
        error_prefix = f"Error executing tool {name}:"
        if detail.startswith(error_prefix):
            detail = detail[len(error_prefix):].strip()
        message = f"Merchant tool failed: {name}"
        if detail:
            message = f"{message}: {detail[:240]}"
        raise MerchantToolError(
            message,
            out_of_stock=out_of_stock,
        )
    if result.structuredContent is not None:
        return result.structuredContent

    text_parts = [
        item.text
        for item in result.content
        if isinstance(item, mcp_types.TextContent)
    ]
    text = "\n".join(text_parts)
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


def _is_out_of_stock_response(value: Any) -> bool:
    if isinstance(value, list):
        return any(_is_out_of_stock_response(item) for item in value)
    if not isinstance(value, dict):
        return False
    for key in ("available", "in_stock", "is_available"):
        if value.get(key) is False:
            return True
    for key in ("status", "availability", "stock_status"):
        status = value.get(key)
        if isinstance(status, str):
            normalized_status = status.casefold().replace("-", "_").replace(" ", "_")
            if normalized_status in {"out_of_stock", "sold_out", "unavailable"}:
                return True
    quantity = value.get("stock_quantity", value.get("stock"))
    if isinstance(quantity, (int, float)) and quantity <= 0:
        return True
    return any(
        _is_out_of_stock_response(value[key])
        for key in (
            "product",
            "products",
            "items",
            "results",
            "data",
            "result",
            "quote",
        )
        if key in value
    )


def wrap_untrusted_content(value: Any) -> dict[str, str]:
    serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    escaped = html.escape(serialized, quote=False)
    return {"content": f"<untrusted_content>{escaped}</untrusted_content>"}


def extract_product_records(payload: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[int] = set()

    def visit(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict) or id(value) in seen:
            return
        seen.add(id(value))
        if any(key in value for key in ("product_id", "productId", "id")):
            records.append(value)
            return
        for key in ("products", "items", "results", "data", "result", "product"):
            if key in value:
                visit(value[key])

    visit(payload)
    return records


def find_value(payload: Any, *keys: str) -> Any:
    wanted = {key.casefold() for key in keys}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key.casefold() in wanted and value is not None:
                return value
        for value in payload.values():
            found = find_value(value, *keys)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = find_value(value, *keys)
            if found is not None:
                return found
    return None
