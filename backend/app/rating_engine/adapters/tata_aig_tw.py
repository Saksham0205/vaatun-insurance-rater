"""Tata AIG two-wheeler rate-card adapter.

Source: Tata AIG Standard Grid_Communication_Mar'26_F_v2_0212.xlsx, sheet "TW"
("Standard Grid for TW LOB to be applicable from 1st Nov'25 policies").

Sheet structure (header on row 5):
  - B Segment (Motor Cycle / Scooter / Moped), C business type (Brand New /
    Renewal / Rollover), D type (Package / SATP / SAOD / All).
  - E onwards: one column per Tata AIG territory (AHMEDABAD, UP1, ROM2 ...),
    rates in decimal form (0.34 = 34%). The territory columns differ from the
    Pvtcar sheet's, so they are read from the header row, not shared.
  - Row 29 carries rates with no segment/business/type labels and is ignored.

Product mapping:
  - TW 1+5 / TW 5+5 are brand-new policies: Motor Cycle "Brand New / Package",
    Scooter and Moped "Brand New / All".
  - TW 1+1 is Package, TW SATP is SATP, TW SAOD is SAOD, for Renewal or Rollover
    (a brand-new two-wheeler cannot be sold as 1+1 or SAOD).
  - A brand-new TW SATP uses the Motor Cycle "Brand New / SATP" row, or "All"
    for scooters and mopeds.

Premium basis: General Guidelines item 5, "Payout% for TW to be applied on New
(1+5 premium) + Old (1+1 premium)", i.e. on the whole policy premium. The rate is
applied to the OD premium and the TP premium (SAOD: OD only, SATP: TP only).

Territory: the workbook has no RTO-to-territory table (guideline 7 only says the
policy's RTO is used), so the territory must be a column name, from the
reviewer's choice or an exact state/city match.

GWP-based incremental COA is not calculable from a single policy, as for 4W.
"""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import openpyxl

from ..models import Component, ComponentDecision, DecisionStatus, PolicyInput, SourceRef
from .tata_aig import TATA_CARD_VERSION, TATA_FILENAME, _sha256

TW_SHEET = "TW"
_GUIDELINES = "General Guidelines"
_HEADER_ROW = 5
_FIRST_TERRITORY_COL = 4      # 0-based: column E
_SEGMENTS = {"motorcycle": "Motor Cycle", "scooter": "Scooter", "moped": "Moped"}
# Spellings of a place that differ from the TW header's.
_ALIASES = {
    "andhrapradesh": "andrapradesh", "ap": "andrapradesh", "telangana": "telengana",
    "bengaluru": "bangalore", "bhubaneswar": "bhubaneshwar", "kochi": "cochin",
    "vijayawada": "vijaywada", "visakhapatnam": "vishakapatnam", "vizag": "vishakapatnam",
    "hp": "himachalpradesh", "uk": "uttarakhand", "andamanandnicobar": "andaman",
}

NOTE_GWP = ("Note: GWP-based incremental COA requires portfolio-level GWP data not available from a single "
            "policy. Base commission only is calculated.")
NOTE_BASIS = ("General Guidelines item 5: the TW payout % applies to the whole premium (new: 1+5 premium, "
              "old: 1+1 premium), so it is applied to the OD premium and to the TP premium.")


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


def _pct(value: Decimal) -> Decimal:
    value = value.quantize(Decimal("0.01"))
    return value.to_integral_value() if value == value.to_integral_value() else value.normalize()


def _col_letter(index: int) -> str:
    """0-based column index -> Excel letters."""
    letters, n = "", index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def tw_territories(rate_card_root: str | Path) -> list[str]:
    """Territory column names of the TW sheet (for the review form)."""
    path = Path(rate_card_root) / "tata-aig" / "march-2026" / TATA_FILENAME
    if not path.exists():
        return []
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        header = next(wb[TW_SHEET].iter_rows(min_row=_HEADER_ROW, max_row=_HEADER_ROW, values_only=True))
    finally:
        wb.close()
    return [str(v).strip() for v in header[_FIRST_TERRITORY_COL:] if v not in (None, "")]


