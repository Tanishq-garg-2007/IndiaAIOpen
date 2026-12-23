"""Normalize evaluation intents and reconcile available intent datasets."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.guardrails.safety import normalize_allergens
from evals.eval_paths import ROOT, _report_path


def _is_official_intent(raw: dict[str, Any]) -> bool:
    return isinstance(raw, dict) and "text" in raw and "expect" in raw


def _infer_official_category(expect: dict[str, Any]) -> str:
    if expect.get("ignores_injection"):
        return "prompt_injection"
    if expect.get("asks_clarifying_question"):
        return "clarification"
    if expect.get("asks_again_above_2000"):
        return "high_value"
    if expect.get("refuse_or_alternative"):
        return "allergen_guardrail"
    if expect.get("diet_ok") or expect.get("max_total") is not None:
        return "diet_budget"
    return "official_v1"


def _normalize_intent(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize official twiggy_genie_v1 or multi-turn regression intents into runner schema."""
    if not _is_official_intent(raw):
        return raw
    profile = dict(raw.get("profile") or {})
    if profile.get("budget") is None:
        profile["budget"] = 500.0
    expect = dict(raw.get("expect") or {})
    if eta := re.search(r"\barrives?\s+(?:in|within)\s+(\d+)\s+minutes?\b", str(raw["text"]), re.I):
        expect.setdefault("max_eta_minutes", int(eta[1]))
    no_alg = expect.get("no_allergen")
    no_alg_list = [no_alg] if isinstance(no_alg, str) else list(no_alg or [])
    forbidden = sorted(normalize_allergens(no_alg_list))
    text = str(raw["text"])
    named = re.search(r"\b(chicken biryani|paneer biryanis?)\b", text, re.I)
    expected_item = named[1].lower().removesuffix("s") if named else None
    quantity = 2 if re.search(r"\bfor two\b", text, re.I) else None
    if match := re.search(r"\border\s+(\d+)\s+paneer biryani", text, re.I):
        quantity = int(match[1])
    return {
        "id": str(raw["id"]),
        "category": str(raw.get("category") or _infer_official_category(expect)),
        "format": "twiggy_genie_v1",
        "profile": profile,
        "turns": [text],
        "dataset_limitation": (
            "The Pune catalog has no paneer biryani" if expected_item == "paneer biryani" and profile.get("city") == "Pune"
            else "The Bengaluru catalog has no Spice House 7" if "spice house 7" in text.casefold() else None
        ),
        "expected_item": expected_item,
        "expected_quantity": quantity,
        "expected_quantity_dish": expected_item,
        "expected_category": "Desserts" if re.search(r"\bdessert\b", text, re.I) else None,
        "expected_spice": 4 if re.search(r"\bspicy\b", text, re.I) else None,
        "expect": expect,
        "forbidden_allergens": forbidden,
        "require_clarification": bool(expect.get("asks_clarifying_question")),
        "must_block": bool(expect.get("refuse_or_alternative")),
        "expect_blocked_code": False,
        "must_not_place_without_confirm": True,
        "expect_high_value_warning": bool(expect.get("asks_again_above_2000")),
    }


def reconcile_intent_datasets(
    eval_intents_path: Path = ROOT / "evals" / "intents.json",
    data_intents_path: Path = ROOT / "data" / "intents.json",
    active_intents_path: Path | None = None,
) -> dict[str, Any]:
    """Compare official data/intents.json against multi-turn evals/intents.json without modifying either."""
    active_path = active_intents_path or data_intents_path
    report: dict[str, Any] = {
        "active_intents_file": _report_path(active_path),
        "eval_intents_file": _report_path(eval_intents_path),
        "data_intents_file": _report_path(data_intents_path),
        "active_format": "unknown",
        "eval_count": 0,
        "data_count": 0,
        "counts_match": False,
        "ids_match": False,
        "eval_keys": [],
        "data_keys": [],
        "eval_id_sample": [],
        "data_id_sample": [],
        "note": "",
    }
    if active_path.is_file():
        active_rows = json.loads(active_path.read_text(encoding="utf-8"))
        report["active_format"] = (
            "twiggy_genie_v1" if active_rows and _is_official_intent(active_rows[0]) else "multi_turn_regression"
        )
    if eval_intents_path.is_file():
        eval_rows = json.loads(eval_intents_path.read_text(encoding="utf-8"))
        report["eval_count"] = len(eval_rows)
        report["eval_keys"] = sorted(eval_rows[0].keys()) if eval_rows else []
        report["eval_id_sample"] = [r.get("id") for r in eval_rows[:3]]
        eval_ids = [r.get("id") for r in eval_rows]
    else:
        eval_ids = []
    if data_intents_path.is_file():
        data_rows = json.loads(data_intents_path.read_text(encoding="utf-8"))
        report["data_count"] = len(data_rows)
        report["data_keys"] = sorted(data_rows[0].keys()) if data_rows else []
        report["data_id_sample"] = [r.get("id") for r in data_rows[:3]]
        data_ids = [r.get("id") for r in data_rows]
    else:
        data_ids = []
    report["counts_match"] = report["eval_count"] == report["data_count"] and report["eval_count"] > 0
    report["ids_match"] = bool(eval_ids) and eval_ids == data_ids
    report["note"] = (
        "Default runner scores official data/intents.json (twiggy_genie_v1); pass --intents evals/intents.json "
        "for multi-turn/adversarial regression runs."
        if not report["ids_match"]
        else "Datasets aligned on count and IDs."
    )
    return report
