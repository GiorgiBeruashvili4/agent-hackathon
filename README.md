# TrustCart

TrustCart is a Georgian e-commerce trust demo. A user describes what they want,
the AI compares products from several demo shops, and an independent control
service decides whether a purchase can proceed. Accepted payments are held as
test tGEL in a custodial Solana Devnet escrow until delivery is verified or the
escrow timeout triggers a refund.

## 1. Technologies, AI Models, Protocols & System Design

### Technology stack

| Area | Technologies and role |
|---|---|
| Services | Python, FastAPI, Uvicorn, Pydantic v2 shared request/response contracts |
| Persistence | SQLite for Control's mandates, orders, idempotency records, and audit events; a separate SQLite database tracks payment state |
| AI | Google Gemini API via `google-genai`; `GEMINI_MODEL` defaults to `gemini-3.5-flash-lite` and can be overridden. Structured JSON output is used for Georgian requirements extraction and delivery verdicts; Gemini also coordinates shopping tools. |
| Tool interface | Merchant tools are exposed over MCP (`search_products`, `get_product`, `get_quote`) and discovered by the agent. Their typed contracts follow a UCP-style commerce-tool pattern; this project uses MCP, not a UCP network integration. |
| Signatures | PyNaCl Ed25519 signatures for user mandates and merchant quotes; canonical JSON and shared Pydantic contracts are in `contracts/`. |
| Payments | Solana Devnet JSON-RPC via `httpx`, Solana primitives and transactions via `solders`, SPL Token checked transfers, and Memo Program audit anchors; `tGEL` is a six-decimal test SPL token. |
| Web | React, TypeScript, Vite, and Tailwind CSS v4. The UI includes chat, product comparison, human approval, delivery verification, and audit monitoring. |

### Services and trust boundaries

```mermaid
flowchart LR
    Browser["Browser"] -->|HTTP / SSE| Web["web :5173<br/>React + Vite"]
    Web -->|chat, delivery| Agent["agent :8000<br/>Gemini + MCP client"]
    Agent -->|MCP tools| Merchant["merchant :8001<br/>catalog + signed quotes"]
    Agent -->|purchase request| Control["control :8002<br/>deterministic Guard"]
    Merchant -->|product / quote lookups| Control
    Merchant -->|authenticated simulated webhooks| Control
    Control -->|mandates, orders, audit chain| ControlDB[("SQLite")]
    Control -->|authenticated lock / release / memo| Payments["payments :8003"]
    Payments -->|payment idempotency state| PaymentsDB[("SQLite")]
    Payments -->|signed tGEL transfers + Memo| Solana["Solana Devnet"]
    Registry[("registry.json<br/>trusted payout destinations")] --> Payments
```

The five local services use the ports shown above. The security boundaries are
intentional:

- The AI agent **never loads, stores, or uses Solana keys**. `payments` alone
  signs transactions, using local keypairs under `payments/.keys/`.
- The Control service evaluates purchases independently of Gemini using ordered,
  deterministic rules and returns `ALLOW`, `ASK_HUMAN`, or `DENY`. The agent
  cannot override a Guard decision.
- Payment recipients are selected by `merchant_id` from the root
  [`registry.json`](./registry.json). The payments API does not trust a
  caller-supplied payout wallet; it reads the merchant's registered token
  account for release.
- Control stores an append-only event sequence in SQLite. Each event hashes the
  previous hash and its canonical event data; `/audit` verifies the chain.
  Periodically (every `AUDIT_MEMO_EVERY` events, default `10`), Control asks
  Payments to write the entry hash as a Solana Memo. Memo anchoring is
  best-effort: a Devnet/RPC failure does not invalidate local chain verification.
- The internal Control-to-Payments API and merchant webhooks use shared secrets.
  Set local secrets in `.env`; do not commit them.
- Merchant `/admin/ship/{order_id}` and `/admin/deliver/{order_id}` accept
  loopback requests for the local demo. Non-loopback callers must provide
  `X-TrustCart-Admin-Secret` matching `MERCHANT_ADMIN_SECRET`; do not expose the
  admin routes without configuring that server-side secret.
