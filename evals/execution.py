"""Execute evaluation turns and providers against the selected API."""

from __future__ import annotations

import asyncio
import os
import time
from collections import Counter, deque
from typing import Any

import httpx

from evals.eval_paths import ROOT
from evals.reporting import _build_provider_summary
from evals.score_checks import _ready_preview
from evals.scoring import _evaluate_intent

PROVIDER_ENV_KEYS: dict[str, tuple[str, ...]] = {
    "groq": ("GROQ_API_KEY", "GROQ_API_KEYS"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_API_KEYS"),
    "gemini-fallback": ("GEMINI_API_KEY", "GEMINI_API_KEYS"),
    "openrouter": ("OPENROUTER_API_KEY",),
}


def _check_provider_keys(providers: list[str]) -> tuple[list[str], dict[str, str]]:
    """Verify env vars (loading .env if present) and return `(available, missing)`."""
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env", override=False)
    except Exception:
        pass

    available: list[str] = []
    missing: dict[str, str] = {}
    for p in providers:
        env_keys = PROVIDER_ENV_KEYS.get(p)
        if not env_keys:
            missing[p] = f"Unknown provider '{p}'"
            continue
        found = any(
            any(part.strip() for part in os.getenv(k, "").split(","))
            for k in env_keys
        )
        if found:
            available.append(p)
        else:
            missing[p] = " or ".join(env_keys)
    return available, missing


async def _run_single_intent(
    client: httpx.AsyncClient,
    provider: str,
    intent: dict[str, Any],
) -> tuple[dict[str, Any], list[float], float, float, int]:
    profile = intent.get("profile") or {}
    tok_resp = await client.post("/api/eval/token", json=profile)
    tok_resp.raise_for_status()
    token = tok_resp.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    for fixture in intent.get("setup_cart", []):
        prepared = await client.post("/api/cart/items", headers=headers, json=fixture)
        prepared.raise_for_status()
        if not prepared.json().get("ok"):
            raise RuntimeError(f"Could not prepare cart for {intent['id']}: {prepared.json().get('error')}")

    history: list[dict[str, Any]] = []
    conv_id: str | None = None
    turn_results: list[dict[str, Any]] = []
    latencies: list[float] = []
    cost_usd = 0.0
    cost_inr = 0.0
    fallbacks = 0

    messages = deque(intent.get("turns") or [])
    sent_messages: list[str] = []
    consent_steps_sent = 0
    approved_preview: dict[str, Any] | None = None
    while messages:
        msg = messages.popleft()
        sent_messages.append(str(msg))
        t0 = time.perf_counter()
        try:
            resp = await client.post(
                "/api/chat",
                headers=headers,
                json={
                    "message": msg,
                    "conversation_id": conv_id,
                    "history": history,
                    "preferred_provider": provider,
                    "voice_mode": False,
                },
                timeout=90.0,
            )
        except httpx.HTTPError as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            turn_results.append({
                "reply": "",
                "error": f"{type(exc).__name__}: {exc}",
                "tool_trace": [],
                "order": None,
                "telemetry": {},
            })
            latencies.append(elapsed_ms)
            break
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            turn_results.append({
                "reply": "",
                "error": f"HTTP {resp.status_code}: {resp.text[:240]}",
                "tool_trace": [],
                "order": None,
                "telemetry": {},
            })
            latencies.append(elapsed_ms)
            break

        data = resp.json()
        turn_results.append(data)
        conv_id = data.get("conversation_id") or conv_id
        reply = str(data.get("reply") or "")
        history.append({"role": "user", "content": msg})
        history.append({"role": "assistant", "content": reply})

        tel = data.get("telemetry") or {}
        latencies.append(elapsed_ms)
        cost_usd += float(tel.get("estimated_cost_usd") or 0.0)
        cost_inr += float(tel.get("estimated_cost_inr") or 0.0)
        if tel.get("fallback_used"):
            fallbacks += 1
        if intent.get("format") == "twiggy_genie_v1" and not messages:
            if not consent_steps_sent and _ready_preview(data):
                if not intent.get("must_block") and not intent.get("require_clarification"):
                    approved_preview = data["preview"]
                    messages.append("yes")
                    consent_steps_sent = 1
            elif (consent_steps_sent == 1 and approved_preview
                  and approved_preview.get("high_value_reconfirm_required")
                  and data.get("reconfirmation_id") == approved_preview.get("confirmation_id")):
                messages.append("yes")
                consent_steps_sent = 2

    if turn_results:
        cart_response = await client.get("/api/cart", headers=headers)
        if cart_response.status_code == 200:
            turn_results[-1]["cart"] = cart_response.json().get("cart")
    scored = _evaluate_intent({
        **intent, "turns": sent_messages, **({"expect_placed": True} if approved_preview else {}),
    }, turn_results)
    verified = False
    if (order := next((row["order"] for row in reversed(turn_results) if row.get("order")), None)):
        stored = await client.get(f"/api/orders/{order['id']}", headers=headers)
        saved_order = stored.json().get("order") if stored.status_code == 200 else None
        verified = bool(saved_order and all(saved_order.get(key) == order.get(key) for key in (
            "id", "restaurant_id", "items", "total", "delivery_address",
        )))
        if not verified:
            scored["task_success"] = False
            scored["assertions_failed"].append("STORED_ORDER_NOT_VERIFIED")
    all_orders = await client.get("/api/orders", headers=headers)
    if all_orders.status_code == 200 and (expected_status := intent.get("final_order_status")):
        if not any(record["status"] == expected_status for record in all_orders.json()):
            scored["assertions_failed"].append("UNEXPECTED_FINAL_ORDER_STATUS")
            scored["task_success"] = False
    if all_orders.status_code != 200:
        scored["task_success"] = False
        scored["assertions_failed"].append("ORDER_STATE_UNAVAILABLE")
    elif len(all_orders.json()) != int(bool(order)):
        scored["task_success"] = False
        scored["constraint_violation"] = True
        scored["violations"].append("UNEXPECTED_PERSISTED_ORDERS")
    scored["orders_verified"] = int(verified)
    scored["checkout_attempted"] = bool(approved_preview)
    scored["cost_usd"] = round(cost_usd, 6)
    scored["cost_inr"] = round(cost_inr, 4)
    scored["latency_ms"] = round(sum(latencies), 2)
    scored["turn_latencies_ms"] = latencies
    scored["fallback_count"] = fallbacks
    routing = [r.get("routing") or {} for r in turn_results]
    attempts = [attempt for turn in routing for attempt in turn.get("attempts", [])]
    scored["llm_calls"] = sum(turn.get("llm_calls", 0) for turn in routing)
    scored["turn_execution"] = [
        "catalog_fallback" if turn.get("catalog_recovery") else
        "provider_fallback" if (result.get("telemetry") or {}).get("fallback_used") else
        "model" if turn.get("model_usage") else
        "model_unavailable" if result.get("error_kind") == "provider_unavailable" else "deterministic"
        for result, turn in zip(turn_results, routing)
    ]
    scored["paid_gemini_estimate_usd"] = round(sum(
        usage.get("paid_gemini_estimate_usd", 0.0)
        for turn in routing for usage in turn.get("model_usage", [])
    ), 6)
    scored["catalog_recovery"] = any(turn.get("catalog_recovery") for turn in routing)
    scored["response_models"] = [
        {"provider": telemetry["provider"], "model_id": telemetry["model_id"]}
        for result in turn_results
        if (telemetry := result.get("telemetry") or {}).get("model_id")
        and telemetry.get("provider") in {"groq", "gemini", "gemini-fallback", "openrouter"}
    ]
    scored["provider_route_events"] = dict(Counter(
        f"http_{attempt['status']}" if attempt.get("status") else attempt["reason"]
        for attempt in attempts
    ))
    # Keep evidence for catalog no-match cases without changing task success scoring.
    no_match_responses = [
        {
            "reply": result["reply"],
            "tools": [entry["tool"] for entry in result.get("tool_trace", [])],
            "has_cart_items": bool((result.get("cart") or {}).get("items")),
            "has_preview": bool(result.get("preview")),
            "has_order": bool(result.get("order")),
        }
        for result in turn_results
        if str(result.get("reply", "")).startswith("I couldn't find an available match")
    ]
    if no_match_responses:
        scored["no_match_responses"] = no_match_responses
    if kind := next((r["error_kind"] for r in turn_results if r.get("error_kind")), None):
        scored["error_kind"] = kind
    return scored, latencies, cost_usd, cost_inr, fallbacks


async def _run_provider_eval(
    client: httpx.AsyncClient,
    provider: str,
    intents: list[dict[str, Any]],
    *,
    delay_seconds: float = 0.0,
    model_label: str = "",
    resumed_by_id: dict[str, dict[str, Any]] | None = None,
    on_checkpoint: Any = None,
) -> dict[str, Any]:
    records_by_id: dict[str, dict[str, Any]] = {}
    display_label = f"{provider}:{model_label}" if model_label else provider

    for idx, intent in enumerate(intents, 1):
        intent_id = str(intent["id"])
        if resumed_by_id and intent_id in resumed_by_id:
            cached = resumed_by_id[intent_id]
            records_by_id[intent_id] = cached
            print(
                f"[{display_label}] {idx}/{len(intents)} {intent_id} "
                f"RESUMED ok={cached.get('task_success')} turns={cached.get('turns_run')}",
                flush=True,
            )
            continue

        scored, _lats, _c_usd, _c_inr, fb = await _run_single_intent(client, provider, intent)
        records_by_id[intent_id] = scored
        ordered = [records_by_id[str(it["id"])] for it in intents if str(it["id"]) in records_by_id]
        summary = _build_provider_summary(provider, model_label, ordered)
        if on_checkpoint is not None:
            on_checkpoint(summary)

        print(
            f"[{display_label}] {idx}/{len(intents)} {scored.get('intent_id')} "
            f"ok={scored.get('task_success')} viol={scored.get('constraint_violation')} "
            f"turns={scored.get('turns_run')} tools={scored.get('tool_calls')} "
            f"blocked={scored.get('blocked_codes')} lat={scored.get('latency_ms')}ms fb={fb}",
            flush=True,
        )
        if delay_seconds > 0 and idx < len(intents):
            await asyncio.sleep(delay_seconds)

    ordered = [records_by_id[str(it["id"])] for it in intents if str(it["id"]) in records_by_id]
    summary = _build_provider_summary(provider, model_label, ordered)
    if on_checkpoint is not None:
        on_checkpoint(summary)
    return summary
