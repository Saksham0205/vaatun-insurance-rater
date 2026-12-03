"""Reliance General two-wheeler rate-card adapter.

Source: Reliance Broking Premier  FEB 26 Grid.xlsx (same workbook as the 4W adapter)

  - "TW SCOOTER GRID" (title "Two Wheeler Grid- Jan-26"): one row per state group
    (column B) with payout rates in percentage points (57.5 = 57.5%) for
    Fresh (1+5) (C), Fresh (5+5) (D), Comp (E), SA OD (F) and STP (G).
  - "RTO List": RTO code (column B) -> Region_City (column C). The grid rows are
    states, except "Mumbai,Pune", so the RTO's state prefix picks the row and the
    Region_City only separates Mumbai/Pune from the rest of Maharashtra.

Terms printed beside the grid (column K) and how they are applied:
  - K2  Fresh (1+5 & 5+5), EV makes: flat 25% payout.
  - K3  Fresh (1+5 & 5+5), Yamaha & HMC (Honda): grid minus 2.5 percentage points.
  - K4  Fresh (1+5 & 5+5), RTO regions Kolhapur, Mysore, Mangalore, West Bengal
        (excluding Kolkata): flat 20% payout.
  - K5  "Grid Not applicable for Bike Comp (1+1 / 1+5 / 5+5) & STP": motorcycles
        are unsupported for those products. Motorcycle SA OD is not excluded, so
        it is rated from the SA OD column (disclosed as an assumption).
  - K6  Fresh business is paid 50% in the first year and 50% in the second;
        the full rate is reported and the split is disclosed.
When more than one of K2-K4 applies the terms do not say which wins, so the
decision is left ambiguous rather than picking one.

The sheet names no premium basis. One rate per policy is applied to the OD
premium and to the TP premium (SA OD: OD only; STP: TP only), as for Go Digit's
1+1 grid, and that is disclosed on the decision.
"""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import openpyxl

from ..models import Component, ComponentDecision, DecisionStatus, PolicyInput, SourceRef
from .reliance import RELIANCE_FILENAME, _sha256

RELIANCE_TW_CARD_VERSION = "February 2026 file (Two Wheeler Grid Jan-26)"
GRID_SHEET = "TW SCOOTER GRID"
RTO_SHEET = "RTO List"
# product -> (0-based column index, column letter)
_COLUMNS = {"TW 1+5": (2, "C"), "TW 5+5": (3, "D"), "TW 1+1": (4, "E"), "TW SAOD": (5, "F"), "TW SATP": (6, "G")}
FRESH = ("TW 1+5", "TW 5+5")

# RTO state prefix -> grid row (column B). Prefixes Reliance's own RTO List groups
# with a state (AN with Tamil Nadu, LD with Kerala) follow that list.
_STATE_ROWS = {
    "MH": "MH,GA", "GA": "MH,GA",
    "GJ": "GJ", "DD": "GJ", "DN": "GJ",
    "MP": "MP",
    "TN": "TN", "AN": "TN",
    "KA": "KA",
    "AP": "AP,TS", "TS": "AP,TS", "TG": "AP,TS",
    "KL": "KL", "LD": "KL",
    "DL": "DL,PB,HP & JK", "PB": "DL,PB,HP & JK", "HP": "DL,PB,HP & JK", "JK": "DL,PB,HP & JK",
    "LA": "DL,PB,HP & JK",
    "UP": "UP & UK", "UK": "UP & UK", "UA": "UP & UK",
    "RJ": "RJ,HR", "HR": "RJ,HR",
    "BR": "BH,JH,WB", "JH": "BH,JH,WB", "WB": "BH,JH,WB",
    "OD": "OD & CG", "OR": "OD & CG", "CG": "OD & CG",
    "AS": "NE", "AR": "NE", "ML": "NE", "MN": "NE", "MZ": "NE", "NL": "NE", "SK": "NE", "TR": "NE",
}
# State or city names accepted from the "State / city" input when no RTO code is known.
_GEOGRAPHY = {
    "mumbai": "Mumbai,Pune", "pune": "Mumbai,Pune", "goa": "MH,GA",
    "gujarat": "GJ", "gujrat": "GJ", "madhyapradesh": "MP", "tamilnadu": "TN", "karnataka": "KA",
    "andhrapradesh": "AP,TS", "telangana": "AP,TS", "kerala": "KL", "delhi": "DL,PB,HP & JK",
    "punjab": "DL,PB,HP & JK", "himachalpradesh": "DL,PB,HP & JK", "jammuandkashmir": "DL,PB,HP & JK",
    "jammukashmir": "DL,PB,HP & JK", "uttarpradesh": "UP & UK", "uttarakhand": "UP & UK",
    "rajasthan": "RJ,HR", "haryana": "RJ,HR", "bihar": "BH,JH,WB", "jharkhand": "BH,JH,WB",
    "odisha": "OD & CG", "orissa": "OD & CG", "chhattisgarh": "OD & CG",
    "assam": "NE", "northeast": "NE", "meghalaya": "NE", "manipur": "NE", "mizoram": "NE",
    "nagaland": "NE", "sikkim": "NE", "tripura": "NE", "arunachalpradesh": "NE",
}
# States whose fresh-business rate depends on the RTO region (term K4), so the
# state alone is not enough for 1+5 / 5+5.
_K4_STATES = {"MH", "KA", "WB"}
_K4_CITIES = {"kolhapur", "mysore", "mangalore"}

