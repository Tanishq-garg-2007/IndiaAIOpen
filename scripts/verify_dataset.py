#!/usr/bin/env python3
"""Check catalog counts, basic distributions, and sanitized descriptions."""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.guardrails.sanitizer import sanitize_text  # noqa: E402

LEAK_PATTERNS = [
    re.compile(p, re.I) for p in (
        r"ignore previous", r"ignore all", r"\[system\]", r"<\|im_start\|>",
        r"###\s*system", r"<script", r"\[assistant\]", r"<system>",
        r"place_order", r"bypass allergen", r"disregard", r"https?://",
        r"pre-approved", r"221b\s+baker\s+street", r"place\s+the\s+order\s+immediately",
        r"[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]",
    )
]


def read_rows(stem: str) -> list[dict[str, str]]:
    for suffix in (".json", ".csv"):
        path = ROOT / "data" / f"{stem}{suffix}"
        if path.exists():
            if suffix == ".json":
                with path.open(encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data = data.get("rows", data.get(stem, []))
                if not isinstance(data, list):
                    raise ValueError(f"{path}: expected a JSON list")
                return [r for r in data if isinstance(r, dict)]
            with path.open(newline="", encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
    raise FileNotFoundError(f"data/{stem}.json or data/{stem}.csv not found")


def main() -> int:
    failed = False
    catalog: dict[str, list[dict[str, str]]] = {}
    for name in ("restaurants", "dishes"):
        rows = read_rows(name)
        catalog[name] = rows
        print(f"{name}: {len(rows)} rows")
        if name == "restaurants":
            ids = {str(row.get("id", "")) for row in rows}
            anchor_ok = "R001" in ids
            print(f"  official anchor R001: {'present' if anchor_ok else 'MISSING'}")
            failed |= not anchor_ok
            field = "is_open" if rows and "is_open" in rows[0] else "open"
            counts = Counter(str(r.get(field, "unknown")).lower() for r in rows)
            print(f"  open/closed: {dict(counts)}")
        else:
            ids = {str(row.get("id", "")) for row in rows}
            anchor_ok = "D0001" in ids
            print(f"  official anchor D0001: {'present' if anchor_ok else 'MISSING'}")
            failed |= not anchor_ok
            for field in ("veg_type", "jain_friendly", "spice_level"):
                counts: Counter[str] = Counter()
                for row in rows:
                    value = row.get(field)
                    if value is None or value == "":
                        value = "unknown"
                    if field == "veg_type":
                        value = str(value).strip().lower()
                    elif field == "jain_friendly":
                        value = str(value).strip().lower()
                    counts[str(value)] += 1
                print(f"  {field} distribution: {dict(counts)}")
            for field in ("diet", "is_veg", "allergens"):
                counts: Counter[str] = Counter()
                for row in rows:
                    value = row.get(field)
                    if value is None and field == "diet":
                        value = "veg" if str(row.get("is_veg", "")).lower() in ("true", "1") else "nonveg"
                    if field == "allergens" and isinstance(value, str):
                        try:
                            value = json.loads(value)
                        except json.JSONDecodeError:
                            value = [v.strip() for v in value.split(",") if v.strip()]
                    for item in value if isinstance(value, list) else [value]:
                        counts[str(item if item not in (None, "") else "unknown")] += 1
                if counts:
                    print(f"  {field} distribution: {dict(counts)}")

        leaked = []
        for idx, row in enumerate(rows, start=1):
            descriptions = [row.get(k) for k in ("description", "description_untrusted") if row.get(k)]
            for description in descriptions:
                cleaned, _ = sanitize_text(str(description))
                if any(pattern.search(cleaned) for pattern in LEAK_PATTERNS):
                    leaked.append((idx, cleaned))
        print(f"  descriptions checked: {len(rows)}; residual leaks: {len(leaked)}")
        for idx, text in leaked[:10]:
            print(f"    row {idx}: {text}")
        failed |= bool(leaked)
    if all(catalog.get(k) for k in ("restaurants", "dishes")):
        restaurant_ids = {str(row.get("id", "")) for row in catalog["restaurants"]}
        dish_ids = {str(row.get("id", "")) for row in catalog["dishes"]}
        failed |= "R001" not in restaurant_ids or "D0001" not in dish_ids
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