class TataAIGTwoWheelerAdapter:
    """Tata AIG two-wheeler adapter (sheet "TW")."""
    insurer_key = "tata-aig"
    card_version = TATA_CARD_VERSION

    def __init__(self, rate_card_root: str | Path):
        self._path = Path(rate_card_root) / "tata-aig" / "march-2026" / TATA_FILENAME

    def _row_key(self, policy: PolicyInput, product: str) -> tuple[tuple[str, str, str] | None, list[str]]:
        segment = _SEGMENTS.get((policy.body_type or "").casefold())
        if not segment:
            return None, ["Body type (scooter, motorcycle or moped) is required for the Tata AIG two-wheeler grid."]
        if product in ("TW 1+5", "TW 5+5"):
            return (segment, "Brand New", "Package" if segment == "Motor Cycle" else "All"), []
        business = (policy.business_type or "").casefold()
        if "rollover" in business:
            business = "Rollover"
        elif "renewal" in business:
            business = "Renewal"
        elif "new" in business:
            business = "Brand New"
        else:
            return None, ["Business type (renewal or rollover) is required for the Tata AIG two-wheeler grid; "
                          "it will not be defaulted."]
        kind = {"TW 1+1": "Package", "TW SATP": "SATP", "TW SAOD": "SAOD"}[product]
        if business == "Brand New":
            if kind != "SATP":
                return None, [f"A brand-new two-wheeler is sold as 1+5 or 5+5, not {product}; check the policy "
                              "type and business type."]
            return (segment, "Brand New", "SATP" if segment == "Motor Cycle" else "All"), []
        return (segment, business, kind), []

    def _territory_index(self, policy: PolicyInput, header: list) -> tuple[int | None, list[str]]:
        columns = {_norm(v): i for i, v in enumerate(header) if i >= _FIRST_TERRITORY_COL and v not in (None, "")}
        if policy.territory:
            key = _norm(policy.territory)
            idx = columns.get(_ALIASES.get(key, key))
            if idx is None:
                return None, [f"Tata AIG: territory '{policy.territory}' is not a column of the TW sheet."]
            return idx, []
        for raw in (policy.rto, policy.geography):
            key = _norm(raw)
            key = _ALIASES.get(key, key)
            if key in columns:
                return columns[key], []
        if not policy.rto and not policy.geography:
            return None, ["Tata AIG territory is required for the two-wheeler grid; choose it in Review rating "
                          "inputs."]
        return None, [f"Tata AIG: '{policy.geography or policy.rto}' is not a TW territory column, and the "
                      "workbook has no RTO-to-territory table. Choose the territory in Review rating inputs."]

    def rate(self, policy: PolicyInput, product: str) -> tuple[ComponentDecision, ComponentDecision]:
        od_applicable = product != "TW SATP"
        tp_applicable = product != "TW SAOD"
        od = ComponentDecision(Component.OD, DecisionStatus.AMBIGUOUS if od_applicable
                               else DecisionStatus.NOT_APPLICABLE, od_applicable)
        tp = ComponentDecision(Component.TP, DecisionStatus.AMBIGUOUS if tp_applicable
                               else DecisionStatus.NOT_APPLICABLE, tp_applicable)
        applicable = [c for c in (od, tp) if c.applicable]

        def fail(*messages: str, status: DecisionStatus = DecisionStatus.AMBIGUOUS):
            for component in applicable:
                component.status = status
                component.issues.extend(messages)
            return od, tp

        if product not in ("TW 1+1", "TW SATP", "TW SAOD", "TW 1+5", "TW 5+5"):
            return fail(f"Tata AIG TW sheet has no row for {product}.", status=DecisionStatus.UNSUPPORTED)
        if not self._path.exists():
            return fail(f"Tata AIG source file missing: {TATA_FILENAME}")
        key, issues = self._row_key(policy, product)
        if issues:
            return fail(*issues)

        wb = openpyxl.load_workbook(self._path, data_only=True, read_only=True)
        try:
            rows = list(wb[TW_SHEET].iter_rows(min_row=_HEADER_ROW, values_only=True))
        finally:
            wb.close()
        header, data = list(rows[0]), rows[1:]
        col, issues = self._territory_index(policy, header)
        if issues:
            return fail(*issues)
        territory = str(header[col]).strip()

        file_sha = _sha256(self._path)
        matched = [(i, row) for i, row in enumerate(data, start=_HEADER_ROW + 1)
                   if tuple(_norm(v) for v in row[1:4]) == tuple(_norm(v) for v in key)]
        conditions = {"segment": key[0], "business_type": key[1], "type": key[2], "territory": territory,
                      "product": product}
        guideline = SourceRef(TATA_FILENAME, file_sha, sheet=_GUIDELINES, cell="C8",
                              role="premium_basis_instruction")
        for component in applicable:
            component.selected_conditions = dict(conditions)
            component.evidence = [guideline]
        if len(matched) != 1:
            return fail(f"Tata AIG TW: {len(matched)} rows match segment {key[0]!r}, business {key[1]!r}, "
                        f"type {key[2]!r}.")
        row_idx, row = matched[0]
        cell = f"{_col_letter(col)}{row_idx}"
        cell_ref = SourceRef(TATA_FILENAME, file_sha, sheet=TW_SHEET, cell=cell, role="rate_cell")
        for component in applicable:
            component.evidence.insert(0, cell_ref)
        raw = row[col] if col < len(row) else None
        if raw is None or raw == "":
            return fail(f"Tata AIG TW!{cell} is empty. Missing is not zero.")
        try:
            rate = _pct(Decimal(str(raw)) * 100)
        except Exception:
            return fail(f"Tata AIG TW!{cell} is not a number ({raw!r}).")

        notes = [NOTE_GWP]
        if od_applicable and tp_applicable:
            notes.insert(0, NOTE_BASIS)
        if rate == 0:
            notes.append(f"The source cell {cell} prints 0: no payout for this segment in {territory}.")
        for component, premium, basis in ((od, policy.od_premium, "OD premium"),
                                          (tp, policy.tp_premium, "TP premium")):
            if not component.applicable:
                continue
            component.status = DecisionStatus.RESOLVED
            component.rate_percent = rate
            component.rate_basis = basis
            component.issues.extend(notes)
            if premium is not None:
                component.premium_basis = premium
                component.commission_amount = (premium * rate / Decimal(100)).quantize(Decimal("0.01"))
                component.calculation = f"{basis} {premium} × {rate}% = {component.commission_amount}"
        return od, tp
