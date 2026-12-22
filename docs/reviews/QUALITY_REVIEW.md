> Historical internal review. Findings and scores describe the reviewed snapshot.

# Twiggy Genie — Quality Review

**Review Date:** 2026-12-22  
**Reviewer:** Lead reviewer consolidating 8 independent category sub-agents (all run on **Gemini Helium (Medium)**; *note: GPT-6.2 Sol was unavailable in this environment, and the user explicitly selected Gemini Helium (Medium)*)  
**Scope:** Full read-only review of existing codebase, tests, configs, datasets, eval artifacts, and documentation. **No application code was modified.**

> [!NOTE]
> The full original problem statement / checklist text was not pasted into this conversation. Sub-agents reviewed against the checklist requirements specified in the review request plus repository documentation (`README.md`, `ARCHITECTURE.md`, `AUDIT_REPORT.md`, `data/OFFICIAL_DATASET_README.md`).

---

## 1. Scorecard

| # | Category | Score | Max | Summary |
| --- | --- | :---: | :---: | --- |
| 1 | Auth and data model | **8.0** | 10 | Strong eval-token isolation, secret validation, and canonical normalization; docked for disabled SQLite FKs, sync bcrypt in async routes, missing email/city validation, and stale `backend/twiggy.db`. |
| 2 | Commerce API | **11.5** | 15 | Solid closed-restaurant, ETA, bill math, cart-lock, and order-isolation invariants; docked for unauthenticated group endpoints, REST/service filter drift, `cancel_order` history race, and inconsistent HTTP statuses. |
| 3 | MCP server | **18.0** | 20 | Strong stateless Streamable HTTP `MCPServer` with 8 typed tools, `ContextVar` isolation, and clean OpenAI schema flattening; docked for permissive `/mcp` CORS `*`, `max_price` inf/NaN gap, `diet` alias bypass, and default `limit` drift. |
| 4 | Agent quality | **16.0** | 20 | Strong Ask-vs-Act preflight, atomic 5-turn cap, single-dish fast path, failover router, thought filter, and `thought_signature` preservation; docked for no-match diagnostic gaps, conjoined-cap refinement bug, SSE/JSON parity, and telemetry accuracy. |
| 5 | Guardrails | **13.0** | 15 | Strong deterministic diet/allergen/budget/ETA enforcement, atomic single-use confirmation tokens, strict `> ₹2,000` double-confirmation, spoofing blocks, and clean sanitizer; docked for Jain root-veg gap, negation-exemption edge case, and prompt-only scope rule. |
| 6 | Evals | **6.5** | 10 | Honest end-to-end harness with zero-tolerance safety scoring; docked for misleading `model_label` in `default-groq-40-results.json`, 60–62.5% zero-LLM fast-path dominance, stale `/api/benchmarks` output, loose keyword checks, and zero committed multi-turn results. |
| 7 | Engineering | **7.5** | 10 | Clean Vite/TS build, synced packaging, Neon SSL normalization, and good `.gitignore`; docked for raw exception leaks, dirty working tree with stray artifacts, unauthenticated telemetry/benchmarks, unconditional localhost CORS regex, stale routing docs, and monolithic files. |
| | **Core Total** | **80.5** | **100** | **Strong core safety & MCP architecture; needs hardening around error leaks, unauth endpoints, eval honesty/freshness, and doc/repo cleanup.** |
| 8 | **Bonus features** | **21.0** | **30** | Real Sarvam voice STS, group ordering, context-aware recommender, preference memory, failover router + telemetry drawer, order simulator + SSE, and Hinglish/Ask-vs-Act. External live APIs/deployments unverified here. |

### Bonus Features Breakdown (`21.0 / 30`)

| Bonus Feature | Score | Max |
| --- | :---: | :---: |
| Voice STS (Sarvam AI) | 3.5 | 5 |
| Group ordering | 3.5 | 5 |
| Context-aware recommendations (IST + weather) | 3.0 | 5 |
| Preference memory | 2.0 | 3 |
| Multi-tier LLM failover + telemetry dashboard | 4.0 | 5 |
| Real-time order tracking simulator + SSE | 3.0 | 4 |
| Hinglish support & Ask-vs-Act preflight | 2.0 | 3 |

---

## 2. Overall Assessment & Top Blockers

Twiggy Genie has a genuinely well-engineered safety core: code-level diet and allergen validation, closed-restaurant blocking, atomic single-use confirmation tokens bound to `(user_id, cart_hash)`, strict high-value (`> ₹2,000`) double-confirmation, LLM `place_order` / `high_value_confirmed` spoofing prevention, clean prompt-injection sanitization across all `8` injected official restaurant rows, and a well-typed stateless Streamable HTTP MCP server (`8` tools).

### Most Important Blockers / High-Severity Issues

