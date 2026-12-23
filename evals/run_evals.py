"""Reproducible benchmark harness for Twiggy Genie (Groq vs Gemini/Gemma).

Usage:
    python evals/run_evals.py --limit 40 --providers groq,gemini --base-url http://localhost:8000
    python evals/run_evals.py --limit 10 --providers groq --in-process
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(1, str(ROOT))


from evals.eval_paths import _report_path
from evals.execution import (
    PROVIDER_ENV_KEYS,
    _check_provider_keys,
    _run_provider_eval,
)
from evals.execution import (
    _run_single_intent as _run_single_intent,
)
from evals.intent_datasets import (
    _normalize_intent,
    reconcile_intent_datasets,
)
from evals.reporting import (
    _atomic_write_json,
    _build_provenance,
    _load_checkpoint,
)
from evals.reporting import (
    _build_provider_summary as _build_provider_summary,
)
from evals.scoring import (
    SCORER_VERSION,
)
from evals.scoring import (
    _evaluate_intent as _evaluate_intent,
)


async def main_async(args: argparse.Namespace) -> int:
    intents_path = Path(args.intents)
    alignment = reconcile_intent_datasets(
        ROOT / "evals" / "intents.json",
        ROOT / "data" / "intents.json",
        active_intents_path=intents_path,
    )
    if args.check_intents:
        print(json.dumps(alignment, indent=2))
        return 0

    source = intents_path.read_bytes()
    raw_intents = json.loads(source)[: args.limit]
    intents = [_normalize_intent(it) for it in raw_intents]
    providers = [p.strip().lower() for p in args.providers.split(",") if p.strip()]
    delay_seconds = max(0.0, float(args.delay_seconds))
    model_label = (args.model_label or "").strip()

    if not args.in_process and "offline" in providers:
        print("The offline baseline requires --in-process.")
        return 2
    if args.in_process:
        available, missing = _check_provider_keys([provider for provider in providers if provider != "offline"])
        if "offline" in providers:
            available.insert(0, "offline")
    else:
        available = [provider for provider in providers if provider in PROVIDER_ENV_KEYS]
        missing = {provider: "Unknown provider" for provider in providers if provider not in PROVIDER_ENV_KEYS}
    if missing:
        print("Missing API keys (skipping these providers, no fake metrics generated):")
        for prov, key_name in missing.items():
            print(f"  - {prov}: set {key_name} in .env or environment")

    if not available:
        print("\nERROR: No requested provider has an API key configured. Aborting honest eval run.")
        return 2

    from app.config import get_settings as _get_settings
    _cfg = _get_settings()
    if args.resume and not args.out:
        print("ERROR: --resume requires an explicit --out checkpoint.")
        return 2
    if args.resume and not args.in_process and not args.build_id:
        print("ERROR: remote resume requires --build-id for the deployed revision.")
        return 2
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out_path = Path(args.out or f"evals/runs/{stamp}.json")
    run_signature = {
        "intents_sha256": hashlib.sha256(source).hexdigest(),
        "scorer_version": SCORER_VERSION,
        "target": "in-process" if args.in_process else args.base_url.rstrip("/"),
        "configured_models": [_cfg.groq_model, _cfg.gemini_model, _cfg.gemini_fallback_model, _cfg.openrouter_model],
        "build": _build_provenance(),
        "target_build_id": args.build_id,
        "limit": args.limit,
        "providers": available,
    }
    checkpoint = _load_checkpoint(out_path, run_signature) if args.resume else {}
    if args.resume and checkpoint:
        print(f"Resuming from checkpoint {out_path} ({sum(len(v) for v in checkpoint.values())} completed intents).")

    results_by_provider: list[dict[str, Any]] = []

    def _make_payload() -> dict[str, Any]:
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "intents_file": _report_path(intents_path),
            "intent_count": len(intents),
            "run_signature": run_signature,
            "delay_seconds": delay_seconds,
            **({"model_label": model_label} if model_label else {}),
            "dataset_alignment": alignment,
            "dataset_limitations": {it["id"]: it["dataset_limitation"] for it in intents if it.get("dataset_limitation")},
            "skipped_providers": missing,
            "providers": results_by_provider,
        }

    def _checkpoint_writer(prov_idx: int):
        def _write(summary: dict[str, Any]) -> None:
            if prov_idx < len(results_by_provider):
                results_by_provider[prov_idx] = summary
            else:
                results_by_provider.append(summary)
            _atomic_write_json(out_path, _make_payload())

        return _write

    async def _run_all(client: httpx.AsyncClient, mode_label: str) -> None:
        for prov_idx, provider in enumerate(available):
            print(f"Running {len(intents)} intents on provider '{provider}' ({mode_label}, delay={delay_seconds}s)...")
            resumed = checkpoint.get((provider, model_label))
            from contextlib import nullcontext
            from unittest.mock import patch

            from app.agent.llm_router import LLMRouter, ProviderUnavailable

            async def unavailable(*_args, **_kwargs):
                raise ProviderUnavailable([], "Model calls disabled for the offline baseline")

            with patch.object(LLMRouter, "complete", unavailable) if provider == "offline" else nullcontext():
                summary = await _run_provider_eval(
                    client,
                    provider,
                    intents,
                    delay_seconds=delay_seconds,
                    model_label=model_label,
                    resumed_by_id=resumed,
                    on_checkpoint=_checkpoint_writer(prov_idx),
                )
            if prov_idx < len(results_by_provider):
                results_by_provider[prov_idx] = summary
            else:
                results_by_provider.append(summary)

    if args.in_process:
        prev_app_base_url = os.environ.get("APP_BASE_URL")
        previous_database = os.environ.get("DATABASE_URL")
        temp_database = tempfile.TemporaryDirectory(prefix="twiggy-eval-")
        path = Path(temp_database.name, "eval.sqlite3")
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{path.as_posix()}"
        os.environ["APP_BASE_URL"] = "http://testserver"
        from app.config import get_settings

        get_settings.cache_clear()
        try:
            from unittest.mock import patch

            from app.commerce import helpers
            from app.commerce.simulator import stop_order_simulations
            from app.db.session import AsyncSessionLocal, engine, init_db
            from app.main import app
            from app.mcp_server.server import mcp
            from app.seed import seed_database

            await init_db()
            async with AsyncSessionLocal() as session:
                await seed_database(session)

            async with mcp.session_manager.run():
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                    clock = datetime(2026, 1, 1, 13, 30, tzinfo=timezone.utc)
                    with patch.object(helpers, "_current_time", return_value=clock):
                        await _run_all(client, "in-process at 19:00 IST")
        finally:
            if prev_app_base_url is None:
                os.environ.pop("APP_BASE_URL", None)
            else:
                os.environ["APP_BASE_URL"] = prev_app_base_url
            if "engine" in locals():
                await stop_order_simulations()
                await engine.dispose()
            if previous_database is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_database
            temp_database.cleanup()
            get_settings.cache_clear()
    else:
        async with httpx.AsyncClient(base_url=args.base_url.rstrip("/")) as client:
            await _run_all(client, f"against {args.base_url}")

    _atomic_write_json(out_path, _make_payload())

    print(f"\nSaved honest eval results to {out_path}")
    for summary in results_by_provider:
        label = f"{summary['provider']}:{summary['model_label']}" if summary.get("model_label") else summary["provider"]
        if not summary["llm_enabled"]:
            print(f"  [{label}] baseline={summary['diagnostic_success_rate']:.1%}")
            continue
        if not summary["valid_live_run"]:
            print(f"  [{label}] INVALID LIVE RUN: the requested provider returned no model responses.")
            continue
        ans = f"{summary['answered_success_rate']*100:.1f}%" if summary.get("answered_success_rate") is not None else "n/a"
        mt = f"{summary['multi_turn_success_rate']*100:.1f}%" if summary.get("multi_turn_success_rate") is not None else "n/a"
        clar = f"{summary['clarification_accuracy']*100:.1f}%" if summary.get("clarification_accuracy") is not None else "n/a"
        print(
            f"  [{label}] overall={summary['overall_success_rate']*100:.1f}% answered={ans} "
            f"multi_turn={mt} clarify={clar} blocks={summary['direct_guardrail_blocks']} "
            f"violations={summary['constraint_violations']} avg_tools={summary['avg_tool_calls']} "
            f"p50={summary['p50_latency_ms']}ms p95={summary['p95_latency_ms']}ms "
            f"avg_cost=INR {summary['avg_cost_inr_per_turn']}"
        )
    return 0 if all(summary["valid_live_run"] or not summary["llm_enabled"] for summary in results_by_provider) else 2


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run honest Twiggy Genie evaluations.")
    parser.add_argument("--limit", type=int, default=40, help="Max intents to evaluate (default: 40)")
    parser.add_argument(
        "--providers",
        type=str,
        default="groq,gemini",
        help="Comma-separated routes, e.g. groq,gemini or offline,gemini with --in-process",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default="http://localhost:8000",
        help="Base URL of running Twiggy API server",
    )
    parser.add_argument(
        "--in-process",
        action="store_true",
        help="Run directly against FastAPI ASGI app without starting uvicorn",
    )
    parser.add_argument(
        "--intents",
        type=str,
        default="data/intents.json",
        help="Path to intents JSON file (default: official data/intents.json; use evals/intents.json for multi-turn/adversarial regression)",
    )
    parser.add_argument(
        "--out",
        type=str,
        default=None,
        help="Output checkpoint (defaults to a new timestamped file under evals/runs)",
    )
    parser.add_argument("--build-id", help="Deployed build identifier for remote provenance and resume")
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=0.0,
        help="Seconds to pause between intents for free-tier rate-limit pacing (default: 0.0)",
    )
    parser.add_argument(
        "--model-label",
        type=str,
        default="",
        help="Optional label recorded alongside provider summary (e.g. qwen3.8-27b-paced)",
    )
    parser.add_argument(
        "--check-intents",
        action="store_true",
        help="Print evals/intents.json vs data/intents.json reconciliation report and exit",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing --out checkpoint, skipping completed non-error intents",
    )
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async(parse_args())))
