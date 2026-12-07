"""Operator review: correct or supply rating inputs, then re-rate without re-extraction.

A policy PDF often omits a selector the rate card needs (fuel, business type,
vehicle segment, territory). Rather than guessing, the reviewer supplies it.
Every override is validated against the rate cards' own vocabularies and is
recorded as evidence from "Operator review", so a decision always shows which
inputs came from the document and which from a person.
"""
from __future__ import annotations

import dataclasses
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .adapters.tata_aig import _TERRITORY_COLS
from .adapters.tata_aig_tw import tw_territories
from .classification import TW_PRODUCTS
from .engine import RATE_CARD_ROOT, rate_policy
from .models import AnalysisDecision, DecisionStatus, PolicyInput, SourceRef

OPERATOR_SOURCE = "Operator review"

TATA_SEGMENTS = ["Compact", "High End", "MPV SUV", "Mid Size", "Mini", "Quadricycle", "Ultra High End"]
# Pvtcar and TW sheets name their territory columns differently; offer both.
_TERRITORIES = sorted(set(_TERRITORY_COLS) | {name for name in tw_territories(RATE_CARD_ROOT)
                                             if name.upper() not in _TERRITORY_COLS})

# field -> (kind, label, choices). Choices mirror the rate cards' vocabularies.
FIELDS: dict[str, tuple[str, str, list[str] | None]] = {
    "vehicle_class": ("choice", "Vehicle class", ["Private car", "Two-wheeler"]),
    "policy_type": ("choice", "Policy type", ["Package", "SAOD", "Standalone TP", *TW_PRODUCTS]),
    "body_type": ("choice", "Two-wheeler body type", ["Scooter", "Motorcycle", "Moped"]),
    "business_type": ("choice", "Business type", ["New", "Renewal", "Rollover"]),
    "fuel": ("choice", "Fuel", ["Petrol", "Diesel", "CNG", "LPG", "Electric", "Hybrid"]),
    "engine_cc": ("int", "Engine capacity (cc)", None),
    "vehicle_age_years": ("int", "Vehicle age (years)", None),
    "make": ("text", "Make", None),
    "rto_code": ("text", "RTO code (e.g. UP78)", None),
    "geography": ("text", "State / city", None),
    "zone": ("choice", "HDFC zone", ["Zone 1", "Zone 2"]),
    "territory": ("choice", "Tata AIG territory", _TERRITORIES),
    "vehicle_segment": ("choice", "Tata AIG vehicle segment", TATA_SEGMENTS),
    "ncb_state": ("choice", "NCB", ["NCB", "Non-NCB"]),
    "od_premium": ("decimal", "OD premium (₹)", None),
    "tp_premium": ("decimal", "TP premium (₹)", None),
    "net_premium": ("decimal", "Net premium (₹)", None),
}

# Inputs each insurer's rate card selects on (shown first in the review form).
REQUIRED_BY_INSURER: dict[str, list[str]] = {
    # HDFC zone is derived from the state; "zone" stays available under "Show all inputs".
    "hdfc-ergo": ["policy_type", "fuel", "geography", "ncb_state", "od_premium"],
    "reliance-indusind": ["vehicle_class", "policy_type", "body_type", "rto_code", "fuel", "geography", "make",
                          "engine_cc", "od_premium", "tp_premium"],
    "godigit": ["vehicle_class", "policy_type", "business_type", "rto_code", "body_type", "fuel", "engine_cc",
                "vehicle_age_years", "make", "od_premium", "tp_premium"],
    "tata-aig": ["vehicle_class", "policy_type", "business_type", "territory", "body_type", "fuel",
                 "vehicle_segment", "ncb_state", "od_premium", "tp_premium", "net_premium"],
}


def _premiums(product: str, od_field: str = "od_premium", tp_field: str = "tp_premium") -> list[str]:
    """Premium bases a product is paid on: no OD for TP-only covers, no TP for OD-only covers."""
    tp_only = product in ("SATP", "TW SATP")
    od_only = product in ("SAOD", "TW SAOD")
    return ([] if tp_only else [od_field]) + ([] if od_only else [tp_field])