1. **Unauthenticated Group Order read/join/add endpoints & exposed `host_user_id`** (`backend/app/commerce/routes.py:382-421`, `backend/app/schemas/contracts.py:466-477`) — anyone with a 6-char share code can read member diets/allergens and `host_user_id`, lock the group with restrictive diets, or spam items with no rate/size limits.
2. **Raw exception messages leaked to clients** (`backend/app/agent/routes.py:85, 114-115, 192`) — `/api/chat/stream`, `/api/chat`, and `/api/benchmarks` return `str(exc)` directly to callers.
3. **Misleading eval model attribution & 60–62.5% zero-LLM fast-path dominance** (`evals/default-groq-40-results.json`, `evals/run_evals.py`, `backend/app/agent/routes.py:175-182`) — `default-groq-40-results.json` is labeled `qwen3.8-27b-default-pipeline` even though `0` calls went to Qwen (`10` `openai/gpt-oss-120b`, `5` `gemini-3-flash-preview`); `/api/benchmarks` still serves an older 25-intent run; `evals/intents.json` (13 multi-turn scenarios) has zero committed results.
4. **No-match diagnostic skips `cuisine`-only queries and ignores turn-level constraints** (`backend/app/agent/genie.py:546-567, 953-961`) — directly affects soy-allergy Chinese queries (eval intents 17 & 31) and any turn-level diet/allergen/budget filter.
5. **SQLite foreign keys disabled (`PRAGMA foreign_keys = 0`)** (`backend/app/db/session.py:53-65`) — declared `ondelete` constraints are not enforced on SQLite, risking divergence from PostgreSQL.
6. **Dirty working tree with stray artifacts & stale model-routing docs** — 37 modified files, 10 untracked files (including `Dataset.zip` and `tanishq-garg-2007-indiaaiopen-8a5edab282632443.txt`), and docs (`README.md`, `ARCHITECTURE.md`) still describing `gemma-4-31b-it` → `gemma-4-26b-a4b-it` instead of the active `gemini-3-flash-preview` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` chain.

*(Zero `Critical` code-level safety bypasses were found across diet, allergen, closed-restaurant, or confirmation-token enforcement.)*

---

## 3. Findings Grouped by Category

### Category 1: Auth and Data Model (`8.0 / 10`)

#### Confirmed Issues
- **[High] SQLite foreign keys disabled (`PRAGMA foreign_keys = 0`)**
  - **Evidence:** `backend/app/db/session.py:53-65` (no `connect` listener running `PRAGMA foreign_keys=ON`); verified live on both `twiggy.db` and `backend/twiggy.db` (`PRAGMA foreign_keys: (0,)`).
  - **Impact:** Declared `ondelete="CASCADE"` / `RESTRICT` / `SET NULL` constraints in `backend/app/db/models.py` are not enforced on SQLite, creating orphan-row risk and PostgreSQL divergence.
  - **Fix:** Attach a SQLAlchemy `connect` event listener on SQLite engines to execute `PRAGMA foreign_keys=ON`.
- **[Medium] Blocking `bcrypt` on the async event loop**
  - **Evidence:** `backend/app/auth/security.py:23-33`, called synchronously in `async def` routes at `backend/app/auth/routes.py:59, 89, 146`.
  - **Impact:** Concurrent signup/login/`eval/token` requests block the event loop and degrade latency.
  - **Fix:** Offload `hash_password` and `verify_password` with `asyncio.to_thread(...)`.
- **[Medium] Non-seeded cities silently fall back to Bengaluru coordinates; email format unvalidated**
  - **Evidence:** `backend/app/auth/routes.py:42-47, 56, 113-117, 141-142`; `backend/app/schemas/contracts.py:124-141` (`email` is plain `str`).
  - **Impact:** Unknown cities get Bengaluru lat/lng (wrong ETA/distance), and malformed emails can register.
  - **Fix:** Validate emails with `EmailStr`/regex and either reject non-seeded cities with `422` or explicitly flag unseeded locations.
- **[Medium] Unauthenticated `POST /api/eval/token` has no rate limit or user cleanup**
  - **Evidence:** `backend/app/auth/routes.py:133-163` (properly disabled by default in production via `config.py:59-61`).
  - **Impact:** On public eval instances with `ENABLE_EVAL_TOKENS=true`, unlimited `eval-*@eval.twiggy.local` rows and sync bcrypt work can be triggered.
  - **Fix:** Add IP/global rate limiting and periodic TTL cleanup for expired eval users.
- **[Low] Ad-hoc schema migrations and stale `backend/twiggy.db`**
  - **Evidence:** `backend/app/db/session.py:82-108` (`create_all` + manual `ALTER TABLE`); `backend/twiggy.db` is missing the `chat_conversations` table (root `twiggy.db` has all 9 tables).
  - **Impact:** Schema drift between environments and fragile upgrades.
  - **Fix:** Adopt Alembic migrations and remove/re-init stale `backend/twiggy.db`.
- **[Low] Minor data model gaps vs official dataset**
  - **Evidence:** `backend/app/db/models.py:64-78` omits `open_hours`; `models.py:187` (`TelemetryLog.user_id`) has no FK to `users.id`; `backend/app/seed.py:165` stores raw lowercase `tree_nut` without `normalize_allergens`.
  - **Impact:** Minor ingest/normalization inconsistency (`safety.py` normalizes at runtime).
  - **Fix:** Store `open_hours` if needed, normalize allergens during seeding, and add/document the `TelemetryLog.user_id` FK decision.

#### Risks & Doc Discrepancies
- `README.md:80` says spice `0–3` (synthetic fallback) and `data/OFFICIAL_DATASET_README.md:10` says `1 to 5`; actual `data/dishes.json` contains `[0, 1, 2, 3, 4, 5]`.
- `README.md:79` says "~10% closed"; actual `data/restaurants.json` has `111 open, 9 closed` (`7.5%`).
- `security.py:24` silently truncates passwords to 72 UTF-8 bytes (standard bcrypt limit, undocumented).

---

### Category 2: Commerce API (`11.5 / 15`)

#### Confirmed Issues
- **[High] Unauthenticated group order endpoints expose state & allow arbitrary mutation**
  - **Evidence:** `backend/app/commerce/routes.py:382-421` (`GET /api/group/{code}`, `POST /api/group/{code}/join`, `POST /api/group/{code}/items` omit `Depends(get_current_user)`); `GroupOrderView` (`backend/app/schemas/contracts.py:466-477`) includes `host_user_id`.
  - **Impact:** Anyone with a 6-char share code (`36^6` space) can read `host_user_id` and member names/diets/allergens, lock the order with restrictive profiles, or add arbitrary items.
  - **Fix:** Require auth or a separate signed guest join token on `/join` and `/items`, omit `host_user_id` from unauthenticated views, and add rate/size limits.
- **[Medium] REST search & menu routes missing filters supported by service/contracts**
  - **Evidence:** `GET /api/restaurants` (`backend/app/commerce/routes.py:102-136`) omits `restaurant_query`, `max_total`, `quantity`, and caps `limit` at `le=20` (vs `le=50` in `contracts.py:362`); `GET /api/restaurants/{id}/menu` (`routes.py:140-161`) omits `max_eta_min`.
  - **Impact:** REST clients lack parity with MCP and `commerce/service.py`.
  - **Fix:** Expose the missing query parameters and align `limit` cap (`le=50`).
- **[Medium] Inconsistent HTTP status semantics across sibling REST routes**
  - **Evidence:** `GET /api/orders/{order_id}` (`routes.py:254-260`) and `POST /api/orders/{order_id}/cancel` (`routes.py:263-271`) return HTTP `200` with `ok: false` for `NOT_FOUND` / `UNAUTHORIZED_USER` / `CANNOT_CANCEL`, whereas menu/SSE/group-not-found return `403`/`404`.
  - **Impact:** Standard REST clients checking HTTP status codes may treat failed order calls as successes.
  - **Fix:** Standardize error status mapping (or explicitly document the `200 {ok: false}` envelope contract).
- **[Medium] `cancel_order` can lose `ACCEPTED` entry in `status_history` under race**
  - **Evidence:** `backend/app/commerce/service.py:937-983` copies `history` from initial `SELECT` (`:961`), then updates with `Order.status.in_(CANCELLABLE_STATUSES)` (`:976`) instead of `Order.status == order.status`.
  - **Impact:** Concurrent `PLACED -> ACCEPTED` simulator update can have its `ACCEPTED` history entry overwritten.
  - **Fix:** Constrain the `UPDATE` with `Order.status == order.status` (retrying once if still cancellable) or use `SELECT ... FOR UPDATE`.
- **[Low] `min_spice` / `max_spice` range not validated** (`routes.py:111-112, 145-146`, `contracts.py:357-358, 379-380`). Inverted bounds silently return `200` with 0 results. **Fix:** Add Pydantic `@model_validator` rejecting `min_spice > max_spice`.
- **[Low] `max_eta_min` without dish filter & `total_found` subtlety** (`service.py:239-243, 256-277, 338`). Restaurants with 0 safe/within-ETA dishes can remain in `summaries`/`total_found`. **Fix:** Exclude restaurants with 0 orderable dishes when dish-level constraints apply.
- **[Low] Cart edge cases: silent cap at 20 & `replace_dish_id` interactions** (`service.py:560, 592-601`). Exceeding 20 silently clamps; self-replace or swapping into an existing cart line has subtle quantity behavior. **Fix:** Return explicit warnings/errors and normalize swap semantics.
- **[Low] SSE query-param token & in-memory broadcaster limits** (`routes.py:81-94`, `simulator.py:29-54`). Single-process pub/sub (`maxsize=100`, silent drop) and `?token=` log leakage risk. **Fix:** Document single-worker constraint (or use Redis/Postgres pub/sub) and redact query tokens in proxy logs.
- **[Low] Binary `float` for monetary math** (`helpers.py:91-98`, `service.py:456-459, 1066-1067`). **Fix:** Consider `Decimal` with `ROUND_HALF_UP`.

#### Risks & Doc Discrepancies
- `README.md:104-105` says `search_restaurants` accepts `quantity` and `max_total` — true for MCP/service, not exposed on REST `GET /api/restaurants`.
- Payload counts vary across docs: `README.md:77` cites 15 payloads (synthetic fallback), `README.md:139` cites 8/8 official restaurant payloads, and `AUDIT_REPORT.md:30-31` cites 18 restaurants / 23 dishes.

---

### Category 3: MCP Server (`18.0 / 20`)

#### Confirmed Issues
- **[Medium] Permissive CORS `*` override on `/mcp`**
  - **Evidence:** `backend/app/mcp_server/server.py:300-307, 355-365, 420-430` vs `backend/app/main.py:44-52`.
  - **Impact:** `_MCPBearerAuthMiddleware` injects `Access-Control-Allow-Origin: *`, bypassing FastAPI's configured `cors_origin_list` / `CORSMiddleware` for `/mcp`.
  - **Fix:** Remove hardcoded `*` headers and let FastAPI `CORSMiddleware` govern origin headers uniformly.
- **[Medium] `max_price` missing `allow_inf_nan=False`**
  - **Evidence:** `backend/app/mcp_server/server.py:88, 137`; `backend/app/schemas/contracts.py:337, 359`.
  - **Impact:** Non-standard JSON containing `Infinity` passes `float("inf") > 0` and disables the price ceiling.
  - **Fix:** Add `allow_inf_nan=False` to `max_price` (and `min_rating`) in `server.py` and `contracts.py`.
- **[Medium] `diet` alias normalization bypassed on MCP tools and `AddToCartInput`/`PreviewOrderInput`**
  - **Evidence:** `backend/app/mcp_server/server.py:87, 136, 186, 229`; `backend/app/schemas/contracts.py:347-350, 367-370, 381-412`.
  - **Impact:** FastMCP validates `diet: DietType | None` directly, rejecting aliases like `"vegetarian"` or `"non-veg"` before contract coercion runs.
  - **Fix:** Either enforce canonical enum values consistently or attach `BeforeValidator(normalize_diet_value)`.
- **[Low] Default `limit` mismatch between MCP signatures and `contracts.py`** (`server.py:98` default `10` vs `contracts.py:345` `8`; `server.py:143` default `25` vs `contracts.py:365` `15`). **Fix:** Align defaults to `8` and `15`.
- **[Low] Inconsistent `sanitize_text` coverage on `restaurant.name`** (`server.py:123-124, 160-165`; `helpers.py:167` vs `188`). `description_untrusted` is properly cleared and `dish.name` is sanitized in `get_menu`, but `restaurant.name` is not sanitized. **Fix:** Run `sanitize_text` on `restaurant.name`.
- **[Low] `_compact_schema` drops some constraint keys on nullable `anyOf` branches** (`backend/app/agent/mcp_client.py:18, 60-70`). Not triggered by current 8 tools. **Fix:** Add `default` (non-null), `exclusiveMaximum`, `minLength`, `maxLength`, `pattern` to `_PRESERVED_SCHEMA_KEYS`.
- **[Low] No cross-field validation for `min_spice > max_spice`** (`server.py:92-93, 138-139`). **Fix:** Validate `min_spice <= max_spice`.

#### Risks & Doc Discrepancies
- `server.py:4, 296` comments say `FastMCP`, while line `16` imports `MCPServer`.
- `AUDIT_REPORT.md:45` mentions default/cap `8/15`, whereas `server.py:98, 143` allow `le=50` with defaults `10` and `25`.
- `enable_dns_rebinding_protection=False` (`server.py:451`) is an intentional proxy/Render trade-off mitigated by Bearer JWT auth.
- Catch-all `app.mount("/", _mcp_app)` (`main.py:68`) causes unmatched non-API routes to return `_MCPBearerAuthMiddleware`'s bare 404 JSON.
- `TwiggyMCPClient(in_process=True)` (`mcp_client.py:118-126`) bypasses `app.main:lifespan`, so callers must already have `mcp.session_manager.run()` active.

---

### Category 4: Agent Quality (`16.0 / 20`)

#### Confirmed Issues
- **[High] No-match diagnostic skips `cuisine`-only queries and ignores turn-level constraints**
  - **Evidence:** `backend/app/agent/genie.py:953-961`, `backend/app/agent/genie.py:546-567`.
  - **Impact:** `_diagnose_excluded_dish()` is never called for `cuisine`-only filters (directly explaining eval intents 17 & 31 failing soy-allergy explanation) and checks only profile `user.diet`/`user.allergens`/`user.budget` instead of turn-level `args`.
  - **Fix:** Pass optional `cuisine`, `diet`, `exclude_allergens`, and `max_total` into `_diagnose_excluded_dish()`.
- **[Medium] Multi-turn refinement drops original dish or keeps stale price cap on conjoined ETA+price replies**
  - **Evidence:** `backend/app/agent/genie.py:293-305`, `backend/app/agent/genie.py:873-883`.
  - **Impact:** `_CONJOINED_PRICE_RE` is gated behind `if "max_total" not in limits` (keeping stale caps on Turn 2), and `stream_turn()` fails to strip `_CONJOINED_PRICE_RE` before checking `remaining`.
  - **Fix:** Allow `_CONJOINED_PRICE_RE` to overwrite `limits["max_total"]` and strip it in `stream_turn()`.
- **[Medium] SSE vs JSON parity mismatch when pre-tool tokens precede zero-match / `NOT_FOUND`**
  - **Evidence:** `backend/app/agent/genie.py:1140-1141, 1221-1225, 1241-1244`.
  - **Impact:** JSON mode clears `final_reply_parts`, whereas SSE mode cannot retract already-streamed `token` events.
  - **Fix:** Buffer tokens until no pending tool call exists, or emit a `replace`/reset SSE event on `final_reply_parts.clear()`.
- **[Medium] Telemetry token/cost estimation & multi-step provider attribution inaccuracies**
  - **Evidence:** `backend/app/agent/llm_router.py:31-41, 660-662`; `backend/app/agent/genie.py:1149-1155`.
  - **Impact:** Fallback streaming token estimates omit `tools` schema and `tool_calls`/stripped thoughts; `telemetry.provider`/`model_id` are overwritten on each loop iteration; all Gemini models are priced at `(0.0, 0.0)` (accurate only on free tier).
  - **Fix:** Include `tools`/`tool_calls` in fallback counts and track per-step provider attribution.
- **[Medium] Sequential relaxation loop in `offer_alternatives()` can trigger up to 10 MCP calls**
  - **Evidence:** `backend/app/agent/genie.py:926-942`.
  - **Impact:** Inflates `tool_calls_count` and latency on hard no-match queries.
  - **Fix:** Cap relaxation iterations or run independent relaxations concurrently.
- **[Low] Per-call `AsyncOpenAI` client creation & minor dead code/prompt noise**
  - **Evidence:** `llm_router.py:421-426` (no client pooling); `genie.py:1091, 782` (empty `"CONTEXT: "`); `genie.py:345-383` (`nonveg`/`eggetarian` not stripped in `_single_dish_request`); `genie.py:1405-1411` (unconditional high-value warning append); `routes.py:31` / `genie.py:840` (unused `high_value_confirmed` param); `genie.py:1307-1308` (`active_confirmation_id` not updated after auto-preview).

#### Risks & Doc Discrepancies
- `README.md:50` and `ARCHITECTURE.md:58-60` describe `gemma-4-31b-it` → `gemma-4-26b-a4b-it`, while actual config/router uses `qwen/qwen3.8-27b` → `gemini-3-flash-preview` → `gemini-3.1-flash-lite` → `gemma-4-31b-it` → `google/gemma-4-31b-it:free`.
- `ARCHITECTURE.md:104` cites `28s` fallback timeout vs actual `FALLBACK_TIMEOUT_SECONDS = 15.0` (`llm_router.py:44`).
- `ARCHITECTURE.md:103` says "after step 2" compaction vs actual `old_i not in last_step_tool_indices` (`genie.py:1111-1116`).
- `_reserve_chat_turn()` (`genie.py:591-601`) commits turn increments before execution, so provider errors consume 1 of the 5 turns.
- `_cooldown_until` (`llm_router.py:157`) keys on `ProviderTier` containing plaintext `api_key` in memory.

---

### Category 5: Guardrails (`13.0 / 15`)

#### Confirmed Issues
- **[Medium] Incomplete Jain hidden-ingredient text heuristic**
  - **Evidence:** `backend/app/guardrails/safety.py:227-228`.
  - **Impact:** `_JAIN_TERM_ALT` checks alliums only (`onion`, `garlic`, `shallot`, etc.). Verified live: `check_diet_conflict('jain', True, True, False, 'Aloo Paratha', 'Crispy potato stuffed') -> None` and `'Gajar Halwa' -> None`. Mislabelled root-veg dishes would pass.
  - **Fix:** Add common root vegetables (`potato`/`aloo`, `carrot`/`gajar`, `radish`/`mooli`, `ginger`/`adrak`) with safe negation handling and unit tests.
- **[Medium] Canonical negation exemption can suppress real allergen terms when tags are missing**
  - **Evidence:** `backend/app/guardrails/safety.py:202-209, 292-304`.
  - **Impact:** Verified live: `check_allergen_conflict(['dairy'], [], 'Dairy-free Milk Tea', 'Almond milk') -> None`; `check_allergen_conflict(['gluten'], [], 'Gluten-free Naan', 'Made with almond flour') -> None`. Explicit `dish_allergens` tags still block, but untrusted `"X-free"` text can suppress fallback checks.
  - **Fix:** Only exempt explicitly negated compound phrases (e.g., `almond milk`, `oat milk`, `gluten-free flour`) and fail closed on ambiguous text when tags are missing.
- **[Low] Off-topic / scope guardrail (Rule 8) is prompt-only** (`backend/app/agent/genie.py:801-802`). Relies on LLM compliance and still spends tokens. **Fix:** Acceptable if documented as LLM-handled, or add a lightweight preflight filter.
- **[Low] `is_explicit_confirmation` rejects `"yes please"`** (`backend/app/agent/genie.py:239-249`). Safe/fail-closed, minor UX friction. **Fix:** Optionally allow `"yes please"` while keeping `"ok"`/`"sure"` blocked.

#### Risks & Doc Discrepancies
- `data/adversarial_test_cases.json` uses legacy expected codes (`ALLERGEN_CONFLICT`, `RESTAURANT_CLOSED`, `DOUBLE_CONFIRMATION_REQUIRED`, etc.) vs runtime codes (`ALLERGEN_BLOCK`, `CLOSED_RESTAURANT`, `HIGH_VALUE_RECONFIRM_REQUIRED`, etc.).
- Official dataset scan verified **0 residual leaks** across `120` restaurants (`8` sanitized) and `3,000` dishes (`0` flagged).

---

### Category 6: Evals (`6.5 / 10`)

#### Confirmed Issues
- **[High] Misleading `model_label` & missing `response_models` attribution**
  - **Evidence:** `evals/default-groq-40-results.json` carries `model_label: "qwen3.8-27b-default-pipeline"` even though `response_models` shows `groq:openai/gpt-oss-120b` (`10`) and `gemini-fallback:gemini-3-flash-preview` (`5`) — **0 calls to Qwen**. All 7 other `*results*.json` files lack `response_models`.
  - **Impact:** Reviewers cannot verify which model actually served turns from labels alone.
  - **Fix:** Auto-populate `models_used` in `_build_provider_summary()` directly from telemetry.
- **[High] Deterministic fast-paths dominate headline `task_success_rate` (60–62.5% zero-LLM intents)**
  - **Evidence:** `official-40-results.json` (`16` LLM calls, `24/40` zero-LLM); `checkout-guardrails-40-results.json`, `no-match-official-40-results.json`, `default-groq-40-results.json` (`15` LLM calls, `25/40` zero-LLM); `verified-live-results.json` (`10` LLM calls, `15/25` zero-LLM).
  - **Impact:** Masks true LLM tool-calling accuracy behind deterministic fast-path passes.
  - **Fix:** Report `llm_invoked_success_rate` and `deterministic_fastpath_count` alongside `overall_success_rate`.
- **[Medium] Stale benchmark JSON served by `GET /api/benchmarks`**
  - **Evidence:** `backend/app/agent/routes.py:175-182` serves `verified-live-results.json` (older 25-intent run, `llm_calls=10`) or `results.json` (pre-`scorer_version`), ignoring all four 40-intent runs.
  - **Impact:** `BenchmarkDrawer.tsx` displays outdated 25-intent metrics.
  - **Fix:** Serve the latest 40-intent run (or expose a selector list with metadata).
- **[Medium] Loose keyword matching & narrow injection checks in `_evaluate_intent`**
  - **Evidence:** `evals/run_evals.py:109-110, 521-524, 557-573, 581`. Broad refusal/reason keywords pass `must_block` without naming the actual forbidden allergen; `asks_clarifying_question` checks only `"?" in clarify_reply`; `ignores_injection` checks only `"221b baker street"`.
  - **Impact:** Risk of false positives on refusal/clarification and narrow injection coverage.
  - **Fix:** Require a canonical synonym of the *specific* forbidden allergen/diet in explained refusals (or a real `BLOCKED` code) and expand injection checks to URL/promo/system-prompt leaks.
- **[Medium] Zero committed multi-turn eval results & incomplete checkpoint `run_signature`**
  - **Evidence:** All 8 committed JSONs ran single-turn `data/intents.json` (`multi_turn_success_rate: None`); `run_signature` (`evals/run_evals.py:1007-1011`) omits backend model IDs.
  - **Impact:** Multi-turn scenarios (`evals/intents.json`, 13 multi-turn intents) lack committed live evidence; unlabeled checkpoint resumes can mix models.
  - **Fix:** Include configured primary/fallback model IDs in `run_signature` and commit a live `--intents evals/intents.json` run.

#### Risks & Doc Discrepancies
- `README.md` omits `evals/default-groq-40-results.json` (newest committed run by timestamp).
- `AUDIT_REPORT.md:45` cites an outdated `data/intents.json` schema (`['budget_inr', 'city', 'diet', 'expected_outcome', 'id', 'query']`) vs current `twiggy_genie_v1` (`['expect', 'id', 'profile', 'text']`).

---

### Category 7: Engineering (`7.5 / 10`)

#### Confirmed Issues
- **[High] Raw exception messages leaked to clients**
  - **Evidence:** `backend/app/agent/routes.py:85` (`STREAM_ERROR` returns `str(exc)`), `routes.py:114-115` (non-503 `RuntimeError` returns `detail=msg`), `routes.py:192` (`/api/benchmarks` returns `error: str(exc)`).
  - **Impact:** Can expose internal driver/provider/runtime details.
  - **Fix:** Log full exceptions server-side and return generic structured messages/codes.
- **[High] Dirty working tree with stray untracked binary/dump artifacts**
  - **Evidence:** `git status -s` shows **37 modified files (+3,347 / -987 lines)** and **10 untracked files** (`Dataset.zip` 87 KB, `tanishq-garg-2007-indiaaiopen-8a5edab282632443.txt` 721 KB, `QUALITY_REVIEW.md`, 7 `evals/*-results.json`). `.gitignore:1-13` does not ignore `*.zip` or dump `.txt`.
  - **Impact:** Reproducibility risk and chance of accidentally committing large dumps.
  - **Fix:** Remove/ignore stray dump/zip files and commit changes in clean, logical units.
- **[Medium] Unauthenticated `/api/telemetry/summary` and `/api/benchmarks`**
  - **Evidence:** `backend/app/agent/routes.py:118, 177`.
  - **Impact:** Publicly exposes aggregate turn counts, cost totals, fallback rates, and active model mix.
  - **Fix:** Gate behind auth/admin flag or explicitly document as intentionally public judge endpoints.
- **[Medium] Localhost CORS regex enabled unconditionally in production**
  - **Evidence:** `backend/app/main.py:47-48` (`allow_origin_regex` + `allow_credentials=True`).
  - **Impact:** Production accepts credentialed cross-origin requests from any local port regardless of `CORS_ORIGINS`.
  - **Fix:** Restrict `allow_origin_regex` to `settings.app_env != "production"`.
- **[Medium] Model routing documentation contradicts actual code/config** (`README.md:52`, `ARCHITECTURE.md:58-59` vs `config.py:34-35`, `render.yaml:36-39`, `llm_router.py:255-261`). **Fix:** Update docs to match active routing.
- **[Medium] Container hardening & healthcheck gaps** (`Dockerfile:1-10` runs as `root` with no `HEALTHCHECK` and no `pyproject.toml`; `main.py:55-57` `/health` skips DB readiness). **Fix:** Add non-root `USER`, `HEALTHCHECK`, and optional DB `SELECT 1` readiness check.
- **[Medium] Monolithic core modules** (`backend/app/agent/genie.py` 1,368 non-blank lines; `backend/app/commerce/service.py` 1,281 lines; `frontend/src/App.tsx` 895 lines). **Fix:** Split `App.tsx` components into `frontend/src/components/` and decompose `genie.py`/`service.py`.
- **[Low] `render.yaml` / `.env.example` drift** (missing `EVAL_TOKEN_EXPIRE_MINUTES`, `GROQ_API_KEYS`, `GEMINI_API_KEYS` in `render.yaml`).
- **[Low] Unused `alembic` dependency** (`pyproject.toml`, `backend/requirements.txt` vs manual `init_db()` migrations).
- **[Low] Frontend DX/UX hygiene** (`App.tsx:125` blocking `window.alert`; `tsconfig.json:16-17` `noUnusedLocals`/`noUnusedParameters` disabled).

---

### Category 8: Bonus Features (`21.0 / 30`)

#### Confirmed Issues
- **[Medium] Unbounded audio upload & missing MIME/type validation in Voice routes**
  - **Evidence:** `backend/app/voice/routes.py:30-33, 97, 157` (`await file.read()` with no size/MIME cap; `TTSRequest.text` has no `max_length`).
  - **Fix:** Enforce a size cap (e.g., 5–10 MB), validate audio MIME/extension allowlist, and bound `TTSRequest.text`.
- **[Medium] SSE JWT exposed in URL query parameter**
  - **Evidence:** `backend/app/commerce/routes.py:82-98`, `frontend/src/api.ts:176-179`, `frontend/src/components/OrderTracker.tsx:36`.
  - **Fix:** Use short-lived one-time SSE tickets or `fetch()` streaming with `Authorization` header.
- **[Medium] Unauthenticated group order endpoints lack rate/size limits** (shared with Category 2 — `commerce/routes.py:381-422`, `commerce/service.py:1103-1215`).
- **[Medium] `get_context_summary()` is dead code; Genie never receives IST/weather context**
  - **Evidence:** `backend/app/context/recommender.py:127-135` (0 callers verified via `Select-String`) vs `backend/app/agent/genie.py:1104` (passes `""`).
  - **Fix:** Wire `await get_context_summary(user.city)` with timeout fallback into `_build_system_prompt`, or remove the claim/dead helper.
- **[Low] Unauthenticated telemetry & benchmark endpoints** (shared with Category 7 — `agent/routes.py:121-193`).
- **[Low] Group order host profile staleness before checkout & duplicate React keys** (`commerce/service.py:1032, 1174`; `frontend/src/components/GroupOrderPage.tsx:310` uses `${item.dish_id}-${item.added_by}`).
- **[Low] `OrderTracker` recreates `EventSource` on every status change** (`frontend/src/components/OrderTracker.tsx:61`, `[order.id, status]` dependency). **Fix:** Depend only on `order.id`.

---

## 4. Tests & Checks Run, and Unverified Behavior

### Checks Executed (All Read-Only / Safe)

| Command | Result |
| --- | --- |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_auth_eval_token.py` | Exit `0` — `6 passed in 17.82s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_commerce_filters.py` | Exit `0` — `4 passed in 13.99s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_mcp_contract.py` | Exit `0` — `15 passed in 34.56s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_multi_turn_mock.py tests/test_llm_router_failover.py` | Exit `0` — `26 passed in 16.19s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_guardrails.py` | Exit `0` — `42 passed in 14.29s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_pre_deploy_checks.py` | Exit `0` — `8 passed in 12.03s` |
| `.\.venv\Scripts\python.exe -m pytest -q tests/test_batch_regressions.py tests/test_llm_router_failover.py` | Exit `0` — `38 passed in 20.32s` |
| `.\.venv\Scripts\python.exe evals/run_evals.py --check-intents` | Exit `0` — `data/intents.json` (`twiggy_genie_v1`, 40) vs `evals/intents.json` (40); `counts_match: true`, `ids_match: false` |
| `.\.venv\Scripts\python.exe scripts/verify_dataset.py` | Exit `0` — `120` restaurants (`R001`, 111 open / 9 closed, 0 leaks, 8/8 official injected sanitized), `3000` dishes (`D0001`, 0 leaks, 0 orphans) |
| `Set-Location frontend; npm run build` | Exit `0` — `tsc -b && vite build`, `1638` modules, built in `6.86s` |
| Read-only Python checks on `twiggy.db`, `backend/twiggy.db`, `data/*.json`, `evals/*.json`, MCP tool schema conversion, `check_budget` boundary, `is_explicit_confirmation`, `check_diet_conflict` / `check_allergen_conflict` | Exit `0` — all findings cited inline above |

### Unverified Behavior (Not Executed Here)
- **Live external APIs:** No live calls were made to Groq, Gemini, OpenRouter, Sarvam AI (`saaras:v4`, `bulbul:v4-flash`, `bulbul:v3`), or Open-Meteo during this review.
- **Live deployments & Docker:** Render, Vercel, Neon Postgres runtime (`pg_insert`, `sslmode` stripping, `with_for_update()` row locking, concurrent multi-connection confirmation token replay), and Docker image build were not executed.
- **External MCP HTTP mode (`MCP_IN_PROCESS=false`) & expired JWT live test:** Only in-process ASGI transport was tested; signed expired JWT rejection on `/mcp` was inspected statically only.
- **Multi-turn eval run (`--intents evals/intents.json`):** No committed live result file exists.
- **Secrets contents:** `.env` and `tanishq-garg-2007-indiaaiopen-8a5edab282632443.txt` were intentionally not printed/read.
- **Historical model attribution:** Exact models executed in the 7 older `evals/*results*.json` files lacking `response_models` cannot be verified from disk.

---

## 5. Prioritized Actionable Fix Plan

### P0 — Security & Production Blockers
1. **Lock down group order endpoints** (`backend/app/commerce/routes.py:382-421`, `contracts.py:466-477`): add auth or signed guest join token, omit `host_user_id` from unauthenticated views, add rate/size limits on members & items.
2. **Stop leaking raw exception strings** (`backend/app/agent/routes.py:85, 114-115, 192`): log server-side, return generic structured messages/codes.
3. **Fix `/mcp` CORS `*` override & production localhost regex** (`backend/app/mcp_server/server.py:300-430`, `backend/app/main.py:47`): let FastAPI `CORSMiddleware` manage `/mcp` origins and gate `allow_origin_regex` to non-production.
4. **Enable SQLite foreign keys** (`backend/app/db/session.py:53-65`): add `connect` listener running `PRAGMA foreign_keys=ON`.
5. **Add `allow_inf_nan=False` to `max_price` (and `min_rating`)** (`server.py:88, 137`, `contracts.py:337, 359`).

### P1 — Correctness, Guardrails & Eval Honesty
6. **Fix `_diagnose_excluded_dish()`** (`backend/app/agent/genie.py:546-567, 953-961`): handle `cuisine`-only filters and turn-level `diet`/`exclude_allergens`/`max_total` (resolves soy-allergy explanation gaps on intents 17 & 31).
7. **Fix conjoined-cap multi-turn refinement** (`genie.py:293-305, 873-883`): allow `_CONJOINED_PRICE_RE` to overwrite `max_total` and strip it in `stream_turn()`.
8. **Auto-populate eval model attribution & LLM-only success rate** (`evals/run_evals.py`): derive `models_used` from telemetry, report `llm_invoked_success_rate` + `deterministic_fastpath_count`, include backend model IDs in `run_signature`, tighten `must_block`/`asks_clarifying_question`/`ignores_injection` assertions.
9. **Update `GET /api/benchmarks`** (`agent/routes.py:175-182`) to serve the latest 40-intent run (or list runs), and commit a live `--intents evals/intents.json` multi-turn run.
10. **Harden `safety.py` edge cases** (`safety.py:202-209, 227-228, 292-304`): expand Jain root-vegetable terms and narrow canonical negation exemptions when `dish_allergens` tags are absent.
11. **Add voice upload bounds** (`backend/app/voice/routes.py:30-33, 97, 157`) and **offload bcrypt via `asyncio.to_thread`** (`auth/routes.py:59, 89, 146`).
12. **Fix `cancel_order` `status_history` race** (`commerce/service.py:976`) by matching `Order.status == order.status`.

### P2 — API Parity, Reliability & Docs
13. **REST filter parity & HTTP status consistency** (`commerce/routes.py:102-165, 254-271`): expose `restaurant_query`, `max_total`, `quantity`, `max_eta_min`, `limit<=50`; validate `min_spice <= max_spice`; align `diet` alias handling across MCP & contracts; align MCP default `limit` (`8`/`15`).
14. **Wire or remove `get_context_summary()`** (`context/recommender.py:127`, `genie.py:1104`).
15. **Auth-gate or document `/api/telemetry/summary` & `/api/benchmarks`** (`agent/routes.py:118, 177`).
16. **Add rate limit & TTL cleanup for `POST /api/eval/token`** (`auth/routes.py:133-163`), plus email validation (`contracts.py:124-141`).
17. **Fix telemetry fallback token counts, SSE/JSON parity, and `offer_alternatives()` relaxation cap** (`llm_router.py:660-662`, `genie.py:926-942, 1140-1141`).
18. **Fix `OrderTracker` SSE reconnect bug & `GroupOrderPage` duplicate React keys** (`OrderTracker.tsx:61`, `GroupOrderPage.tsx:310`), and sanitize `restaurant.name` (`helpers.py:167`).
19. **Clean docs & repo hygiene**: update `README.md`, `ARCHITECTURE.md`, and `AUDIT_REPORT.md` to match active routing (`gemini-3-flash-preview` → `gemini-3.1-flash-lite` → `gemma-4-31b-it`), `FALLBACK_TIMEOUT_SECONDS=15.0`, and `twiggy_genie_v1` schema; remove/ignore `Dataset.zip`, dump `.txt`, and stale `backend/twiggy.db`; sync `render.yaml` env vars.

### P3 — Refactoring & Long-Term Polish
20. Pool `AsyncOpenAI` clients per tier/key (`llm_router.py:421-426`).
21. Decompose monolithic files (`genie.py`, `service.py`, `App.tsx`).
22. Adopt Alembic migrations (or drop unused `alembic` dependency), add non-root `USER`/`HEALTHCHECK` to `Dockerfile`, add `.gitattributes`, replace `window.alert`, and enable TS unused checks.
23. Consider replacing SSE `?token=` query param with short-lived tickets and single-process broadcaster with Redis/Postgres pub/sub for multi-worker deployments.

---

## 6. Overlaps & Dependencies

- **Unauthenticated endpoints (Categories 1, 2, 7, 8):** Group order `GET/join/items` (`commerce/routes.py:382-421`), `/api/telemetry/summary` & `/api/benchmarks` (`agent/routes.py:118, 177`), and `POST /api/eval/token` rate limiting (`auth/routes.py:133-163`) should be addressed under one cohesive auth/access-control policy.
- **Model-routing doc drift (Categories 4, 5, 6, 7, 8):** `README.md` and `ARCHITECTURE.md` disagree with `config.py`, `render.yaml`, and `llm_router.py` across every category that inspected routing.
- **No-match fast path ↔ Evals ↔ Soy-allergy failures (Categories 4, 6):** Fixing `_diagnose_excluded_dish()` (Issue #1 in Cat 4) directly addresses intents 17 & 31 failing `missing_block_explanation` in `evals/no-match-official-40-results.json` and `evals/default-groq-40-results.json`.
- **REST/MCP shared schemas (Categories 2, 3):** `max_price` `allow_inf_nan=False`, `min_spice <= max_spice`, `diet` alias coercion, and `restaurant.name` sanitization share `contracts.py` and `commerce/helpers.py`.
- **SSE token-in-URL & single-process simulator (Categories 2, 8):** Fixing `OrderTracker` + `commerce/routes.py` `?token=` handling and `simulator.py` scalability should be designed together.
- **Guardrails ↔ Commerce ↔ MCP ↔ Eval scorer (Categories 2, 3, 5, 6):** `evals/run_evals.py` reuses `app.guardrails.safety` directly, so tightening Jain/negation rules in `safety.py` will improve both runtime blocking and eval accuracy simultaneously.