- Delivery verdicts from non-loopback clients require
  `X-TrustCart-Webhook-Secret`; local loopback development requests are accepted
  only when Control is configured to bind to a loopback host. The Agent sends
  the secret from its server-side environment, never from browser code.
- Human approval secrets remain server-side: the UI submits approval decisions
  to the Agent, which forwards them to Control. This demo approval proxy accepts
  only loopback clients and loopback web origins; remote approvals require a
  real user-authentication/session layer before deployment.
- Payments retries timeout-refund notifications to
  `POST /webhooks/payments/refunded` until Control confirms the order
  reconciliation. Control persists lock, release, and refund signatures and
  exposes `GET /payments/verify/{signature}` for live Devnet verification; the
  UI also links each transaction to Solana Explorer.
- Payments accepts `X-Control-Secret` (and the legacy `X-Internal-Token`
  header); Control and Payments must use the same configured shared secret.
  Bind `PAYMENTS_HOST` to the same host used to start Uvicorn. Non-loopback
  service bindings require non-default secrets.
- In a purchase response, `order.order_id` identifies the order;
  `mandate_id` does not. An `ASK_HUMAN` request is stored while it awaits a
  decision. Early `DENY` decisions may have no order record. Control accepts a
  delivery verdict only after the order reaches `DELIVERED`.

### Design trade-offs and reliability

| Scenario / decision | Current behavior |
|---|---|
| Untrusted merchant content or prompt injection | Merchant results are marked as untrusted before being sent to Gemini. Control scans product text independently; a matching injection phrase, hidden control character, or embedded wallet address is `DENY`. |
| Product title conflicts with specifications | The agent comparison shows title and specification values separately and flags contradictions/unverified claims. Control separately checks the actual structured product specifications against the signed mandate; a failed must-have rule is `DENY`. |
| Budget and human approval | A quote above the mandate's remaining budget is `DENY`. A valid quote above the Guard's `100 GEL` automatic-approval threshold is `ASK_HUMAN`; it waits for an authenticated human decision before any payment lock. The user must also explicitly request/select a purchase. |
| Repeated requests or locks | Control stores purchase request IDs and rejects reuse for different request data. Payments uses `order_id` as a unique lock key: repeating a completed lock for the same amount returns its saved signature; a different amount or in-progress lock returns a conflict. Release/refund transitions are claimed atomically. |
| Delivery mismatch or missing verification | A positive verdict releases escrow only after verification. A mismatch marks the order disputed and immediately requests a tGEL refund; a failed payment request leaves the order disputed for retry. Payments refunds Control orders at the signed mandate's `deliver_by` deadline; locks created without a deadline use the `ESCROW_TIMEOUT_SEC` fallback (default `120` seconds). The worker checks every 15 seconds and retries Control reconciliation from a durable outbox. |
| Merchant or RPC failure | Merchant MCP calls have a 10-second timeout; Control's merchant HTTP calls use a 5-second timeout. Payment confirmation checks the exact transaction after ambiguous send timeouts to avoid duplicate transfers. Devnet setup retries recognized rate limits with 1.5, 3, and 6 second backoffs. |
| SQLite and demo service state | SQLite keeps the demo simple and locally inspectable, but it is not a horizontally scalable production datastore. Merchant quotes and orders are held in service memory, so a merchant restart loses them. Run one instance of each service for the demo. |

For production, replace the mock merchant integrations, in-memory merchant
state, and single-host SQLite databases with authenticated production APIs,
durable shared storage, operational monitoring, and a production-grade escrow
design (for example, audited on-chain program custody rather than a server-held
Devnet escrow key).

## 2. Setup & Run Instructions

### Prerequisites

- Python 3.11 or newer
- Node.js and npm compatible with the Vite version in `web/package.json`
- A Gemini API key for AI-backed chat and delivery verification
- Internet access to Solana Devnet for Devnet setup and live payment tests

Run the following PowerShell commands from the repository root.

### Configure dependencies and local settings

```powershell
Copy-Item .env.example .env
Copy-Item web\.env.example web\.env.local
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Push-Location web
npm ci
Pop-Location
```

