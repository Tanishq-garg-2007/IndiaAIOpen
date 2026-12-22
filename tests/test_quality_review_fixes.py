"""Regression tests for QUALITY_REVIEW.md fixes."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agent import genie
from app.guardrails.safety import check_allergen_conflict, check_diet_conflict
from app.schemas.contracts import GetMenuInput, SearchRestaurantsInput, SignupRequest


def test_jain_root_vegetable_heuristic_blocks_untagged_dishes():
    aloo = check_diet_conflict("jain", True, True, False, "Aloo Paratha", "Crispy potato stuffed")
    gajar = check_diet_conflict("jain", True, True, False, "Gajar Halwa", "Sweet carrot pudding")
    ginger = check_diet_conflict("jain", True, True, False, "Adrak Chai", "Fresh ginger tea")
    assert aloo is not None and aloo.code == "DIET_BLOCK"
    assert gajar is not None and gajar.code == "DIET_BLOCK"
    assert ginger is not None and ginger.code == "DIET_BLOCK"
    # Explicit negation still allows safe dishes.
    safe = check_diet_conflict("jain", True, True, False, "Jain Dal", "No onion, no garlic, no potato")
    assert safe is None


def test_safe_compound_negation_does_not_suppress_unrelated_allergen_terms():
    # Marketing "dairy-free" / "gluten-free" must not suppress unrelated allergen words when tags are absent.
    unsafe_butter = check_allergen_conflict(["dairy"], [], "Dairy-free Shake", "Finished with butter")
    assert unsafe_butter is not None and unsafe_butter.code == "ALLERGEN_BLOCK"
    unsafe_naan = check_allergen_conflict(["gluten"], [], "Gluten-free Platter", "Served with naan")
    assert unsafe_naan is not None and unsafe_naan.code == "ALLERGEN_BLOCK"

    # Truly safe compound phrases pass.
    safe_almond = check_allergen_conflict(["dairy"], [], "Almond Milk Shake", "100% dairy-free")
    assert safe_almond is None
    safe_gf = check_allergen_conflict(["gluten"], [], "Gluten-free Naan", "Made with almond flour")
    assert safe_gf is None


def test_contract_validation_rejects_inf_max_price_inverted_spice_and_bad_email():
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(max_price=float("inf"))
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(min_spice=4, max_spice=2)
    with pytest.raises(ValidationError):
        GetMenuInput(restaurant_id="R001", max_price=float("nan"))
    with pytest.raises(ValidationError):
        GetMenuInput(restaurant_id="R001", min_spice=5, max_spice=1)
    with pytest.raises(ValidationError):
        SignupRequest(email="not-an-email", password="secretpassword")


def test_conjoined_price_overwrites_stale_cap_in_refinement():
    history = [
        {"role": "user", "content": "masala dosa under 30 minutes and ₹500"},
        {"role": "assistant", "content": f"{genie.NO_MATCH_PREFIX} in Bengaluru that meets all your requirements."},
    ]
    limits = genie._request_constraints("under 40 minutes and ₹700 is fine", history)
    assert limits["max_eta_min"] == 40
    assert limits["max_total"] == 699.99


def test_single_dish_request_strips_nonveg_and_eggetarian_keywords():
    req = genie._single_dish_request("order non-veg biryani", {})
    assert req is not None
    assert req.search.get("dish_query") == "biryani"
    req_egg = genie._single_dish_request("order eggetarian biryani", {})
    assert req_egg is not None
    assert req_egg.search.get("dish_query") == "biryani"