def _grid_inputs(insurer: str, product: str, policy: PolicyInput) -> list[str]:
    """Selectors the insurer's grid for this product actually reads (see adapters/*)."""
    body = (policy.body_type or "").casefold()
    if product in TW_PRODUCTS:
        if insurer == "godigit":
            segment = ["body_type"] + (["engine_cc", "make"] if body == "motorcycle" else [])
            return ["rto_code", *segment, *_premiums(product)]
        if insurer == "reliance-indusind":
            fresh = ["make", "fuel"] if product in ("TW 1+5", "TW 5+5") else []
            return ["body_type", "rto_code", "geography", *fresh, *_premiums(product)]
        if insurer == "tata-aig":
            return ["body_type", "business_type", "territory", *_premiums(product)]
        return []
    if insurer == "hdfc-ergo":
        return [] if product == "SATP" else ["geography", "fuel", "ncb_state", "od_premium"]
    if insurer == "reliance-indusind":
        package = ["fuel", "engine_cc"] if product == "Package" else []
        return ["geography", *package, *_premiums(product)]
    if insurer == "godigit":
        if product == "SATP":
            return ["rto_code", "fuel", "engine_cc", "vehicle_age_years", "tp_premium"]
        if product == "Package":
            return ["business_type", "rto_code", "make", "od_premium"]
        return []  # the workbook has no 4W SAOD grid
    if insurer == "tata-aig":
        ncb = [] if product == "SATP" else ["ncb_state"]
        basis = ["net_premium"] if product == "SATP" else ["od_premium"]
        return ["geography", "business_type", "fuel", "vehicle_segment", *ncb, *basis]
    return []


def required_inputs(policy: PolicyInput) -> list[str]:
    """Inputs this policy's rating needs, given its insurer, vehicle class and product.

    Only what the selected grid reads is listed, so a private-car policy is never
    asked for a two-wheeler body type (and vice versa). Vehicle class and policy
    type are listed only when they could not be read, because nothing can be
    rated until they are known.
    """
    from .classification import classify_policy
    from .identification import identify_from_policy

    insurer, _ = identify_from_policy(policy)
    if insurer is None:
        return []
    product, _ = classify_policy(policy)
    if product is None:
        return ["vehicle_class", "policy_type"]
    return ([] if policy.vehicle_class else ["vehicle_class"]) + _grid_inputs(insurer, product, policy)


# Inputs a card can use besides its grid selectors: HDFC's zone stands in for the
# state, HDFC treats new business as NCB, Tata's territory stands in for the state.
_ALTERNATES = {"hdfc-ergo": ["zone", "business_type"], "tata-aig": ["territory"]}


def optional_inputs(policy: PolicyInput) -> list[str]:
    """Other inputs this insurer's card can use for this kind of vehicle ("Show all inputs").

    Lets a reviewer correct any value the card reads (for any of its products, in
    case the policy type itself was misread), but never offers another insurer's
    fields: an HDFC policy is not shown Tata AIG territory or segment.
    """
    from .classification import CAR_PRODUCTS
    from .identification import identify_from_policy

    insurer, _ = identify_from_policy(policy)
    required = required_inputs(policy)
    if insurer is None:
        return [name for name in ("vehicle_class", "policy_type") if name not in required]
    two_wheeler = (policy.vehicle_class or "").casefold() == "two-wheeler"
    products = TW_PRODUCTS if two_wheeler else CAR_PRODUCTS
    # Every product of this vehicle class, and a motorcycle as well as a scooter.
    probe = dataclasses.replace(policy, body_type="Motorcycle")
    usable = ["vehicle_class", "policy_type"]
    for product in products:
        usable += _grid_inputs(insurer, product, probe)
    if not two_wheeler:
        usable += _ALTERNATES.get(insurer, [])
    return [name for name in FIELDS if name in usable and name not in required]


# Evidence keys the adapters check for each overridable field.
_EVIDENCE_KEYS = {"geography": ["geography", "state"], "policy_type": ["policy_type", "cover"]}


def options() -> dict[str, Any]:
    return {
        "fields": [{"name": name, "kind": kind, "label": label, "choices": choices}
                   for name, (kind, label, choices) in FIELDS.items()],
        "required_by_insurer": REQUIRED_BY_INSURER,
    }


def _field_kinds() -> dict[str, str]:
    kinds = {}
    for f in dataclasses.fields(PolicyInput):
        kind = str(f.type)
        kinds[f.name] = "decimal" if "Decimal" in kind else "int" if kind.startswith("int") else \
            "tuple" if "tuple" in kind else "dict" if "dict" in kind else "bool" if "bool" in kind else "str"
    return kinds


def policy_to_dict(policy: PolicyInput) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in dataclasses.fields(PolicyInput):
        value = getattr(policy, f.name)
        if f.name == "source_evidence":
            out[f.name] = {k: [dataclasses.asdict(ref) for ref in refs] for k, refs in value.items()}
        elif isinstance(value, Decimal):
            out[f.name] = str(value)
        elif isinstance(value, tuple):
            out[f.name] = list(value)
        else:
            out[f.name] = value
    return out


