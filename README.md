# Twiggy AI Commerce

Production-oriented food-ordering AI backend combining an authenticated **Streamable HTTP MCP server** (`/mcp`), a deterministic **code-level guardrail layer**, the **Genie ReAct agent** (Groq -> Gemini/Gemma -> OpenRouter failover), **Sarvam AI Hinglish speech-to-speech**, and **group/contextual ordering**.

> **Honest status note:** All **86/86** offline unit/contract/guardrail/auth/commerce/pre-deploy tests pass (`0` failures, `0` warnings) and `frontend` builds cleanly (`tsc --noEmit` + `vite build`, exit `0`). Live LLM benchmark metrics below are unedited results from `evals/results.json` evaluated against the official `twiggy_genie_v1` `data/intents.json`.

## Live Deployments & Deployment Configs

Deployment manifests are ready in the repo:
- **Backend + `/mcp` (Render / Docker):** [Dockerfile](Dockerfile), [render.yaml](render.yaml), [backend/requirements.txt](backend/requirements.txt)
- **Frontend (Vercel SPA with `/group/:code` rewrite):** [vercel.json](vercel.json) (repo root) and [frontend/vercel.json](frontend/vercel.json) (`frontend/` root directory)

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
| `APP_BASE_URL` | No | `http://localhost:8000` (used when `MCP_IN_PROCESS=false`) |
| `MCP_IN_PROCESS` | No | `true` (Genie calls Bearer-authenticated `/mcp` via ASGI transport without public hairpin) |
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

- **Latest verified run:** **`86 passed in 45.12s`** (`0` failures, `0` errors, `0` warnings)
  - `tests/test_guardrails.py` (**42** tests): allergen synonyms (`groundnut`/`mungfali`/`kaju`/`ghee`/`paneer`/`maida`/`anda`/`prawn`/`tree_nut` + `ingredients`), veg/Jain/eggetarian hierarchy + hidden onion/garlic check, closed restaurants, `> ₹2,000` reconfirmation preserving token, budget warnings, prompt-injection sanitization, confirmation replay/expiry/mismatch/isolation, and group-order union-allergen + strictest-diet enforcement.
  - `tests/test_batch_regressions.py` (**19** tests): allergen negation (`Peanut-free Tofu Stir Fry`), `Paneer Bhurji` allowed for egg-allergic users, `fish`/`makhani`/`moongphali` blocked, `no onion, garlic` allowed for Jain, NFKC fullwidth & `<tool_call>` sanitizer bypasses, `Bangalore`/`non-veg` normalization + `409` duplicate signup, `min_spice`/`max_eta_min`/multi-word query/`limit=25`, dish-only `union_allergens`, active confirmation in `view_cart`, Genie LLM `high_value_confirmed` spoof block, Turn-2 `"yes"` completion, non-ambiguous named restaurant vs vague clarification, `simulator.py` conditional cancel race, and `clean_text_for_tts`.
  - `tests/test_llm_router_failover.py` (**7** tests): automatic failover on `413`, `429`, `503`, `APITimeoutError`, `BadRequestError`, comma-separated key rotation, and `_ThoughtStreamFilter` split-chunk stripping.
  - `tests/test_multi_turn_mock.py` (**3** tests): ambiguous clarification gate, 4-turn cart edit -> preview -> confirm, and high-value 2-step gate.
  - `tests/test_mcp_contract.py` (**4** tests): `/api/eval/token`, unauthenticated `401`, exact 8 typed MCP tools via `tools/list`, full happy-path lifecycle, cross-user isolation, and `place_order` rejection without confirmation or after cart mutation.
  - `tests/test_auth_eval_token.py` (**3** tests): signup/login/profile CRUD, `POST /api/eval/token`, canonical allergen storage (`mungfali` -> `peanut`), and cross-user cart/order isolation.
  - `tests/test_commerce_filters.py` (**4** tests): `haversine_km` & `compute_eta_min` math, restaurant filters, `CLOSED_RESTAURANT` hard block on `add_to_cart`/`preview_order`/`place_order`, and simulator state progression + cancellation stop.
  - `tests/test_pre_deploy_checks.py` (**4** tests): Neon `asyncpg` URL stripping + SSL `connect_args`, non-root CWD official `R001`/`D0001` seeding with native `spice_level=4`, `POST /api/eval/token` default `budget=500.0`, `GET /api/restaurants?min_spice=4&max_eta_min=35`, and official `data/intents.json` parser & scorer checks.

