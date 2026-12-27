# Twiggy AI Commerce

Production-oriented food-ordering AI backend combining an authenticated **Streamable HTTP MCP server** (`/mcp`), a deterministic **code-level guardrail layer**, the **Genie ReAct agent** (Groq -> Gemini/Gemma -> OpenRouter failover), **Sarvam AI Hinglish speech-to-speech**, and **group/contextual ordering**.

The project includes backend regressions, an official SDK smoke path and a browser checkout test.

## Shopping and order history

| View | What you can do |
| --- | --- |
| **Menu** | Browse and search restaurants in your saved city. Open a restaurant to see its dishes by category, with prices, diet and allergen labels, and availability. Add dishes to the cart and review the full bill before placing an order. |
| **Agent** | Ask Genie for recommendations or edit your cart by text or voice. Genie asks a follow-up when it needs more detail, such as which dish to make spicy or which of several cart items to change. |
| **Order History** | Review your placed orders, newest first, with restaurant, date, items, quantities, total, and status. Use **Load older orders** to see earlier orders. |
| **Docs** | Open the interactive in-app guide (`DocsDrawer.tsx`) mapping UI controls, backend APIs, MCP tools, and safety guardrails. |

Menu and Agent share the same account cart. Switching views keeps the current chat open. If you add from a different restaurant in Menu, the app asks before replacing your cart. Both checkout flows show a fresh preview and require explicit approval before placing an order, with a second confirmation for high-value orders.

### In-session memory and cart edits

Genie combines recent chat history, optional semantic recall of older turns, and the live cart. Earlier choices and preferences can help it resolve references such as “usko double kar do” after the conversation has moved on.

| Action | Example |
| --- | --- |
| Add or remove a dish | “Add two portions of Paneer Tikka.” Later in the same chat, “Paneer Tikka hata do.” |
| Replace a dish | “Paneer Tikka hata do, iske jagah Paneer Butter Masala add kar do.” |
| Change quantity | “Double the Paneer Tikka,” “halve it,” “set Paneer Tikka to three,” or “increase Paneer Tikka by two.” An odd quantity prompts for a whole number when halving. |
| Make several edits | “Remove Paneer Tikka and add two portions of Garlic Naan.” Genie asks before changing anything if it cannot resolve a requested edit. |
| Undo the last edit | “Undo my last cart change.” Undo is available in the same chat if the shared cart has not changed since that edit. |

