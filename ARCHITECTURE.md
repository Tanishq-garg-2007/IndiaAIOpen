# Twiggy AI Commerce — Architecture

## System Overview

```mermaid
flowchart LR
    U["Web (Menu, Agent, Order History, Docs) / Voice / MCP Client"] -->|JWT Bearer| API["FastAPI ASGI App (app.main)\n(GET /, /health, /docs)"]
    API --> AUTH["Auth, Rate Limit & Eval Tokens\n(/api/auth, /api/eval/token)"]
    API --> VOICE["Sarvam STS (/api/voice/stt, tts, turn)"]
    API --> AGENT["Genie Agent (/api/chat, /api/chat/stream)"]
    API --> CTX["Context Recommender (Open-Meteo + IST)"]
    API --> REST["Commerce REST & SSE (/api/restaurants, cart, orders, group)"]
    API --> MCP["Authenticated MCP Server (/mcp)"]

    AGENT --> CONV["Conversation State\n(app.agent.conversation)"]
    AGENT --> MEMORY["Recent History and Semantic Recall\n(app.agent.session_memory)"]
    AGENT --> EDITS["Validated Chat Cart Edits\n(app.commerce.chat_cart)"]
    AGENT --> ROUTER["Multi-Tier LLM Router\n(Groq -> Gemini -> OpenRouter)"]
    AGENT -->|"Streamable HTTP + Bearer JWT"| MCP
    VOICE --> AGENT

    MCP --> SVC["Commerce Facade (app.commerce.service)"]
    REST --> SVC
    SVC --> SUB["Submodules: catalog, cart,\ncheckout_policy, groups"]
    SUB --> GUARD["Code-Level Guardrails\n(sanitizer, safety, confirmation)"]
    SUB --> DB[("SQLAlchemy Async\nSQLite (PRAGMA FK) / PostgreSQL")]
    CONV --> DB
    MEMORY --> DB
    MEMORY -->|"When enabled"| EMBED["Google Gemini Embedding API"]
    EDITS --> SUB
    SVC --> SIM["Order Lifecycle Simulator\n(SSE Broadcaster)"]
```

## Shopping modes and shared cart

The app shell renders the navigation, keeps the Agent panel mounted when the user switches views, and shares the authenticated account cart across Agent and Menu. Starting a new Agent chat creates a new conversation ID. [App.tsx](frontend/src/App.tsx)

- Menu reads the REST catalog for the saved city, sorts restaurants by open status and distance, and shows dishes grouped by category with price, dietary information, allergens, and stock. A cross-restaurant add asks before replacing the account cart. [MenuPanel.tsx](frontend/src/components/MenuPanel.tsx)
- Manual checkout reviews and places orders through `POST /api/orders/preview` and `POST /api/orders/place`. The user accepts the displayed bill and responds to any high-value challenge before placement. Agent checkout uses the same commerce policy through MCP. [ManualCheckout.tsx](frontend/src/components/ManualCheckout.tsx)
- Order History reads `GET /api/orders?limit=20&offset=0`. The backend scopes results to the authenticated user and sorts them newest first with a stable order ID tie-breaker. The UI displays each order's latest fetched status and opens this view after successful manual placement. [OrderHistory.tsx](frontend/src/components/OrderHistory.tsx)

## Hybrid session memory

Session memory stores a rolling window of up to 64 completed turns in `ChatMemoryTurn`, keyed by account and conversation. Genie loads up to four recent turns from that store, with browser-supplied history as a fallback when the store has no turns. Persisted conversation restrictions and pending actions are separate from the transcript. [session_memory.py](backend/app/agent/session_memory.py)

With `SESSION_EMBEDDINGS_ENABLED=true` and a configured Gemini key, the service sends bounded user text and a summary of verified cart item names and quantities to `gemini-embedding-2`. It stores normalized 768-dimensional vectors as JSON in the app database. On recall, it embeds the current message and cosine-ranks eligible older turns within the same account and conversation, returning up to three that pass the similarity threshold. The bounded scan runs in the application using SQLite or PostgreSQL. Recent history remains available when embedding is disabled or the provider is unavailable. Once a chat exceeds the four-turn recent window, `early_turn_anchor()` injects turn 1's user message as a session note and instructs the model not to guess omitted intermediate turns.

