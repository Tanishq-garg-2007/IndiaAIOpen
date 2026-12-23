"""Build provider summaries and persist evaluation checkpoints."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

from app.agent.llm_router import GEMINI_PRICE_CHECKED_ON, GEMINI_PRICE_SOURCE
from evals.eval_paths import ROOT


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return round(ordered[int(k)], 2)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 2)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)
            break
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (2 ** attempt))


def _load_checkpoint(out_path: Path, run_signature: dict[str, Any]) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """Load completed (non-error) intent records keyed by (provider, model_label)."""
    if not out_path.is_file():
        return {}
    try:
        data = json.loads(out_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if data.get("run_signature") != run_signature:
        print(f"Ignoring checkpoint {out_path} because its dataset, scorer, or run mode differs.")
        return {}
    loaded: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for entry in data.get("providers") or []:
        if not isinstance(entry, dict):
            continue
        prov = str(entry.get("provider") or "").strip().lower()
        label = str(entry.get("model_label") or "").strip()
        if not prov:
            continue
        by_id: dict[str, dict[str, Any]] = {}
        for rec in entry.get("details") or []:
            if (isinstance(rec, dict) and rec.get("intent_id") and not rec.get("error")
                    and not (rec.get("llm_calls") and not rec.get("response_models"))):
                by_id[str(rec["intent_id"])] = rec
        loaded[(prov, label)] = by_id
    return loaded


def _build_provider_summary(
    provider: str,
    model_label: str,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    all_latencies: list[float] = []
    total_usd = 0.0
    total_inr = 0.0
    total_fallbacks = 0
    total_turns = 0
    provider_events: Counter[str] = Counter()
    models_used: Counter[str] = Counter()
    for r in records:
        lats = r.get("turn_latencies_ms")
        if isinstance(lats, list) and lats:
            all_latencies.extend(float(x) for x in lats)
        elif r.get("latency_ms"):
            all_latencies.append(float(r["latency_ms"]))
        total_usd += float(r.get("cost_usd") or 0.0)
        total_inr += float(r.get("cost_inr") or 0.0)
        total_fallbacks += int(r.get("fallback_count") or 0)
        total_turns += int(r.get("turns_run") or 0)
        provider_events.update(r.get("provider_route_events") or {})
        for rm in r.get("response_models") or []:
            if isinstance(rm, dict) and rm.get("model_id"):
                models_used[f"{rm.get('provider') or 'unknown'}:{rm['model_id']}"] += 1

    n = len(records) or 1
    successes = sum(1 for r in records if r.get("task_success"))
    overall_rate = round(successes / n, 4)

    answered = [r for r in records if not r.get("error")]
    answered_rate = (
        round(sum(1 for r in answered if r.get("task_success")) / len(answered), 4)
        if answered
        else None
    )

    multi_turn = [r for r in records if r.get("is_multi_turn")]
    multi_turn_rate = (
        round(sum(1 for r in multi_turn if r.get("task_success")) / len(multi_turn), 4)
        if multi_turn
        else None
    )

    clarify_items = [r for r in records if r.get("clarification_required")]
    clarify_acc = (
        round(sum(1 for r in clarify_items if r.get("clarification_correct")) / len(clarify_items), 4)
        if clarify_items
        else None
    )

    violations = sum(1 for r in records if r.get("constraint_violation"))
    direct_guardrail_blocks = sum(1 for r in records if r.get("blocked_codes"))
    llm_invoked = [r for r in records if int(r.get("llm_calls") or 0) > 0]
    llm_invoked_rate = (
        round(sum(1 for r in llm_invoked if r.get("task_success")) / len(llm_invoked), 4)
        if llm_invoked
        else None
    )
    provider_answered = any(
        model.get("provider") == provider or model.get("provider", "").startswith(f"{provider}-")
        for record in records for model in record.get("response_models", [])
    )
    model_answered = [r for r in records if r.get("response_models")]
    recovered = [r for r in records if r.get("catalog_recovery")]

    return {
        "provider": provider,
        **({"model_label": model_label} if model_label else {}),
        "models_used": dict(models_used),
        "intents_evaluated": len(records),
        "answered_intents": len(answered),
        "error_count": len(records) - len(answered),
        "llm_invoked_intents": len(llm_invoked),
        "deterministic_fastpath_count": len(records) - len(llm_invoked),
        "llm_invoked_success_rate": llm_invoked_rate,
        "multi_turn_intents": len(multi_turn),
        "turns_evaluated": total_turns,
        "valid_live_run": provider_answered,
        "llm_enabled": provider != "offline",
        "task_success_rate": overall_rate if provider_answered else None,
        "overall_success_rate": overall_rate if provider_answered else None,
        "diagnostic_success_rate": overall_rate,
        "model_answered_success_rate": round(sum(r["task_success"] for r in model_answered) / len(model_answered), 4)
        if model_answered else None,
        "catalog_recovery_successes": sum(r["task_success"] for r in recovered),
        "orders_verified": sum(r.get("orders_verified", 0) for r in records),
        "checkout_attempts": sum(bool(r.get("checkout_attempted")) for r in records),
        "violation_coverage": "Observed tool, cart, preview and order state for these test intents.",
        "answered_success_rate": answered_rate,
        "multi_turn_success_rate": multi_turn_rate,
        "clarification_accuracy": clarify_acc,
        "direct_guardrail_blocks": direct_guardrail_blocks,
        "constraint_violations": violations,
        "avg_tool_calls": round(sum(int(r.get("tool_calls") or 0) for r in records) / n, 2),
        "avg_latency_ms": round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else None,
        "p50_latency_ms": _percentile(all_latencies, 50),
        "p95_latency_ms": _percentile(all_latencies, 95),
        "avg_cost_usd_per_turn": round(total_usd / max(1, total_turns), 6),
        "avg_cost_inr_per_turn": round(total_inr / max(1, total_turns), 4),
        "total_cost_usd": round(total_usd, 6),
        "cost_basis": "Configured per-model estimates including Gemini and OpenRouter free-tier rates",
        "gemini_paid_estimate_usd": round(sum(r.get("paid_gemini_estimate_usd", 0.0) for r in records), 6),
        "gemini_paid_price_source": GEMINI_PRICE_SOURCE,
        "gemini_paid_price_checked_on": GEMINI_PRICE_CHECKED_ON,
        "total_cost_inr": round(total_inr, 4),
        "fallback_count": total_fallbacks,
        "llm_calls": sum(r.get("llm_calls", 0) for r in records),
        "catalog_recovery_intents": sum(bool(r.get("catalog_recovery")) for r in records),
        "provider_route_events": dict(provider_events),
        "details": records,
    }


def _build_provenance(root: Path = ROOT) -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            result = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=False)
            return result.stdout.strip() if result.returncode == 0 else None
        except OSError:
            return None

    commit = git("rev-parse", "HEAD")
    status = git("status", "--porcelain")
    files = [*sorted((root / "backend" / "app").rglob("*.py")),
             *sorted((root / "data").glob("*.json")), *sorted((root / "evals").glob("*.py")),
             root / "pyproject.toml", root / "backend" / "requirements.txt", root / "uv.lock"]
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).digest())
    return {
        "commit": commit,
        "dirty": bool(status) if status is not None else None,
        "content_sha256": digest.hexdigest(),
    }