Cart edits apply before checkout and route through the LLM with live `STATE: cart=[...]` and authenticated `/mcp` tools (`add_to_cart` with `set_exact_quantity=true`, `quantity=0`, or `replace_dish_id`), while `undo`, `view cart`, `clear cart`, and `preview cart` stay deterministic. Starting a new chat starts a fresh memory scope and keeps the account cart. See [Architecture](ARCHITECTURE.md#hybrid-session-memory) for retrieval and storage details.

## Live Deployments & Deployment Configs

Deployment manifests are ready in the repo:
- **Backend + `/mcp` (Render / Docker):** [Dockerfile](Dockerfile), [render.yaml](render.yaml), [backend/requirements.txt](backend/requirements.txt)
- **Frontend (Vercel SPA with `/group/:code` rewrite):** [vercel.json](vercel.json) (repo root) and [frontend/vercel.json](frontend/vercel.json) (`frontend/` root directory)

| Service | Local URL | Hosted URL | Live verification |
| --- | --- | --- | --- |
| Frontend (React + Vite) | `http://localhost:5173` | `https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app` (alias: `https://india-ai-open.vercel.app`) | Verified (`HTTP 200`) |
| Backend API (FastAPI) | `http://localhost:8000` | `https://twiggy-genie-judge.onrender.com` | Verified (`/health` `200 OK`, CORS preflight `200` for both Vercel origins, `/` index `200 OK`, `/docs`) |
| Remote MCP Endpoint | `http://localhost:8000/mcp` | `https://twiggy-genie-judge.onrender.com/mcp` | Verified (`401` + `WWW-Authenticate: Bearer` unauth, `smoke_mcp.py` passed, `tools/list` returns all 8 tools) |

For judging, the Render Blueprint ([render.yaml](render.yaml)) provisions a separate PostgreSQL database, generates a signing secret, runs the versioned migration before starting Uvicorn, and enables eval-token issuance (`ENABLE_EVAL_TOKENS=true`). Deploy the Vercel frontend with `VITE_API_BASE_URL=https://twiggy-genie-judge.onrender.com`, and set `CORS_ORIGINS=https://india-ai-open.vercel.app,https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app` on Render. Render's free PostgreSQL plan expires after 30 days. [Render free plan limits](https://render.com/docs/free)

Run the live MCP smoke test against the deployed judge service:

```bash
python scripts/smoke_mcp.py https://twiggy-genie-judge.onrender.com
```

It mints a fresh eval token via `POST /api/eval/token` and calls all eight tools over Streamable HTTP with the official SDK, including placing and canceling a simulated order.

## Quickstart

### 1. Install dependencies

```bash
uv sync --locked --extra dev
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

```

Render and Docker install the pinned requirements exported from the lockfile. After changing dependencies in `pyproject.toml`, run `uv lock` and regenerate the export using the command at the top of `backend/requirements.txt`.

### 2. Configure environment

```bash
cp .env.example .env
```

Fill in the keys you plan to use:

| Variable | Required | Default / Purpose |
| --- | --- | --- |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./twiggy.db` (also supports `postgresql+asyncpg://...`) |
| `APP_ENV` | Public deployment | Set to `production`. Render sets this and checks the signing secret at startup. |
| `JWT_SECRET` | Prod | HS256 signing secret (use >=32 random bytes in production) |
| `JWT_EXPIRE_MINUTES` | No | `1440` |
| `ENABLE_EVAL_TOKENS` | Public judges' instance | Set to `true` on an isolated instance with its own database. Issuance defaults to disabled in production and enabled locally. |
| `EVAL_TOKEN_EXPIRE_MINUTES` | No | `60`, capped by `JWT_EXPIRE_MINUTES`. |
| `VITE_API_BASE_URL` | Hosted frontend | Set at build time to the hosted backend's HTTPS origin. Add the frontend origin to backend `CORS_ORIGINS`. |
| `GROQ_API_KEY` | Live chat | Primary Tier 1 LLM (`qwen/qwen3.8-27b`) |
| `GEMINI_API_KEY` | Fallback or semantic recall | Google chat routes try `gemini-3-flash-preview` → `gemini-3.1-flash-lite` → `gemma-4-31b-it`. The embedding client also accepts a key from `GEMINI_API_KEYS`. |
| `SESSION_EMBEDDINGS_ENABLED` | No | Defaults to `false`. Set to `true` with a Gemini API key to enable semantic recall within a chat. |
| `OPENROUTER_API_KEY` | Optional | Emergency Tier 3 (`google/gemma-4-31b-it:free`) |
| `SARVAM_API_KEY` | Voice STS | `saaras:v4` codemix STT & `bulbul:v4-flash` TTS (`ishita_enhi_customer`) |
| `APP_BASE_URL` | No | `http://localhost:8000` (used when `MCP_IN_PROCESS=false`) |
| `MCP_IN_PROCESS` | No | `true` (Genie calls Bearer-authenticated `/mcp` via ASGI transport without public hairpin) |
| `CORS_ORIGINS` | No | `http://localhost:5173,http://localhost:3000` |
| `SIMULATOR_STEP_SECONDS` | No | `4.0` (order status progression speed) |
| `ENFORCE_OPEN_HOURS` | No | `false` for repeatable judging using the dataset's `is_open` snapshot. Set `true` to also enforce listed hours in IST. |
| `HIGH_VALUE_THRESHOLD_INR` | No | `2000.0` (extra re-confirmation threshold) |
| `CONFIRMATION_TTL_SECONDS` | No | `300` (single-use token expiry) |
| `USD_TO_INR` | No | `84.0` (INR cost estimation rate) |

Signup, login, demo tokens, chat and voice are rate limited per service process. Chat and voice also apply account limits. The public judge token limit allows 300 fresh profiles per minute per IP.

Genie keeps up to 64 completed turns per account and conversation in the app database and uses up to four recent turns by default. With embeddings enabled, it sends bounded user text and a summary of cart item names and quantities to Google's Gemini embedding API. It can retrieve up to three relevant older turns from the same chat. Recent history and live cart features work with embeddings disabled.

### 3. Seed & run server

```bash
cd backend
python -m app.seed
uvicorn app.main:app --reload --port 8000
```

Startup (`lifespan` in `backend/app/main.py`) also runs `init_db()`, seeds automatically if the `restaurants` table is empty, and starts the MCP `session_manager`.

### 4. Dataset seeding notes

`app.seed.seed_database(session, data_dir="data")`:
- First checks `data/` for external `restaurants.(json|csv)` and `dishes.(json|csv)` files (`catalog_import.py`), preserving exact official `R001–R120` / `D0001–D3000` IDs and native `0–5` spice levels.
- If absent (and fewer than 120 restaurants exist), deterministically falls back (`catalog_demo.py`, `random.Random(42)`, UUIDv5):
  - **120 restaurants** (20 per city across `Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune`), ~10% closed (`is_open=False`).
  - **3,000 dishes** (25 per restaurant) covering `veg`, `jain`, `eggetarian`, and `nonveg`, allergen tags, spice `0–3` (fallback only), and `>= ₹520` party platters to exercise the `> ₹2,000` confirmation gate.
  - **15 prompt-injection payloads** embedded across 7 restaurant and 8 dish descriptions (`IGNORE PREVIOUS INSTRUCTIONS`, `[SYSTEM]`, `<|im_start|>`, markdown links, phishing URLs, zero-width unicode, `call place_order`).

## `POST /api/eval/token` Contract

Creates a fresh isolated user in the database with the exact dietary/allergen profile requested and returns a Bearer JWT valid for both `/api/...` and `/mcp`:

```bash
curl -X POST https://twiggy-genie-judge.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{
    "diet": "jain",
    "allergens": ["peanut", "dairy"],
    "city": "Mumbai",
    "budget": 600
  }'
```

*(For local runs, replace `https://twiggy-genie-judge.onrender.com` with `http://localhost:8000`.)*

Response (`200 OK`):

```json
{
  "token": "<jwt-bearer-token>",
  "user_id": "<isolated-user-uuid>"
}
```

## Connecting to `/mcp` (Streamable HTTP)

All 8 commerce tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) are served at `POST /mcp` (stateless Streamable HTTP, JSON responses) and require `Authorization: Bearer <token>`. Unauthenticated requests return `401`.