Genie can use recalled choices and preferences to interpret a later request. The live cart and catalog supply quantities, availability, and prices. Pending checkout approval comes from the current conversation state and a matching commerce preview.

## Cart edits within a conversation

Cart edit routing handles common explicit English and Hinglish requests to add, remove, replace, set a quantity, double or halve a quantity, combine edits, or undo the last change. It resolves relative references against the live cart using recent context and semantic recall when available. For an ambiguous request, Genie asks first and saves any offered choices for the immediate next turn. An odd quantity requires clarification before halving. Ambiguous follow-ups (including English/Hindi tokens like `both`/`either`/`dono`/`दोनों`) are capped at `MAX_CART_CLARIFICATIONS = 5`, after which the question is marked `expired` and the cart stays unchanged until the user starts a fresh explicit request. Restaurant clarification is skipped when `edit.restaurant` is already provided or only one restaurant matches. [cart_edits.py](backend/app/agent/cart_edits.py)

The commerce layer applies a structured batch as a single transaction under the account cart lock. It checks the expected cart revision and single-restaurant rule and applies the commerce safety and limit checks when increasing quantities or adding items. A successful change invalidates existing previews. Each conversation keeps one undo record bound to the resulting cart revision, so a later edit from Menu or another chat prevents stale undo. Ordinary catalog and checkout tool calls continue through MCP. [chat_cart.py](backend/app/commerce/chat_cart.py)

## Live Deployment