ASSUMPTION_BASIS = ("Assumption: the two-wheeler grid prints one rate per policy and names no premium basis, so "
                    "it is applied to the OD premium and to the TP premium (together, the net premium). Confirm "
                    "with Vaatun.")
ASSUMPTION_BIKE_SAOD = ("Assumption: the grid is titled for scooters, and its terms (K5) exclude only bike Comp "
                        "and STP, so a motorcycle SA OD policy is rated from the SA OD column.")
NOTE_FRESH_SPLIT = ("Note (K6): fresh two-wheeler business is paid 50% in the first year and 50% in the second; "
                    "the rate shown is the full rate.")


def _pct(value: Decimal) -> Decimal:
    """A percentage without trailing zeros or exponent form (50, 57.5)."""
    value = value.quantize(Decimal("0.01"))
    return value.to_integral_value() if value == value.to_integral_value() else value.normalize()


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


class RelianceTwoWheelerAdapter:
    """Reliance General two-wheeler adapter ("TW SCOOTER GRID")."""
    insurer_key = "reliance-indusind"
    card_version = RELIANCE_TW_CARD_VERSION

    def __init__(self, rate_card_root: str | Path):
        self._path = Path(rate_card_root) / "reliance-indusind" / "feb-2026" / RELIANCE_FILENAME

    def rate(self, policy: PolicyInput, product: str) -> tuple[ComponentDecision, ComponentDecision]:
        od_applicable = product != "TW SATP"
        tp_applicable = product != "TW SAOD"
        od = ComponentDecision(Component.OD, DecisionStatus.AMBIGUOUS if od_applicable
                               else DecisionStatus.NOT_APPLICABLE, od_applicable)
        tp = ComponentDecision(Component.TP, DecisionStatus.AMBIGUOUS if tp_applicable
                               else DecisionStatus.NOT_APPLICABLE, tp_applicable)
        applicable = [c for c in (od, tp) if c.applicable]

        def fail(message: str, status: DecisionStatus = DecisionStatus.AMBIGUOUS):
            for component in applicable:
                component.status = status
                component.issues.append(message)
            return od, tp

        if product not in _COLUMNS:
            return fail(f"Reliance {GRID_SHEET} has no column for {product}.", DecisionStatus.UNSUPPORTED)
        if not self._path.exists():
            return fail(f"Reliance source file missing: {RELIANCE_FILENAME}")

        body = (policy.body_type or "").casefold()
        if body not in {"scooter", "motorcycle"}:
            if body:
                return fail(f"Reliance {GRID_SHEET} covers scooters (and motorcycle SA OD); it has no rate for "
                            f"a {policy.body_type}.", DecisionStatus.UNSUPPORTED)
            return fail("Body type (scooter or motorcycle) is required for the Reliance two-wheeler grid.")
        file_sha = _sha256(self._path)
        terms = lambda cell: SourceRef(RELIANCE_FILENAME, file_sha, sheet=GRID_SHEET, cell=cell, role="terms")
        if body == "motorcycle" and product != "TW SAOD":
            for component in applicable:
                component.evidence = [terms("K5")]
            return fail(f"Reliance {GRID_SHEET}!K5: the grid is not applicable for bike Comp (1+1 / 1+5 / 5+5) "
                        "and STP, so a motorcycle on this product has no Reliance two-wheeler rate.",
                        DecisionStatus.UNSUPPORTED)

        rto = (policy.rto_code or "").upper().replace(" ", "").replace("-", "")
        col, col_letter = _COLUMNS[product]
        wb = openpyxl.load_workbook(self._path, data_only=True, read_only=True)
        try:
            city, rto_row = None, None
            if rto:
                for row_idx, row in enumerate(wb[RTO_SHEET].iter_rows(min_row=2, values_only=True), start=2):
                    if row[1] is not None and _norm(row[1]) == _norm(rto):
                        city, rto_row = str(row[2] or "").strip(), row_idx
                        break
            grid = [(row_idx, str(row[1] or "").strip(), row[col])
                    for row_idx, row in enumerate(wb[GRID_SHEET].iter_rows(min_row=3, max_row=40,
                                                                          values_only=True), start=3)
                    if row[1] is not None]
        finally:
            wb.close()

        evidence: list[SourceRef] = []
        state = rto[:2] if rto else None
        if rto and rto_row is None:
            return fail(f"Reliance {RTO_SHEET}: no row for RTO code '{rto}'.")
        if rto_row is not None:
            evidence.append(SourceRef(RELIANCE_FILENAME, file_sha, sheet=RTO_SHEET, cell=f"C{rto_row}",
                                      role="rto_mapping"))
            if state == "MH" and _norm(city) in {"mumbai", "pune"}:
                grid_row = "Mumbai,Pune"
            else:
                grid_row = _STATE_ROWS.get(state)
            if grid_row is None:
                return fail(f"Reliance {GRID_SHEET}: RTO '{rto}' ({city}) is in no state group of the grid.")
        else:
            geo = _norm(policy.geography)
            grid_row = _GEOGRAPHY.get(geo)
            if not geo:
                return fail("RTO code (e.g. MH12) or state is required for the Reliance two-wheeler grid.")
            if geo in {"maharashtra", "mh"}:
                return fail("Reliance two-wheeler grid splits Maharashtra into Mumbai/Pune and the rest of MH; "
                            "enter the RTO code.")
            if grid_row is None:
                return fail(f"Reliance {GRID_SHEET}: '{policy.geography}' is not a state group of the grid; "
                            "enter the RTO code.")
            if product in FRESH and grid_row in {"KA", "BH,JH,WB"}:
                return fail("Reliance fresh two-wheeler rates in Karnataka and West Bengal depend on the RTO "
                            "region (term K4); enter the RTO code.")

        matched = [r for r in grid if _norm(r[1]) == _norm(grid_row)]
        conditions = {"rto": rto or None, "region_city": city, "state_group": grid_row, "product": product,
                      "body_type": policy.body_type}
        for component in applicable:
            component.selected_conditions = dict(conditions)
            component.evidence = list(evidence)
        if len(matched) != 1:
            return fail(f"Reliance {GRID_SHEET}: {len(matched)} rows found for state group {grid_row!r}.")
        row_idx, _, raw = matched[0]
        cell = f"{col_letter}{row_idx}"
        cell_ref = SourceRef(RELIANCE_FILENAME, file_sha, sheet=GRID_SHEET, cell=cell, role="rate_cell")
        for component in applicable:
            component.evidence.append(cell_ref)
        if raw is None or raw == "":
            return fail(f"Reliance {GRID_SHEET}!{cell} is empty. Missing is not zero.")
        try:
            grid_rate = Decimal(str(raw))
        except Exception:
            return fail(f"Reliance {GRID_SHEET}!{cell} is not a number ({raw!r}).")

        rate, notes = grid_rate, []
        if product in FRESH:
            rules = []
            if (policy.fuel or "").casefold() in {"electric", "ev"}:
                rules.append(("K2", Decimal("25"), "EV make: flat 25%"))
            make = _norm(policy.make)
            if "yamaha" in make or "honda" in make:
                rules.append(("K3", grid_rate - Decimal("2.5"), "Yamaha / Honda: grid minus 2.5 points"))
            if state in _K4_STATES and (_norm(city) in _K4_CITIES or (state == "WB" and _norm(city) != "kolkata")):
                rules.append(("K4", Decimal("20"), f"RTO region {city or state}: flat 20%"))
            if not make and not rules:
                return fail("Vehicle make is required for Reliance fresh two-wheeler business: Yamaha and Honda "
                            "are paid 2.5 points below the grid (term K3).")
            for component in applicable:
                component.evidence.extend(terms(ref) for ref, _, _ in rules)
            if len(rules) > 1:
                return fail("Reliance fresh two-wheeler terms " + " and ".join(r[0] for r in rules) + " both apply ("
                            + "; ".join(r[2] for r in rules) + ") and the card does not say which wins.")
            if rules and grid_rate == 0:
                return fail(f"Reliance {GRID_SHEET}!{cell} prints 0 for {grid_row}, but term {rules[0][0]} "
                            f"({rules[0][2]}) would pay a rate; the card does not say which wins.")
            if rules:
                rate = rules[0][1]
                notes.append(f"Term {rules[0][0]} applied: {rules[0][2]} (grid {grid_rate}%).")
            notes.append(NOTE_FRESH_SPLIT)
            for component in applicable:
                component.evidence.append(terms("K6"))
        if body == "motorcycle":
            notes.append(ASSUMPTION_BIKE_SAOD)
        if product != "TW SAOD" and product != "TW SATP":
            notes.append(ASSUMPTION_BASIS)
        if rate == 0:
            notes.append(f"The source cell {cell} prints 0: no payout for {grid_row}.")

        for component, premium, basis in ((od, policy.od_premium, "OD premium"),
                                          (tp, policy.tp_premium, "TP premium")):
            if not component.applicable:
                continue
            component.status = DecisionStatus.RESOLVED
            component.rate_percent = _pct(rate)
            component.rate_basis = basis
            component.issues.extend(notes)
            if premium is not None:
                component.premium_basis = premium
                component.commission_amount = (premium * rate / Decimal(100)).quantize(Decimal("0.01"))
                component.calculation = f"{basis} {premium} × {component.rate_percent}% = {component.commission_amount}"
        return od, tp