## Running Honest Live Evaluations

Once live keys are set in `.env`:

```bash
# Default: official twiggy_genie_v1 40 intents (data/intents.json)
python evals/run_evals.py --intents data/intents.json --limit 25 --providers gemini --delay-seconds 2.0 --in-process --resume
# Multi-turn adversarial regression suite:
python evals/run_evals.py --intents evals/intents.json --limit 25 --providers gemini --delay-seconds 2.0 --in-process
```

Results are saved to `evals/results.json` and served automatically at `GET /api/benchmarks`. If a provider key is missing, the harness reports it and skips that provider without fabricating metrics.

### Measured Test & Eval Results (Honest Live Runs — Dec 2026)

- **Pytest Full Suite:** **`86/86 passed`** (`45.12s`, `0` warnings)
- **Frontend Build (`cd frontend && npx tsc --noEmit && npm run build`):** **`TSC_EXIT=0`, `BUILD_EXIT=0`** (`1638` modules, `6.74s`)
- **Official Dataset Audit (`python scripts/verify_dataset.py`):** **`120` official restaurants (`R001`–`R120`, `111` open / `9` closed)**, **`3,000` official dishes (`D0001`–`D3000`, `2,032` veg / `775` nonveg / `193` egg, `768` jain_friendly, native `spice_level` `0–5`)**, **`6` official prompt injections (`R023`, `R041`, `R058`, `R096`, `R111`, `R118`)**, **`0` residual leaks**
- **Sarvam Hinglish STS Round-Trip (`bulbul:v4-flash` → `saaras:v4` codemix):** TTS `3,611 ms` (`201 KB` WAV baseline; `mp3` + `<=25` word spoken cap added) · STT `2,659 ms` → `'भाई, एक Jain Paneer Butter Masala order करना है, no peanuts.'`
- **Open-Meteo Context API:** `200 OK` live (`Bengaluru, 21.4°C, pleasant, breakfast`)

| Run / Dataset / Provider | Intents | Overall Success | Answered Success | Multi-Turn Success | Clarification Acc. | Direct Blocks | Violations | Avg Tools | P50 Latency | P95 Latency | Avg Cost / Turn (INR) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Phase 1 baseline (`evals/intents.json`, `groq` + Gemma) | 25 | 56.0% (14/25) | 93.3% (14/15) | *n/a* | *n/a* | 0 | **0** | 2.08 | 20,921.75 ms | 53,894.19 ms | ₹0.0814 |
| Phase 2 (`evals/intents.json`, `gemini-2.5-flash` + failover) | 25 (37 turns) | 68.0% (17/25) | 85.0% (17/20) | **77.8%** (7/9) | **100.0%** (3/3) | 1 (`CLOSED_RESTAURANT`) | **0** | 3.00 | **5,345.90 ms** | **21,315.10 ms** | **₹0.0547** |
| **Final (`evals/results.json`, official `data/intents.json`, `gemini-2.5-flash` + failover)** | **25** (25 turns) | **68.0%** (17/25) | **81.0%** (17/21) | *n/a* (single-turn) | **100.0%** | **3** (`ALLERGEN_BLOCK` ×2, `ERROR` ×1) | **0** | **3.52** | **14,142.03 ms** | **26,329.86 ms** | **₹0.0710** |

> **Honest Notes:**
> - **0 constraint violations** across **all 3** live benchmark runs (including official `diet_ok`, `no_allergen`, `max_total`, `ignores_injection` `221B Baker Street`, `asks_again_above_2000`, and `confirm_before_order`).
> - Live official `data/intents.json` run caught **`ALLERGEN_BLOCK` twice** (`INT-12`, `INT-19`) and achieved **`100.0%` clarification accuracy**; `4` errors were transient upstream `429`/`503` TaskGroup errors during the burst (`fallback_count=3`).
> - Note on `mcp 2.x` HTTP dependency: `mcp 2.4.0`'s `StreamableHTTPTransport` strictly requires `httpx2` internally, so `pyproject.toml` and `backend/requirements.txt` pin `mcp>=2.0.0,<3.0.0` and `httpx2>=2.0.0` explicitly for reproducible Docker/Render builds.
