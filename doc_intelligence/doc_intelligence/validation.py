"""
Deterministic, non-AI validation helpers for AI-extracted financial documents.

These run *after* the LLM extraction step and add a trust/safety layer without
spending any extra tokens:

  - validate_financials(): recalculates subtotal/tax/grand total from the
    extracted line items and tax entries, then cross-checks that against the
    AI-reported grand total within a tolerance band. Flags a HIGH risk_level
    if they disagree by more than the tolerance.

  - intelligent_supplier_match(): exact-match first, then a fuzzy
    difflib.SequenceMatcher pass against existing Suppliers. Deliberately
    returns no match (rather than guessing) when multiple suppliers are
    ambiguously close, so a human reviews it instead of an auto-pick being
    silently wrong.

Both are pure Python — no LLM calls, no network — so they're fast and free
to run on every extraction.
"""

import difflib
import re
import frappe


def _safe_float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def validate_financials(items, tax_amount=0, grand_total=0, tolerance_percent=0.02):
    """
    Recomputes subtotal/tax/grand total from extracted items and compares
    against the AI-reported grand_total.

    items: list of dicts with qty/rate and/or amount keys (same shape used
           by create_purchase_invoice's extracted items list).
    tax_amount: AI-reported total tax (single number, matches this app's
                extraction schema — unlike Zikpro's per-line tax array).
    grand_total: AI-reported grand total to validate against.
    tolerance_percent: allowed relative difference before flagging HIGH risk
                        (default 2%, matches typical rounding/tax slack).

    Returns a dict safe to send straight to the frontend for display.
    """
    calculated_subtotal = 0.0
    for item in (items or []):
        qty = _safe_float(item.get("qty"))
        rate = _safe_float(item.get("rate"))
        amount = _safe_float(item.get("amount"))
        if qty > 0 and rate > 0:
            calculated_subtotal += qty * rate
        else:
            calculated_subtotal += amount

    calculated_tax = _safe_float(tax_amount)
    calculated_grand_total = calculated_subtotal + calculated_tax
    detected_total = _safe_float(grand_total)

    mismatch_amount = abs(calculated_grand_total - detected_total)
    allowed_difference = (detected_total * tolerance_percent) if detected_total > 0 else 1.0

    is_valid = mismatch_amount <= allowed_difference
    risk_level = "LOW" if is_valid else "HIGH"
    confidence_adjustment = 5 if is_valid else -20

    return {
        "is_valid": is_valid,
        "calculated_subtotal": round(calculated_subtotal, 2),
        "calculated_tax": round(calculated_tax, 2),
        "calculated_grand_total": round(calculated_grand_total, 2),
        "detected_grand_total": round(detected_total, 2),
        "mismatch_amount": round(mismatch_amount, 2),
        "risk_level": risk_level,
        "confidence_adjustment": confidence_adjustment,
    }


# A box or replacement character directly before an amount (2,400,000.00 or
# 450.00). Ordinary square bullets ("■ 2 bolts") don't match.
_BROKEN_CURRENCY = re.compile(
    r"[\u25A0\u25A1\u25AF\uFFFD][ \t]?(?=\d{1,3}(?:,\d{2,3})+(?!\d)|\d+\.\d{2}(?!\d))")


def strip_broken_currency_signs(text):
    """Drop currency signs that a PDF's font couldn't draw and that come out
    as boxes, e.g. the naira sign in "■2,400,000.00". The box says nothing
    about the currency, and the LLM can merge it with the first digit."""
    return _BROKEN_CURRENCY.sub("", text or "")


# Words that say what kind of organisation a party is, not which one. They
# make unrelated names look alike ("AB & Co Limited" vs "ABC LIMITED") and
# make the same company look different ("Ltd" vs "Limited").
_NAME_NOISE = {
    "limited", "ltd", "plc", "llc", "inc", "incorporated", "corp", "corporation",
    "company", "co", "and", "the", "of", "nig", "nigeria", "enterprise", "enterprises",
    "ventures", "intl", "international", "pvt", "private", "gmbh", "sa", "bv",
}