def policy_from_dict(data: dict[str, Any]) -> PolicyInput:
    kinds = _field_kinds()
    values: dict[str, Any] = {}
    for name, kind in kinds.items():
        raw = data.get(name)
        if raw is None:
            continue
        if name == "source_evidence":
            values[name] = {k: [SourceRef(**ref) for ref in refs] for k, refs in raw.items()}
        elif kind == "decimal":
            values[name] = Decimal(str(raw))
        elif kind == "int":
            values[name] = int(raw)
        elif kind == "tuple":
            values[name] = tuple(raw)
        else:
            values[name] = raw
    return PolicyInput(**values)


def normalize_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize reviewer input. Empty values remove an override."""
    clean: dict[str, Any] = {}
    for name, value in (raw or {}).items():
        if name not in FIELDS:
            raise ValueError(f"'{name}' cannot be overridden.")
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        kind, label, choices = FIELDS[name]
        if kind == "choice":
            match = next((c for c in choices or [] if c.casefold() == str(value).strip().casefold()), None)
            if match is None:
                raise ValueError(f"{label}: '{value}' is not one of the rate-card values.")
            clean[name] = match
        elif kind == "int":
            try:
                number = int(str(value).strip())
            except ValueError as exc:
                raise ValueError(f"{label} must be a whole number.") from exc
            if not 0 <= number <= 100_000:
                raise ValueError(f"{label} is out of range.")
            clean[name] = number
        elif kind == "decimal":
            try:
                number = Decimal(str(value).replace(",", "").replace("₹", "").strip())
            except InvalidOperation as exc:
                raise ValueError(f"{label} must be an amount.") from exc
            if not number.is_finite() or number < 0:
                raise ValueError(f"{label} must be a non-negative amount.")
            clean[name] = str(number)
        else:
            text = str(value).strip()
            if len(text) > 120:
                raise ValueError(f"{label} is too long.")
            clean[name] = text.upper() if name == "rto_code" else text
    return clean


def apply_overrides(policy: PolicyInput, overrides: dict[str, Any]) -> PolicyInput:
    ref = SourceRef(OPERATOR_SOURCE, role="user_override")
    for name, value in overrides.items():
        if FIELDS[name][0] == "decimal":
            value = Decimal(value)
        setattr(policy, name, value)
        if name == "policy_type":
            policy.cover = value
        for key in _EVIDENCE_KEYS.get(name, [name]):
            policy.source_evidence[key] = [ref]
    return policy


def is_overridden(policy: PolicyInput, name: str) -> bool:
    return any(ref.source_file == OPERATOR_SOURCE for ref in policy.source_evidence.get(name, []))


def assessment_status(decision: AnalysisDecision, ocr_pages_limited: bool) -> str:
    """Complete only when every applicable component has a confirmed rate and amount."""
    amounts_known = all(d.commission_amount is not None for d in (decision.od, decision.tp)
                        if d.applicable and d.status == DecisionStatus.RESOLVED)
    return ("complete" if decision.status == DecisionStatus.RESOLVED and amounts_known and not ocr_pages_limited
            else "incomplete")


def totals(decision: AnalysisDecision) -> dict[str, str | None]:
    amounts = [d.commission_amount for d in (decision.od, decision.tp)
               if d.applicable and d.status == DecisionStatus.RESOLVED and d.commission_amount is not None]
    return {"commission_total": str(sum(amounts, Decimal("0"))) if amounts else None,
            "currency": "INR"}


def rerate(result: dict[str, Any], raw_overrides: dict[str, Any],
           rate_card_root: str | Path = RATE_CARD_ROOT) -> dict[str, Any]:
    """Return a new result with overrides applied to the extracted inputs and decisions recomputed."""
    from .document_pipeline import decision_dict  # local import: document_pipeline imports this module

    base = result.get("policy_input")
    if not base:
        raise LookupError("This analysis predates input review. Re-run the analysis, then review its inputs.")
    overrides = normalize_overrides(raw_overrides)
    policy = apply_overrides(policy_from_dict(base), overrides)
    decision = rate_policy(policy, rate_card_root)
    updated = dict(result)
    updated["overrides"] = overrides
    updated["rating_inputs"] = rating_inputs(policy)
    updated["required_inputs"] = required_inputs(policy)
    updated["optional_inputs"] = optional_inputs(policy)
    updated["rating_trace"] = decision.trace
    updated["totals"] = totals(decision)
    updated["decisions"] = {"overall": decision.status.value,
                            "OD": decision_dict(decision.od), "TP": decision_dict(decision.tp)}
    updated["assessment_status"] = assessment_status(
        decision, bool((result.get("document") or {}).get("ocr_pages_limited")))
    return updated


def rating_inputs(policy: PolicyInput) -> dict[str, Any]:
    """The effective value of every reviewable input and where it came from."""
    out = {}
    for name in FIELDS:
        value = getattr(policy, name)
        out[name] = {"value": str(value) if isinstance(value, Decimal) else value,
                     "source": "operator" if is_overridden(policy, name) else ("document" if value is not None else None)}
    return out
