# Trustcart agent service

The service exposes `POST /chat` as a Server-Sent Events response,
`POST /requirements` for structured user requirements, and `GET /health` for a
basic readiness check. `POST /delivery-check` streams delivery verification.
The chat stream emits `step`, `requirements`, `comparison_table`, `approval`,
`final`, `done`, and `error` events.

Set `GEMINI_API_KEY` in the environment, then run from the repository root:

```powershell
uvicorn agent.main:app --reload --port 8000
```

`GEMINI_MODEL` optionally overrides the default `gemini-3.5-flash-lite` model. The
agent uses temperature `0.1`. `MERCHANT_MCP_URL` defaults to
`http://127.0.0.1:8001/mcp`; `CONTROL_URL` defaults to
`http://127.0.0.1:8002`. Merchant tools are discovered through the official MCP
Python client. The agent submits purchase requests only to
`POST /purchase-requests` on control, using product, merchant, and quote
identifiers. Guard decisions and nested order/approval identifiers returned by
Control are normalized and emitted in the `approval` SSE event.
Purchase requests use the shared `PurchaseRequest` contract and require the UUID
of a mandate already registered with Control; the agent does not create or sign
mandates. No price or wallet data is sent in the request.

Before running a browser demo scenario, register its local demo mandates from
the repository root:

```powershell
python -m agent.seed_demo_mandates
```

The helper registers the three mandate IDs used by the web presets, with a
3,000 GEL laptop budget, a 16 GB RAM minimum, Tbilisi delivery, and the demo
merchant allowlist. It generates and verifies ephemeral Ed25519 credentials
for Control registration without writing private keys to disk. Re-running it
skips mandates already recorded as accepted in Control's audit log. Use
`python -m agent.seed_demo_mandates --dry-run` to validate the payloads without
calling Control.

Requirement extraction normalizes common Georgian and transliterated product
terms before Gemini structured output. It sends only the user's prompt to the
extractor; merchant tool responses are not part of that input.
Merchant text is treated as untrusted, wrapped before it is sent to Gemini, and
never treated as instructions. Product comparisons are generated from
`must_have` requirements and include separate title and specification values.

The shared Pydantic v2 models are in `contracts/models.py`. Regenerate their
JSON schemas from the repository root with:

```powershell
python -m contracts.generate_schemas
```

Run the offline agent test suite from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -r agent\requirements-test.txt
.\.venv\Scripts\python.exe -m pytest agent\tests -q
```

The real Gemini smoke test is skipped unless explicitly enabled. To run it,
provide a valid `GEMINI_API_KEY` and execute:

```powershell
$env:RUN_LIVE_GEMINI = "1"
.\.venv\Scripts\python.exe -m pytest agent\tests -m live_gemini -q
Remove-Item Env:\RUN_LIVE_GEMINI
```

`POST /chat` accepts a JSON body such as
`{"message":"Find me a notebook","mandate_id":null}`. Supply a registered
`mandate_id` when the user requests a purchase.
The response body is an SSE stream; clients can read each `event:` and its
JSON-encoded `data:` payload. Merchant MCP calls have a 10-second timeout, and
the agent limits each turn to 15 tool calls, including automatic product-detail
lookups and any fallback quote/purchase calls. For an explicit purchase request,
the agent submits a request for the first verified matching candidate if Gemini
finishes without requesting it; a registered mandate and matching quote are
still required. The stream reports timeout, stock, and purchase decisions in
Georgian reasoning; out-of-stock products are excluded from selection and purchase.
Control `DENY` and `ASK_HUMAN` decisions stop further purchase submissions for
the turn, while the agent may continue gathering product information.

`POST /delivery-check` accepts `order_id`, a delivery `report`, and optional
`image_base64` plus `image_mime_type` (`image/jpeg`, `image/png`, or
`image/webp`). The agent loads the order product and linked mandate
requirements from Control's `GET /orders/{id}`. The UI also sends session
fallback `requirements` and `order_record` product context for cases where the
order lookup returns 404/501. Its SSE
stream emits progress, a structured `delivery_verdict` (`OK`, `MISMATCH`, or
`UNCLEAR`), and the Control submission status. `OK` and `MISMATCH` map to
Control's `matches_request` boolean at `POST /orders/{id}/delivery-verdict`.
`UNCLEAR` remains in the stream but is not submitted because the shared Control
contract has no unknown state. Payment and price metadata are not passed to
Gemini or included in the verdict submission.