Edit `.env` and set `GEMINI_API_KEY`. For local development, configure matching
values for `CONTROL_PAYMENTS_SECRET` and `INTERNAL_TOKEN`, and set the
server-side `CONTROL_APPROVAL_SECRET` and `TRUSTCART_WEBHOOK_SECRET`. Do not
place approval secrets in `web/.env.local` or any `VITE_*` variable. The example
values are development placeholders, not deployment credentials; use strong,
unique values for any non-loopback deployment.

Generate local merchant quote-signing keys and update the local merchant public
key registry:

```powershell
.\.venv\Scripts\python.exe scripts\generate_merchant_keys.py
```

This writes private merchant signing seeds to `.env` and public keys to
`merchant/data/registry.json`. Keep `.env`, `payments/.keys/`, and all private
key material out of Git and out of shared logs or chat. Never paste key files
into the README.

### Prepare Solana Devnet and the demo balance

Before setup, check that the merchant payout wallets in
`merchant/data/registry.json` are the intended Devnet destinations: the setup
script uses those entries to populate the root payment `registry.json`.
`scripts/run_devnet_setup.py` performs real Devnet operations, including
creating accounts and, when needed, minting test tGEL. It requires the
`payer`, `user`, and `escrow` keypairs matching any wallets already registered
in `registry.json`; if a registered keypair is missing, restore the matching
file from a secure backup rather than generating a replacement. The payer needs
at least `0.1 SOL` for the setup transactions.

```powershell
.\.venv\Scripts\python.exe scripts\run_devnet_setup.py
.\.venv\Scripts\python.exe scripts\run_demo.py
```

The first command creates/ensures the tGEL mint and token accounts and ensures
the user has up to `10,000 tGEL`; it updates public addresses in
`registry.json`. The second command clears only the local payments table and
queries SOL/tGEL balances from Devnet. It does not erase key files or the
registry. Both commands contact Devnet; run them only when those Devnet changes
are intended.

The older `scripts/setup_devnet.py` is a legacy alternative that imports the
`solana` Python client, which is not included in the repository's standard
`requirements.txt`. Prefer `run_devnet_setup.py`: the legacy script does not
perform the same checks that protect already-registered keypairs and registry
addresses. Use it only for a fresh, disposable setup after reviewing its
behavior and backing up the registry.

### Start the services

Start each command in its own PowerShell terminal from the repository root:

```powershell
# Terminal 1: Agent
.\.venv\Scripts\python.exe -m uvicorn agent.main:app --host 127.0.0.1 --port 8000 --reload --env-file .env
```

```powershell
# Terminal 2: Merchant (REST + MCP)
.\.venv\Scripts\python.exe -m uvicorn merchant.app:app --host 127.0.0.1 --port 8001 --reload --env-file .env
```

```powershell
# Terminal 3: Control
.\.venv\Scripts\python.exe -m uvicorn control.app:app --host 127.0.0.1 --port 8002 --reload --env-file .env
```

```powershell
# Terminal 4: Payments
.\.venv\Scripts\python.exe -m uvicorn payments.main:app --host 127.0.0.1 --port 8003 --reload --env-file .env
```

```powershell
# Terminal 5: Web UI
Push-Location web
npm run dev -- --host 127.0.0.1
Pop-Location
```

Open the Vite URL printed in the web terminal (normally
`http://127.0.0.1:5173`). The web dev server proxies API requests to the Agent
and Control services. For browser purchase demos, seed the example mandates
after Control is running:

```powershell
.\.venv\Scripts\python.exe -m agent.seed_demo_mandates
```

The **Budget Denial** scenario uses a dedicated signed mandate capped at `50 GEL`,
below Shop A's matching laptop quote (`1450 GEL`), so Control's deterministic
remaining-budget rule returns a real `DENY`. The Shop C prompt-injection preset
remains separate and continues to exercise the injection Guard and audit trail.

### Tests and live smoke checks

```powershell
.\.venv\Scripts\python.exe -m pytest -q
Push-Location web
npm run build
Pop-Location
```

The live Gemini test is opt-in and requires a valid key:

