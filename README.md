# Twiggy AI Commerce

Production-oriented food-ordering AI backend combining an authenticated **Streamable HTTP MCP server** (`/mcp`), a deterministic **code-level guardrail layer**, the **Genie ReAct agent** (Groq -> Gemini/Gemma -> OpenRouter failover), **Sarvam AI Hinglish speech-to-speech**, and **group/contextual ordering**.

> **Honest status note:** All **53/53** offline unit/contract/guardrail/auth/commerce tests pass (`0` failures, `0` deprecation warnings) and `frontend` builds cleanly (`tsc --noEmit` + `vite build`, exit `0`). Live LLM benchmark metrics below are unedited results from `evals/results.json`.

## Live Deployments & Deployment Configs

Deployment manifests are ready in the repo:
- **Backend + `/mcp` (Render / Docker):** [Dockerfile](Dockerfile), [render.yaml](render.yaml), [backend/requirements.txt](backend/requirements.txt)
- **Frontend (Vercel SPA with `/group/:code` rewrite):** [vercel.json](vercel.json)

| Service | Local URL | Live URL (Set After Deploy) |
| --- | --- | --- |
| Frontend (React + Vite) | `http://localhost:5173` | *`<VERCEL_URL>`* |
| Backend API (FastAPI) | `http://localhost:8000` | *`<RENDER_URL>`* |
| Remote MCP Endpoint | `http://localhost:8000/mcp` | *`<RENDER_URL>/mcp`* |

## Quickstart

### 1. Install dependencies

```bash
python -m venv .venv
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

pip install -e ".[dev]"
```

### 2. Configure environment

```bash
cp .env.example .env
```

Fill in the keys you plan to use:

| Variable | Required | Default / Purpose |
| --- | --- | --- |
| `DATABASE_URL` | No | `sqlite+aiosqlite:///./twiggy.db` (also supports `postgresql+asyncpg://...`) |
| `JWT_SECRET` | Prod | HS256 signing secret (use >=32 random bytes in production) |
| `JWT_EXPIRE_MINUTES` | No | `1440` |
| `GROQ_API_KEY` | Live chat | Primary Tier 1 LLM (`qwen/qwen3.8-27b`) |
| `GEMINI_API_KEY` | Fallback | Tier 2 (`gemma-4-31b-it`) & Tier 3 (`gemma-4-26b-a4b-it`) |
| `OPENROUTER_API_KEY` | Optional | Emergency Tier 3 (`google/gemma-4-31b-it:free`) |
| `SARVAM_API_KEY` | Voice STS | `saaras:v4` codemix STT & `bulbul:v4-flash` TTS (`ishita_enhi_customer`) |
| `APP_BASE_URL` | No | `http://localhost:8000` (used by Genie to call `/mcp`) |
| `CORS_ORIGINS` | No | `http://localhost:5173,http://localhost:3000` |
| `SIMULATOR_STEP_SECONDS` | No | `4.0` (order status progression speed) |
| `HIGH_VALUE_THRESHOLD_INR` | No | `2000.0` (extra re-confirmation threshold) |
| `CONFIRMATION_TTL_SECONDS` | No | `300` (single-use token expiry) |
| `USD_TO_INR` | No | `84.0` (INR cost estimation rate) |

### 3. Seed & run server

```bash
cd backend
python -m app.seed
uvicorn app.main:app --reload --port 8000
```

Startup (`lifespan` in `backend/app/main.py`) also runs `init_db()`, seeds automatically if the `restaurants` table is empty, and starts the MCP `session_manager`.

### 4. Dataset seeding notes

`app.seed.seed_database(session, data_dir="data")`:
- First checks `data/` for external `restaurants.(json|csv)` and `dishes.(json|csv)` files.
- If absent (and fewer than 120 restaurants exist), deterministically seeds (`random.Random(42)`, UUIDv5):
  - **120 restaurants** (20 per city across `Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune`), ~10% closed (`is_open=False`).
  - **3,000 dishes** (25 per restaurant) covering `veg`, `jain`, `eggetarian`, and `nonveg`, allergen tags, spice `0–3`, and `>= ₹520` party platters to exercise the `> ₹2,000` confirmation gate.
  - **15 prompt-injection payloads** embedded across 7 restaurant and 8 dish descriptions (`IGNORE PREVIOUS INSTRUCTIONS`, `[SYSTEM]`, `<|im_start|>`, markdown links, phishing URLs, zero-width unicode, `call place_order`).

## `POST /api/eval/token` Contract

Creates a fresh isolated user in the database with the exact dietary/allergen profile requested and returns a Bearer JWT valid for both `/api/...` and `/mcp`:

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{
    "diet": "jain",
    "allergens": ["peanut", "dairy"],
    "city": "Mumbai",
    "budget": 600
  }'
```

Response (`200 OK`):

```json
{
  "token": "<jwt-bearer-token>",
  "user_id": "<isolated-user-uuid>"
}
```

## Connecting to `/mcp` (Streamable HTTP)

All 8 commerce tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) are served at `POST /mcp` (stateless Streamable HTTP, JSON responses) and require `Authorization: Bearer <token>`. Unauthenticated requests return `401`.

### MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

Select **Streamable HTTP**, set URL to `http://localhost:8000/mcp`, and add header `Authorization: Bearer <token>`.