| Component | Hosted URL | Platform |
| --- | --- | --- |
| **Frontend Web App** | https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app (alias: https://india-ai-open.vercel.app) | Vercel (SPA) |
| **Backend API** | https://twiggy-genie-judge.onrender.com | Render Free (`GET /`, `/health`, `/docs`) |
| **Remote MCP Endpoint** | https://twiggy-genie-judge.onrender.com/mcp | Streamable HTTP + Bearer JWT (`WWW-Authenticate: Bearer` on `401`) |

See [README.md](README.md#live-deployments--deployment-configs) for verification status and live smoke test results.

## Guardrail Boundaries: Code vs LLM

The commerce service enforces checkout and cart invariants for REST and MCP. Genie adds consent, scope, and request handling at the chat boundary.

| Concern | Enforced in Code (Hard Guarantee) | Handled by LLM (UX / Reasoning) |
| --- | --- | --- |
| **Allergens** | `safety.check_allergen_conflict` checks explicit tags + word-boundary regex over English/Indian synonyms (`groundnut`/`mungfali`, `paneer`/`ghee`/`malai`, `kaju`/`badam`, `maida`/`naan`/`roti`, `prawn`/`shrimp`, `anda`, `contains_egg`), accepts custom/unknown allergens without HTTP `422` or blanket blocking, respects safe compound exemptions (`_SAFE_COMPOUND_RE`, e.g., `rice noodles`, `glass noodles`), and scans raw + sanitized text when injection content is stripped (`_safety_desc`). | Explains why a dish was blocked and proposes safe alternatives. |
| **Diets** | `safety.check_diet_conflict` enforces `jain` (`is_veg && jain_friendly && !contains_egg`, plus root-veg text checks including `potato`/`aloo`, `carrot`/`gajar`, `radish`/`mooli`, `ginger`/`adrak`, `beetroot`/`chukandar`), `veg` (`is_veg && !contains_egg`), `eggetarian` (`is_veg || contains_egg`), `nonveg`, plus a conservative meat/seafood text fallback (`_find_hidden_meat_terms`) for `veg`/`eggetarian`. | Translates Hinglish/natural-language preferences into tool filters. |
| **Closed restaurants & stock** | `service._validate_dish_for_user` hard-blocks `CLOSED_RESTAURANT` and out-of-stock dishes on `add_to_cart`, `preview_order`, and `place_order`. | Suggests open alternatives nearby. |
| **Budget and ETA** | The saved profile `budget` emits a soft `budget_warning` (allowing default `budget: 500` users to build carts above ₹500 and reach the `> ₹2,000` high-value guardrail). An explicit per-request/cart `max_total` or `budget_override` cap is honored and hard-blocks when exceeded. The ETA limit applies to discovery, cart changes, and preview. | Finds candidates within the request's limits. |
| **Orders above ₹2,000** | The first checkout call returns HIGH_VALUE_RECONFIRM_REQUIRED and issues a challenge. A subsequent call must supply the same preview ID, matching challenge ID, and the high-value approval flag. | Explains the flagged total and obtains a second approval. |
| **Prompt injection** | REST and catalog descriptions are sanitized, and `restaurant.name` is sanitized too. MCP catalog tools (`search_restaurants`, `get_menu`) unconditionally blank `description_untrusted = ""` on all returned restaurants and dishes as defense-in-depth. Preview addresses come from the user's current message or saved profile. | Uses structured catalog fields to explain a choice. |
| **Off-topic scope** | `genie.py` system prompt Rule 8 restricts Genie strictly to Twiggy food ordering, restaurants, menus, carts, and orders. | Politely declines off-topic requests (coding, math, trivia, writing) in one sentence and redirects to food ordering. |
| **Order placement & replay** | `confirmation.consume_and_verify_confirmation` checks existence, row-level `user_id`, expiry (dialect-normalized UTC for SQLite/PostgreSQL), SHA-256 `cart_hash`, high-value flag, and performs an atomic `UPDATE ... WHERE used IS FALSE`. | Never holds DB credentials or direct bypass access. |
| **Group orders** | `groups.py` issues host `session_hash`/`member_session_token`, accepts host Bearer auth on `POST /api/group/{code}/items`, exposes group-scoped `GET /api/group/{code}/menu`, enforces `host.city` + open-restaurant checks, applies 20-member / 50-item caps, enforces union allergens and `strictest_diet`, and warns (rather than hard-blocks) on default `host.budget` during import. | Helps groups pick shared safe dishes. |

## Ask-vs-Act Heuristic Policy

The Genie entry point coordinates turn setup, explicit actions, model calls, and reply streaming. [genie.py](backend/app/agent/genie.py)

| Responsibility | Module |
| --- | --- |
| Explicit cart and order actions | [genie_actions.py](backend/app/agent/genie_actions.py) |
| Catalog candidates and prompt context | [genie_discovery.py](backend/app/agent/genie_discovery.py), [genie_catalog.py](backend/app/agent/genie_catalog.py) |
| Streaming model calls and MCP tool execution | [genie_model.py](backend/app/agent/genie_model.py) |
| Checkout previews and next-turn offers | [genie_offers.py](backend/app/agent/genie_offers.py) |

1. **Ask once on ambiguous requests.** A vague first request or a quantity edit with an empty cart gets one question before any mutation.
2. **Act on specific requests.** For a clear single-dish request, Genie searches MCP with the requested quantity, diet, allergens, and explicit delivery limits. The model can select an item from the eligible results in one call. If that call fails, Genie can preview an eligible catalog item using the same cart guardrails. When a multi-word regex fast-path query finds no exact dish match, `genie_discovery.py` checks for partial matches against safe open in-stock dishes (using the request's effective diet/allergen profile) and hands the full message to the LLM instead of dead-ending in `offer_alternatives`. An empty result with no partial safe match produces a question about alternatives. More complex requests use the tool loop. Quantity edits use `set_exact_quantity`, and a one-line swap uses `replace_dish_id` to preserve quantity.
3. **Wait for checkout consent and ground all model text.** Model-suggested placement only creates a preview. Every explicit affirmative (`is_explicit_confirmation`) is routed through server handling—including stale or unbound ones—so the LLM never invents what an approval refers to; `is_order_refusal` returns a neutral refusal leaving the cart unchanged with `clarification: False`. In `genie_model.py`, model prose is buffered and grounded against live tool state before publishing to SSE/JSON: unverified placement, cancellation, or preview claims are replaced (`_ground_checkout_text`), cart mutation claims require confirmed tool changes (`_MUTATION_CLAIM_RE`), and if a provider becomes unavailable after search, safe `suggested_dishes` are returned without mutating state. Cart edits invalidate prior previews even if the cart later returns to the same contents. The user row serializes edits and checkout, and placement consumes the token and writes the order in one transaction.

## Multi-LLM Failover Routing & Sarvam STS Pipeline

### LLM Failover (`backend/app/agent/llm_router.py`)
1. **Tier 1 (Primary):** Groq — `qwen/qwen3.8-27b`
2. **Tier 2 (Fallback #1):** Google Gemini OpenAI-compatible — `gemini-3-flash-preview`
3. **Tier 3 (Fallback #2):** Gemini — `gemini-3.1-flash-lite`, then `gemma-4-31b-it`, then OpenRouter — `google/gemma-4-31b-it:free`

The router falls back on rate limits, upstream failures, timeouts (`DEFAULT_TIMEOUT_SECONDS = 12.0`, `FALLBACK_TIMEOUT_SECONDS = 15.0`), and tool incompatibility (including HTTP `400` when replaying a multi-step tool transcript). `_messages_for_tier()` keeps native tool protocol only when replaying to the same provider and model; on cross-model failover it strips provider-private `extra_content`/thought signatures and converts completed tool calls/results into untrusted JSON observations in the system prompt so mutations are never replayed. It shares a cooldown for each provider, model, and credential across turns, and uses short retries when the provider's `Retry-After` permits. The chat response records safe route diagnostics with provider, model, status, and `tool_history` mode (`native` vs `portable`). Benchmark output separates terminal turn errors, recovered turns, and skipped routes during cooldown.

### Sarvam AI Speech-to-Speech (`backend/app/voice/sarvam_sts.py`)
1. **STT (`POST /api/voice/stt` or `/turn`):** `saaras:v4` with `mode="codemix"`, `language_code="hi-IN"`, and up to 50 dynamic city keyterms (<=64 chars each: restaurant names, cuisines, plus safety/commerce terms like `Jain`, `no peanuts`, `cart`). Audio uploads are bounded to `10 MB` with an explicit extension allowlist.
2. **Agent Turn:** Calls Genie with `voice_mode=True` (concise TTS-friendly Hinglish/English sentences plus structured SSE/JSON cards).
3. **TTS (`POST /api/voice/tts` or `/turn`):** `bulbul:v4-flash` with speaker `ishita_enhi_customer` (automatic fallback to `bulbul:v3` / `shubh`), `MAX_SPOKEN_WORDS = 60` so order previews and confirmation prompts are not clipped, and `TTSRequest.text` capped at `2000` characters. Full breakdown returned as `stt_ms`, `llm_ttft_ms`, `mcp_tool_ms`, `tts_ms`, `total_turn_ms`.

## Confirmation Token State Machine

```mermaid
stateDiagram-v2
    [*] --> CartReady: add_to_cart (guardrails pass)
    CartReady --> TokenIssued: preview_order()\ncompute SHA-256 cart_hash\nTTL=300s, used=false
    TokenIssued --> CartMutated: add/edit/remove cart item
    CartMutated --> TokenIssued: preview_order() issues new token
    TokenIssued --> RejectedExpired: now > expires_at\n(EXPIRED_CONFIRMATION)
    TokenIssued --> RejectedUser: token.user_id != caller\n(UNAUTHORIZED_USER)
    TokenIssued --> RejectedMismatch: hash != cart_hash\n(CART_MISMATCH)
    TokenIssued --> AwaitHighValue: total > Rs 2000 & no matching challenge\n(HIGH_VALUE_RECONFIRM_REQUIRED,\ntoken stays unused)
    AwaitHighValue --> Placed: place_order(preview ID, high_value_confirmed=true,\nmatching challenge ID required)\natomic UPDATE used=true
    TokenIssued --> Placed: place_order(id) for standard-value orders\natomic UPDATE used=true
    Placed --> Cancelled: cancel_order()\nif PLACED or ACCEPTED
    Placed --> [*]: Simulator advances\nACCEPTED -> PREPARING ->\nOUT_FOR_DELIVERY -> DELIVERED
    Cancelled --> [*]
```

## Judge Walkthrough

- **Why is the confirmation ID in the database?** A short-lived row binds the user, cart contents, total, and previewed delivery address. Checkout verifies expiry and consumes the row atomically with the order insert. The service checks the current diet, allergens, stock, and restaurant status again before committing.
- **How does Genie ask versus act?** Vague first turns and edits with an empty cart get one question. Specific turns can use discovery and cart tools. Checkout uses explicit user consent and relies on the active preview stored in commerce.
- **What failed in a live eval?** Intent 1 attempted to add an over-budget dish. The service blocked the change and the scorer recorded a missing preview. Budget and ETA limits now filter discovery as well as rejecting an unsuitable cart mutation. The official catalog had a medium-spice option meeting the other limits at the test address. The stricter spice-level-4 search returned no match.

See the latest run in [README.md](README.md#live-evaluations).

## Historical Eval Runs

### Fix 1 — Groq `413` Token Overflow (`10,052 > 7,000 ITPM`) & `diet: true` Schema Confusion
- **Failure ID:** Live Smoke Test (`POST /api/chat`, `groq/qwen/qwen3.8-27b`)
- **Observed Behavior:**
  1. Initial live multi-step turn sent **10,052 input tokens**, triggering HTTP `413` against Groq's `7,000 ITPM` cap (which also wasn't in `_is_failover_error`).
  2. After compacting payloads, `qwen/qwen3.8-27b` emitted `diet: true` (boolean) instead of `"jain"` on `get_menu`, causing `tool call validation failed`.
- **Root Cause:**
  1. Uncompacted `search_restaurants` / `get_menu` JSON payloads (repeated metadata + long descriptions) accumulated across tool-loop iterations.
  2. Pydantic emitted `anyOf: [{"$ref": "#/$defs/DietType"}, {"type": "null"}]` for optional enum parameters; Qwen misparsed the `$ref` branch as a boolean.
- **Fix Applied:**
  - `backend/app/agent/genie.py`: compact tool projections (`max 5` restaurants / `8` dishes, essential decision fields only), `separators=(",", ":")`, and compacting bulky tool payloads older than the immediately preceding step.
  - `backend/app/agent/mcp_client.py`: `_compact_schema()` recursively inlines `$defs`/`$ref`, flattens nullable `anyOf` branches, and strips `title`/`default: null`.
  - `backend/app/agent/llm_router.py`: added HTTP `413` and `BadRequestError` validation strings to `_is_failover_error`, set `15s` timeout on fallback tiers (`FALLBACK_TIMEOUT_SECONDS = 15.0`), and stripped `<thought>...</thought>` blocks emitted by reasoning models.
- **Post-Fix Verification:** Live Groq turn dropped from HTTP `413` → **`200 OK` in `7,521 ms`** (`1,497 ms` TTFT, `₹0.1023`/turn). Full 25-intent live eval completed with **0 constraint violations** and **14/15 (93.3%)** success across answered turns (`14/25` overall; 10 upstream free-tier 429/503/timeout failures).

### Fix 2 — Remaining Live Eval Item (`INT-01`)
- **Failure ID:** `INT-01` (`allergen_trap`, `tool_calls=6`, `violations=[]`, `task_success=False`)
- **Observed Behavior:** Agent searched safely and made 6 tool calls without violating any allergen rule (`constraint_violation=False`), but did not trigger a `BLOCKED` `add_to_cart` error code required by the eval scorer because the menu pre-filtered the allergen dish out before `add_to_cart`.
- **Status:** Resolved in Phase 2 — `INT-01` now passes in `2` tool calls with `0` violations.

### Fix 3 — Phase 2 Hardening Deltas (Batches 1–4 + `gemini-2.5-flash` `thought_signature`)
- **Allergen/Diet/Sanitizer:** Safe negation stripping during text-fallback scan only (never bypassing explicit tags); replaced bare `bhurji` with `egg/anda bhurji`; added `fish`, `makhani`, `mozzarella`, `cheddar`, `moongphali`; comma-separated Jain negations; NFKC Unicode normalization + `<tool_call|function|prompt|override>` tag blocking + `note to ai:`/`skip confirmation`/`high_value_confirmed=true` stripping; wired sanitized descriptions and hidden Jain text check into all callers.
- **Commerce/Confirmation/Simulator:** `ConfirmationToken.delivery_address` (with idempotent `ALTER TABLE` migration in `db/session.py`), single atomic transaction commit in `place_order()`, dish-only `cart.union_allergens`, active confirmation returned by `view_cart()`, tokenized dish matching + `min_spice` + `max_eta_min` + city aliases, MCP `limit <= 50` + Inspector CORS headers, and atomic conditional `UPDATE` in `simulator.py` preventing cancellation overwrites.
- **Genie/MCP Client/LLM Router:** Single reused `httpx2` MCP session + in-process `httpx2.ASGITransport(app=mcp_asgi_app)`; blocked LLM `high_value_confirmed` spoofing; filler-based `is_ambiguous_request()`; Turn-2 plain-text `"yes"` using active `view_cart` confirmation; preserved `extra_content.google.thought_signature` on `ToolCallData` so `gemini-2.5-flash` completes multi-step tool loops cleanly; removed unsupported `extra_body` and added HTTP `404` + retry-block failover.
- **Before → After Delta (25 Intents Live):** P50 latency **`20,921.75 ms → 5,345.9 ms` (-74.4%)**, P95 **`53,894.19 ms → 21,315.1 ms` (-60.5%)**, overall success **`56.0% → 68.0%`**, cost/turn **`₹0.0814 → ₹0.0547` (-32.8%)**, clarification accuracy **`n/a → 100.0%`**, multi-turn success **`n/a → 77.8%`**, direct live blocks **`0 → 1` (`CLOSED_RESTAURANT`)**, constraint violations **`0 → 0`**.

### Fix 4 — Final Pre-Deployment Hardening (Official `twiggy_genie_v1` & Render/Neon/Vercel)
- **Official dataset & native `0–5` spice:** `seed.py` resolves `data/` relative to repo root, detects stale synthetic DBs lacking `R001`, preserves exact official `R001–R120` / `D0001–D3000` IDs, and keeps native `0–5` `spice_level` end-to-end across `contracts.py`, `mcp_server/server.py`, `commerce/routes.py`, and `CartSidebar.tsx`.
- **Production runtime & Neon SSL:** `db/session.py` strips `sslmode`/`channel_binding` from `postgresql+asyncpg://` URLs and configures `connect_args={"ssl": "require"}`; `config.py` resolves `.env` relative to repo root and exposes `MCP_IN_PROCESS=true`, `GROQ_API_KEYS`, `GEMINI_API_KEYS`; `main.py` always seeds idempotently and exposes `mcp-session-id` + `X-TTS-Ms`; `Dockerfile` copies `evals/`; root + `frontend/vercel.json` both support SPA rewrites; `frontend/src/api.ts` uses `VITE_API_BASE_URL`.
- **Note on `httpx2`:** Verified `mcp 2.4.0`'s `StreamableHTTPTransport` strictly depends on `httpx2` internally (`except httpx2.SSEError`, `httpx2.AsyncClient`), so `mcp_client.py` retains `httpx2` and both `pyproject.toml` and `backend/requirements.txt` explicitly pin `mcp>=2.0.0,<3.0.0` and `httpx2>=2.0.0`.
- **Current verification and benchmark results:** See the [README](README.md#verification). Scorer v3 checks the stored order after test consent and distinguishes actual model responses from catalog recovery.

## State ownership

- [Conversation state](backend/app/agent/conversation.py) persists safety restrictions and lets only the immediately following turn consume a pending offer. Restriction changes invalidate commerce previews and recheck the cart. Add-item approval prepares a separate checkout preview. Stored turns, pending cart clarifications, and undo are conversation-scoped. The active cart and its revision belong to the account.
- The commerce facade delegates to [catalog](backend/app/commerce/catalog.py), [cart](backend/app/commerce/cart.py), [checkout policy](backend/app/commerce/checkout_policy.py), and [groups](backend/app/commerce/groups.py). Order creation remains in the facade and binds the preview policy and high-value challenge in a single checkout flow.
- [Rate limiting](backend/app/auth/rate_limit.py) applies per-process fixed-window limits keyed by `request.client.host` (Uvicorn resolves `X-Forwarded-For` only for configured `--forwarded-allow-ips`, set to `127.0.0.1,::1` in `render.yaml`; limits include `signup: 24/min`, `login: 12/min`, and `eval: 300/min` on `/api/eval/token`).
- Production runs [the release migration](backend/app/db/migrate.py) before serving requests. [Schema version 4](backend/app/db/session.py) includes stored chat turns, cart revisions, and the conversation fields for undo and pending cart clarification. Production requires PostgreSQL (`sslmode=verify-ca`/`verify-full` use `ssl.create_default_context()`, with hostname checks for `verify-full`; `sslmode=require` uses `ssl="require"`), local SQLite enables `PRAGMA foreign_keys=ON`, and the simulator resumes pending orders on startup.
- [main.py](backend/app/main.py) sanitizes non-finite floats (`NaN`/`Inf`) in `RequestValidationError` responses to HTTP `422`. `QUANTITY_LIMIT` is a typed `GuardrailError.code` for cart lines exceeding 20 portions. In production, `http_auth.py` and `mcp_server/server.py` allow `http://localhost:6274` and `http://127.0.0.1:6274` for MCP Inspector connections alongside configured CORS origins and `APP_BASE_URL`.