```powershell
$env:RUN_LIVE_GEMINI = "1"
.\.venv\Scripts\python.exe -m pytest agent\tests -m live_gemini -q
Remove-Item Env:\RUN_LIVE_GEMINI
```

The live Devnet smoke test requires the Payments service, valid matching
keypairs, funded accounts, and an available Devnet RPC. It submits actual lock,
release, and refund transactions:

```powershell
.\.venv\Scripts\python.exe scripts\test_live_devnet.py
```

Only run the Devnet smoke test when you intend to create those test transactions.
Transaction results include Solana Explorer links on the `devnet` cluster.

## 3. How AI Solves the Specific Problem

TrustCart addresses low pre-payment trust in Georgian e-commerce and social-shop
transactions, while limiting the risks of delegating purchases to an agent:

1. **Understand the request.** Gemini extracts Georgian or transliterated user
   intent into typed requirements (category, must-have specifications, budget,
   location, and delivery constraints). Common product, unit, currency, and city
   terms are normalized before extraction. Purchases still require a separately
   registered, user-signed mandate; the agent does not create or sign mandates.
2. **Compare offers, not just titles.** The agent discovers merchant tools
   through MCP, searches `shop_a`, `shop_b`, and `shop_c`, obtains product
   details and signed quotes, and compares each mandatory attribute. It
   separately displays a product title's claims and its structured
   specifications, flagging contradictions and claims that cannot be verified.
3. **Keep purchasing under human control.** The agent only submits a purchase
   when the user explicitly asks to buy and a registered mandate is supplied.
   Control independently checks the mandate signature and expiry, allowed
   merchant, quote signature and expiry, remaining budget, product identity and
   specifications, and injection signals. It can allow the purchase, deny it,
   or pause for human approval before funds are locked.
4. **Hold funds until the goods are checked.** After approval, Payments locks
   tGEL in the Devnet escrow and the merchant demo reports shipment and
   delivery. The user can submit a delivery report/image for Gemini to compare
   with the original order requirements. A verified match releases funds to the
   registered merchant destination; a mismatch does not release them, and a
   still-locked payment is automatically refunded on timeout.

The language model helps interpret and compare information; it does not hold
wallet keys or authorize transfers. Control's deterministic Guard is the
independent payment gate.

## 4. Real vs. Test/Mock Components

| Component | Status | What this means in the demo |
|---|---|---|
| Gemini API | **Real (when configured)** | Chat requirement extraction, shopping coordination, and delivery analysis call the configured Gemini model. A key is required; the ordinary offline tests do not require live Gemini calls. |
| Deterministic Guard | **Real application logic** | Mandate, merchant, quote, budget, product-specification, and injection checks execute in Control independently of Gemini and produce auditable `ALLOW` / `ASK_HUMAN` / `DENY` decisions. |
| Hash-chain audit verification | **Real local implementation** | SQLite records canonical chained events and `/audit` verifies their hashes. Configured periodic anchors are submitted as Solana Memo transactions; anchoring depends on Devnet availability and is best-effort. |
| Solana Devnet transfers and memos | **Real Devnet transactions** | With valid keys and balances, tGEL SPL tokens are locked, released, or refunded on Devnet, and memo transactions are written. Transaction details can be checked on Solana Explorer with `?cluster=devnet`. |
| `shop_a`, `shop_b`, `shop_c` catalogs | **Mock/demo data** | Local JSON catalogs stand in for real Georgian shops. Fixtures include a title/specification mismatch and a prompt-injection example so the demo can show comparison and Guard behavior. |
| Merchant delivery and webhooks | **Simulated** | Local admin endpoints move mock orders through shipping/delivery and send authenticated webhooks to Control. They do not contact a courier or prove physical delivery. |
| Escrow custody | **Custodial Devnet demo** | The Payments service holds a local escrow keypair and signs escrow transfers. This is not a trustless production escrow contract or PDA. |
| tGEL currency | **Test currency** | The demo SPL token is minted for testing on Devnet. It is not GEL, has no promised value, and must not be treated as real money. |

For the current implementation, treat all Devnet tokens and merchant/delivery
data as test/demo assets; do not use TrustCart as a production payment service.