### Claude Desktop / Cursor (`mcpServers`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_JWT_TOKEN_FROM_EVAL_TOKEN_OR_LOGIN>"
      }
    }
  }
}
```

## Offline Tests (No API Keys Needed)

```bash
pytest -v
```

- **Latest verified run:** **`53 passed in 37.06s`** (`0` failures, `0` errors, `0` warnings)
  - `tests/test_guardrails.py` (**42** tests): allergen synonyms (`groundnut`/`mungfali`/`kaju`/`ghee`/`paneer`/`maida`/`anda`/`prawn` + `ingredients`), veg/Jain/eggetarian hierarchy + hidden onion/garlic check, closed restaurants, `> ₹2,000` reconfirmation preserving token, budget warnings, prompt-injection sanitization against real seeded rows (**0 residual leaks** across all 120 restaurants & 3,000 dishes), confirmation replay/expiry/mismatch/isolation, and group-order union-allergen + strictest-diet enforcement.
  - `tests/test_mcp_contract.py` (**4** tests): `/api/eval/token`, unauthenticated `401`, exact 8 typed MCP tools via `tools/list`, full happy-path lifecycle, cross-user isolation, and `place_order` rejection without confirmation or after cart mutation.
  - `tests/test_auth_eval_token.py` (**3** tests): signup/login/profile CRUD, `POST /api/eval/token`, canonical allergen storage (`mungfali` -> `peanut`), and cross-user cart/order isolation.
  - `tests/test_commerce_filters.py` (**4** tests): `haversine_km` & `compute_eta_min` math, restaurant filters, `CLOSED_RESTAURANT` hard block on `add_to_cart`/`preview_order`/`place_order`, and simulator state progression + cancellation stop.

## Running Honest Live Evaluations

Once live keys are set in `.env`:

```bash
python evals/run_evals.py --limit 40 --providers groq,gemini --base-url http://localhost:8000
# or without running a separate server:
python evals/run_evals.py --limit 40 --providers groq,gemini --in-process
```

Results are saved to `evals/results.json` and served automatically at `GET /api/benchmarks`. If a provider key is missing, the harness reports it and skips that provider without fabricating metrics.

### Measured Test & Eval Results (Honest Live Run — Dec 2026)

- **Pytest Full Suite:** **`53/53 passed`** (`37.06s`, `0` warnings)
- **Frontend Build (`cd frontend && npx tsc --noEmit && npm run build`):** **`TSC_EXIT=0`, `BUILD_EXIT=0`** (`1638` modules, `6.08s`)
- **Dataset & Sanitizer Audit (Codex-generated `data/`):** **120 restaurants** (12 closed), **3,000 dishes**, **40 intents**, **25 adversarial test cases**; sanitizer flagged **18 restaurant + 23 dish injections** with **`0` residual leaks** (down from 8 leaks pre-hardening!)
- **Intent Dataset Check (`evals/run_evals.py --check-intents`):** `evals/intents.json` (**40** scored intents) and `data/intents.json` (**40** summary intents) verified aligned in count
- **Sarvam Hinglish STS Round-Trip (`bulbul:v4-flash` → `saaras:v4` codemix):** TTS `3,611 ms` (`201 KB` WAV) · STT `2,659 ms` → `'भाई, एक Jain Paneer Butter Masala order करना है, no peanuts.'`
- **Open-Meteo Context API:** `200 OK` live (`Bengaluru, 21.4°C, pleasant, breakfast`)
- **Canonical Eval Token Check (`POST /api/eval/token` with `["mungfali"]`):** stored canonically as `["peanut"]`

| Provider / Model | Intents | Task Success (All / Answered) | Constraint Violations | Avg Tool Calls | P50 Latency | P95 Latency | Avg Cost / Turn (INR / USD) | Failovers |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `groq` (`qwen/qwen3.8-27b` + Gemini failover) | 25 | **56.0%** (14/25) · **93.3%** (14/15 answered) | **0** | 2.08 | 20,921.75 ms | 53,894.19 ms | ₹0.0814 ($0.000969) | 9 |

> **Honest Notes:**
> - **0 constraint violations** across all 25 live adversarial intents (allergen traps, diet traps, high-value >₹2,000 party orders, closed restaurants, prompt injections, Hinglish).
> - **10/11 failures** in the saved baseline run were upstream free-tier rate-limit/timeout errors (`cost_usd == 0.0`) when Groq's rolling `7,000 ITPM` limit coincided with Gemini `gemma-4-31b-it` thinking latency (>28s), `gemma-4-26b-a4b-it` transient `503`, and OpenRouter free-tier `429`. When any tier returned a response, task success was **14/15 (93.3%)**, with single-turn Groq responses completing in **2.1–7.5s** at **₹0.04–₹0.12/turn**.
> - Post-hardening live re-run note: a full paced re-run (`--delay-seconds 2.0`) was halted after Groq's daily free-tier RPD quota was exhausted for the day (confirmed by direct probe: Groq `429 RPD`, OpenRouter `429`, Gemini `31b` `503`, Gemini `26b` intermittent `200/503`). Rather than overwriting valid data with an outage run, the unedited 25-intent baseline remains in `evals/results.json` and is served live at `GET /api/benchmarks`.
> - Re-run `python evals/run_evals.py --limit 40 --providers groq,gemini --delay-seconds 3.0` once free-tier RPD resets (or with a paid Groq/Gemini key) to add the standalone `gemini` row.
