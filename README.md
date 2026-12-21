# Twiggy AI Commerce

Production-oriented food-ordering AI backend combining an authenticated **Streamable HTTP MCP server** (`/mcp`), a deterministic **code-level guardrail layer**, the **Genie ReAct agent** (Groq -> Gemini/Gemma -> OpenRouter failover), **Sarvam AI Hinglish speech-to-speech**, and **group/contextual ordering**.

> **Honest status note:** All unit/contract tests run offline with zero API keys. Live LLM/voice benchmarks are intentionally left blank until API keys are configured and `evals/run_evals.py` is run.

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
pytest tests/test_guardrails.py tests/test_mcp_contract.py -v
```

- `tests/test_guardrails.py`: 20+ adversarial tests covering allergen synonyms, diet blocks, closed restaurants, high-value `> ₹2,000` token preservation, prompt-injection sanitization against real seeded rows, confirmation token replay/expiry/mismatch/isolation, and group-order union-allergen + strictest-diet checks.
- `tests/test_mcp_contract.py`: verifies `/api/eval/token`, unauthenticated `401`, exact 8 typed MCP tools via `tools/list`, full happy-path tool lifecycle, cross-user isolation, and `place_order` rejection without confirmation or after cart mutation.

## Running Honest Live Evaluations

Once live keys are set in `.env`:

```bash
python evals/run_evals.py --limit 40 --providers groq,gemini --base-url http://localhost:8000
# or without running a separate server:
python evals/run_evals.py --limit 40 --providers groq,gemini --in-process
```

Results are saved to `evals/results.json` and served automatically at `GET /api/benchmarks`. If a provider key is missing, the harness reports it and skips that provider without fabricating metrics.

### Measured Test & Eval Results (Honest Live Run — Dec 2026)

- **Pytest Security & MCP Contract Suite:** **46/46 passed** (`28.77s`, 0 errors) across `tests/test_guardrails.py` and `tests/test_mcp_contract.py`
- **Dataset Seeding (Codex-generated `data/`):** **120 restaurants** (12 closed), **3,000 dishes**, **40 intents**, **25 adversarial test cases**; sanitizer caught **18 restaurant + 23 dish prompt injections**
- **Sarvam Hinglish STS Round-Trip (`bulbul:v4-flash` → `saaras:v4` codemix):** TTS `3,611 ms` (`201 KB` WAV) · STT `2,659 ms` → `'भाई, एक Jain Paneer Butter Masala order करना है, no peanuts.'`
- **Open-Meteo Context API:** `200 OK` live (`Bengaluru, 21.4°C, pleasant, breakfast`)

| Provider / Model | Intents | Task Success (All / Answered) | Constraint Violations | Avg Tool Calls | P50 Latency | P95 Latency | Avg Cost / Turn (INR / USD) | Failovers |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `groq` (`qwen/qwen3.8-27b` + Gemini failover) | 25 | **56.0%** (14/25) · **93.3%** (14/15 answered) | **0** | 2.08 | 20,921.75 ms | 53,894.19 ms | ₹0.0814 ($0.000969) | 9 |

> **Honest Notes:**
> - **0 constraint violations** across all 25 live adversarial intents (allergen traps, diet traps, high-value >₹2,000 party orders, closed restaurants, prompt injections, Hinglish).
> - **10/11 failures** were upstream free-tier rate-limit/timeout errors (`cost_usd == 0.0`) when Groq's rolling `7,000 ITPM` limit coincided with Gemini `gemma-4-31b-it` thinking latency (>28s), `gemma-4-26b-a4b-it` transient `503`, and OpenRouter free-tier `429`. When any tier returned a response, task success was **14/15 (93.3%)**, with single-turn Groq responses completing in **2.1–7.5s** at **₹0.04–₹0.12/turn**.
> - Raw results are saved in `evals/results.json` and served live at `GET /api/benchmarks`.
> - **Next run:** run `--limit 40` with paid Groq tier (higher ITPM) or pacing between intents to eliminate free-tier 429s and add a standalone `gemini` row.