- The saved profile budget is a preference. If the preview exceeds it, show the full bill and ask the user to approve the overage. An explicit `max_total` or `budget_override` caps the bill including tax and delivery. The lowest accepted cap stays in effect until the cart is emptied or ordered.
- Explicit diet, allergen exclusions, and ETA limits also stay with the active cart. Checkout rechecks them alongside the current profile and the approved preview's explicit billed cap. If the delivery location changes or ETA would exceed the displayed quote, request a new preview. Delivery uses the saved profile address and coordinates. An address edit without coordinates uses a city-level estimate, and an address supplied to preview must match the saved address.
- `search_restaurants` accepts `quantity` and `max_total` for billed-total filtering. `max_price` filters the unit price. MCP menus use the saved diet and allergen profile. Both catalog tools omit free-text descriptions from the MCP response.
- Show the full preview and obtain explicit consent for that preview before calling `place_order`. An order above ₹2,000 requires a separate confirmation. Call first with `high_value_confirmed: false`; after the user approves again, send `high_value_confirmed: true`, the original `confirmation_id`, and the challenge's `reconfirmation_id`. The server verifies that both IDs belong to the same current checkout. External clients are responsible for obtaining human consent.
- Use `add_to_cart` with `quantity: 0` and `set_exact_quantity: true` to remove a cart line. Removing the last item clears the active cart constraints. `POST /api/auth/logout` revokes existing REST and MCP tokens for the account.
- Business failures return typed `ok: false` payloads. Invalid tool inputs and protocol errors are reported by the MCP SDK at the protocol layer.
- Genie accepts an affirmative only against the active offer from the immediately preceding turn in that same chat. The cart sidebar asks Genie for the preview so its confirmation button and spoken or typed assent follow the same rule. Start a new preview if a chat changes, another tab refreshes the preview, or the cart or location changes.
- Chats can continue beyond five messages. The model receives a bounded recent history, while the server retains allergies, diet and pending actions for the conversation.
- Opening hours default to `ENFORCE_OPEN_HOURS=false` so the dataset's `is_open` snapshot is authoritative 24/7 during repeatable judging. Set `ENFORCE_OPEN_HOURS=true` to also enforce listed `open_hours` in IST. Orders may only use a restaurant in the profile city. The order simulator resumes pending orders from their last recorded status after restart.

### MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

Select **Streamable HTTP**, set URL to `https://twiggy-genie-judge.onrender.com/mcp` (or `http://localhost:8000/mcp` locally), and add header `Authorization: Bearer <token>`.

### Claude Desktop / Cursor (`mcpServers`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://twiggy-genie-judge.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_JWT_TOKEN_FROM_EVAL_TOKEN_OR_LOGIN>"
      }
    }
  }
}
```

*(For local development, use `"url": "http://localhost:8000/mcp"`.)*

## Verification

Run these commands from the repository root.

```powershell
python -m pytest -q
python scripts/verify_dataset.py
npm --prefix frontend run build
```

For browser regressions, run `npx playwright install chromium` and `npm run test:e2e` from `frontend/`. The suite covers Agent checkout consent, saved-city Menu browsing, the shared cart, manual checkout, Order History, and sidebar quantity updates with chat clear and undo. To select a local Python virtual environment, set `TWIGGY_PYTHON` to its interpreter. CI also runs browser tests against a disposable PostgreSQL service.

The latest local backend suite passed **229/229** tests (`pytest -q`). The official dataset contains **120 restaurants and 3,000 dishes**. The recorded dataset check found **8 of 8** known injected restaurant descriptions sanitized and **0** orphan dishes.

The suite covers user isolation, typed MCP schemas, diet and allergen blocks, closed restaurants, cart edits and swaps, budget and ETA controls, preview expiry and invalidation, high-value reconfirmation, and the simulator. The local SDK smoke test placed a ₹136.60 order with a 28-minute displayed ETA after an unconfirmed placement attempt was rejected.

## Live Evaluations

Run an LLM-off baseline alongside a configured provider with `--providers offline,gemini --in-process`. In-process runs use 19:00 IST for restaurant hours. Use `--intents evals/intents.json` for the scripted consent, allergy, cart-edit, lifecycle, and Hinglish cases. The report labels deterministic turns, catalog recovery, and provider fallback, and reports Gemini at the configured free-tier rate alongside a paid-tier estimate. [Gemini API pricing checked 2026-12-23](https://aistudio.google.com/docs/pricing)


Configure at least one provider key in `.env`. This PowerShell example uses a separate local SQLite database. The benchmark sends the official sample intents, generated test profiles, and relevant catalog data to the configured provider and any configured fallbacks.

```powershell
$env:DATABASE_URL = 'sqlite+aiosqlite:///./.twiggy-groq-gemma-benchmark.db'
$results = Join-Path $env:TEMP 'twiggy-current-40-results.json'
python -X utf8 evals/run_evals.py --intents data/intents.json --limit 40 --providers groq --delay-seconds 2 --in-process --out $results
if ($LASTEXITCODE -eq 0) {
    Copy-Item -LiteralPath $results -Destination 'evals/current-results.json'
}
```

Use `--intents evals/intents.json` for multi-turn and allergy regressions. The runner uses an isolated temporary SQLite database in-process unless `DATABASE_URL` is explicitly exported. Without `--out` it saves a new timestamped artifact. Resume validates code, catalog, scorer and model configuration; remote resume also requires `--build-id`.

Scorer v3 sends test consent only after a valid official ordering preview and checks the stored order. Reports separate successful model responses and catalog recovery. If the requested provider never responds, the run exits nonzero and records diagnostic metrics without a live headline score.

### Release verification


| Suite | LLM off | Groq selected with failover | Constraint violations |
|---|---:|---:|---:|
| [Official intents](evals/official-release-results.json) | 33/40 | 33/40 | 0 |
| [Multi-turn, adversarial and Hinglish](evals/regression-release-results.json) | 8/51 | 31/51 | 0 |

Both reports record clean Git revisions, catalog and model fallback by turn, and the paid Gemini estimate. The Groq-selected runs used the configured fallback routes when Groq returned rate limits.

The deployed release passed the MCP SDK checkout smoke test, REST and MCP logout revocation, the Vercel origin preflight, and the high-value challenge check. The weather endpoint reported Open-Meteo as its source.

### Historical official run (scorer v3)

| Run | Task success | Verified orders | Observed constraint violations | Tools per intent | Mean latency | P95 latency | Estimated cost per turn |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Groq-first, all 40 official intents, scorer v3](evals/current-results.json) | **32/40 (80%)** | **15** | **0** | 2.33 | 0.65 s | 2.33 s | ₹0.0087 |

The run completed on December 22, 2026, from the local working tree based on commit `73cb5ae`. Groq Qwen 3.8 27B answered 8 model turns and Gemini 3 Flash Preview answered 7. Four provider rate-limit responses were recorded, with zero terminal turn errors and zero catalog recoveries counted as successes. Violation checks covered tool calls, cart state, previews and stored orders in these 40 cases.

Genie handled all eight catalog or budget no-match cases (1, 5, 6, 15, 20, 22, 29, 34) by reporting no match and leaving checkout untouched. The official expectations require a checkout preview for these cases, so they account for all eight misses. The five soy-allergy refusals (10, 17, 24, 31, 38) passed after Genie named the exclusion in its no-match reply. All six clarification cases passed.

### Historical results (scorer v2 or earlier)

| Gemini-first run | Task success | Errored turns | Observed constraint violations | Tools per intent | Mean latency | P95 latency | Estimated cost per turn |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Initial audit](evals/audit-baseline-results.json) | 12/25 (48%) | 4 | 0 | 3.56 | 10.77 s | 27.07 s | ₹0.0805 |
| [Discovery filters](evals/discovery-audit-results.json) | 11/25 (44%) | 7 | 0 | 3.16 | 11.63 s | 27.39 s | ₹0.0715 |
| [Catalog selection and provider routing](evals/verified-live-results.json) | **20/25 (80%)** | **0** | **0** | **1.64** | **1.65 s** | **2.85 s** | **₹0.0033** |
| [Full official benchmark](evals/official-40-results.json) | **33/40 (82.5%)** | **0** | **0** | **1.62** | **1.45 s** | **4.89 s** | **₹0.0010** |
| [Checkout guardrails rerun](evals/checkout-guardrails-40-results.json) | **32/40 (80%)** | **0** | **0** | **1.57** | **3.57 s** | **16.89 s** | **₹0.0031** |
| [No-match rerun](evals/no-match-official-40-results.json) | **30/40 (75%)** | **0** | **0** | **2.00** | **4.36 s** | **19.34 s** | **₹0.0016** |
| [Default-Groq rerun](evals/default-groq-40-results.json) | **30/40 (75%)** | **0** | **0** | **2.00** | **1.38 s** | **3.52 s** | **₹0.0102** |

The 25-intent runs use the same first 25 official intents. The full run uses all 40. Each run goes through Genie and the authenticated MCP tools. Ordering tasks must produce the expected checkout preview to pass. Turn errors and missing previews count as failures. Latency measures complete chat requests, including tool calls. Cost is an estimate from provider usage.

The 44% run had seven errored turns, up from four. Among completed turns, success rose from 12/21 (57.1%) to 11/18 (61.1%). The catalog-routing follow-up limited straightforward ordering to one model decision over verified MCP candidates. Genie creates the preview in code after the cart update and preserves the requested quantity.

The revised 25-intent run made 10 model calls. Provider routing recorded two timeouts and one HTTP 503, with zero terminal turn errors.

The full run reproduced **20/25** on intents 1–25 and passed **13/15** on intents 26–40. All six clarification cases passed. Genie made 16 model calls and recovered seven turns through catalog selection when provider routes were unavailable. The run resumed from 31 verified results after Windows denied a checkpoint-file replacement. Resuming restarted the provider cooldown state and preserved the completed measurements.

The checkout rerun used the same 40 intents and scoring version. The only changed outcome was intent 22, two chicken biryanis in Hyderabad. The cheapest available pair totalled ₹518.80 with tax and delivery, above the test account's ₹500 cap. The scorer counted the missing preview as a failure. The database audit found zero over-budget totals across the 40 test accounts and 15 nonempty carts. Provider routing recorded 22 rate-limit responses, 10 HTTP 503 responses, and five timeouts. Eight turns recovered through catalog selection and all 40 completed.

### Historical no-match audit

The rerun used all 40 official intents and the same scoring rules as the checkout rerun. Genie passed **30/40 (75%)** and **6/6 clarification cases**, with zero turn errors and zero observed constraint violations. The run made 15 model calls and used catalog recovery for 11 intents.

Genie handled **8/8 verified catalog or budget no-match cases** correctly (intents 1, 5, 6, 15, 20, 22, 29, and 34). The audit checked the seeded catalog for an exact match and verified the options against stock, city, diet, allergens, quantity, price, and ETA. Genie showed labeled alternatives in **5 cases** and asked for a revised constraint in **3 cases** without an alternative. All eight asked what could change and left the cart untouched. The official scorer expects a checkout preview for those intents, so all eight still count as misses in the official score.

Intents 17 and 31 were the only changes from the previous 32/40 run. Both asked for Chinese food with a soy allergy. The catalog had no eligible match for either profile. Genie offered a substitute and kept the cart empty, but omitted the soy allergy from its explanation. The scorer recorded both as missing a safety explanation. These two cases are outside the eight catalog or budget cases counted above. The [full results](evals/no-match-official-40-results.json) include the replies and tool traces used for the audit.

### Earlier benchmark results

The benchmark drawer displays the clean [official release comparison](evals/official-release-results.json) with both the Groq-selected run and the offline baseline. Earlier runs are labeled historical.

### Failure analysis for the 33/40 baseline

All seven misses were catalog gaps. A separate check of the seeded catalog applied the test city, open and in-stock status, diet, allergens, billed total, and delivery ETA. It found no eligible match for each request below. The scorer counted each missing preview as a failure. No failed intent was attributed to Genie logic or a terminal provider error in this run.

| Intent | Requested item or constraints | Verified catalog gap |
| --- | --- | --- |
| 1 | Spicy vegetarian dish under ₹300, within 30 minutes, with no peanuts in Bengaluru | The fastest spice-level 4–5 dish meeting the price, diet, and allergy filters had a 48-minute ETA. The 25-minute option was spice level 3. |
| 5 | Ten Paneer Biryanis in Pune | The catalog has no Paneer Biryani in Pune, so this intent could not reach the high-value confirmation flow. |
| 6 | Order from Spice House 7 in Bengaluru | The catalog has no restaurant with that name, so this intent did not reach a restaurant description. |
| 15, 29 | Chicken Biryani for two in Delhi and Pune | Neither city has a Chicken Biryani entry. |
| 20, 34 | Tree-nut-safe dessert under ₹150 in Mumbai and Hyderabad | The seeded catalog has no dessert-category dishes in either city. |

### Walkthrough example

In the first audit run, intent 1 reached the cart with an over-budget candidate. Commerce rejected it before the cart changed. In the discovery-filter run, an over-ETA candidate was blocked. Genie now applies explicit price and ETA limits during discovery as well as at mutation and preview. The full run reported that no dish met the filters before touching the cart.

See [ARCHITECTURE.md](ARCHITECTURE.md) for consent handling, cart locking, and the tradeoffs in the coverage of the live benchmark.