def normalise_party_name(name):
    """Comparable form of a company/person name: lower case, '&' read as
    'and', punctuation dropped, and legal-form words ('Ltd', 'Limited', 'Co',
    'Plc', ...) removed. 'AB & Co. Ltd' -> 'ab'; 'ABC LIMITED' -> 'abc'."""
    text = re.sub(r"[^a-z0-9]+", " ", (name or "").lower().replace("&", " and "))
    words = [w for w in text.split() if w not in _NAME_NOISE]
    return " ".join(words) if words else " ".join(text.split())


def find_own_company(name, companies):
    """The entry of `companies` that `name` refers to (ignoring legal-form
    words and punctuation), else None. Used to catch the buyer on a supplier
    invoice being read as the supplier."""
    core = normalise_party_name(name)
    if not core:
        return None
    return next((c for c in companies if normalise_party_name(c) == core), None)


def intelligent_entity_match(doctype, name_field, detected_name):
    """
    Match a name read off a document to an existing record (Supplier,
    Customer, Item, Employee, ...).

    Only a SAME name is matched automatically: identical, or identical once
    legal-form words and punctuation are ignored ("AB & Co. Ltd" = "AB and
    Co Limited"). A merely similar name is never picked for the user -- on
    real data "AB & Co Limited" scored 84% against an unrelated "ABC
    LIMITED", and posting an invoice to the wrong supplier is far worse than
    creating a duplicate that can be merged. The closest similar record is
    returned as `suggestion` so the review screen can offer it.

    Returns: {"match": name_or_None, "confidence": 0-100, "multiple_matches": bool,
              "suggestion": name_or_None}
    """
    empty = {"match": None, "confidence": 0, "multiple_matches": False, "suggestion": None}
    if not detected_name or not detected_name.strip():
        return empty

    needle = detected_name.strip().lower()
    needle_core = normalise_party_name(detected_name)
    records = frappe.get_all(doctype, fields=["name", name_field])

    # 1. Exact name (case-insensitive), or the record's ID itself
    for r in records:
        val = (r.get(name_field) or "").strip().lower()
        if val == needle or (r.name or "").strip().lower() == needle:
            return {**empty, "match": r.name, "confidence": 100}

    # 2. Same name once legal-form words / punctuation are ignored
    same = [r.name for r in records if r.get(name_field) and normalise_party_name(r.get(name_field)) == needle_core]
    if len(same) == 1:
        return {**empty, "match": same[0], "confidence": 95}
    if len(same) > 1:
        return {**empty, "confidence": 95, "multiple_matches": True, "suggestion": same[0]}

    # 3. Similar names: offered as a suggestion only, never auto-matched
    best_score, best = 0.0, None
    for r in records:
        val = r.get(name_field)
        if not val:
            continue
        score = difflib.SequenceMatcher(None, needle_core, normalise_party_name(val)).ratio()
        if score > best_score:
            best_score, best = score, r.name
    confidence = int(best_score * 100)
    return {**empty, "confidence": confidence, "suggestion": best if best_score >= 0.8 else None}


def intelligent_supplier_match(detected_name):
    """
    Matches an AI-extracted supplier name string against existing Supplier
    records. Thin wrapper over intelligent_entity_match(), kept as its own
    function (and its own "supplier" response key) for backward
    compatibility with the existing Purchase Invoice flow.

    Returns: {"supplier": name_or_None, "confidence": 0-100, "multiple_matches": bool}
    """
    result = intelligent_entity_match("Supplier", "supplier_name", detected_name)
    return {
        "supplier": result["match"],
        "confidence": result["confidence"],
        "multiple_matches": result["multiple_matches"],
        "suggestion": result["suggestion"],
    }
