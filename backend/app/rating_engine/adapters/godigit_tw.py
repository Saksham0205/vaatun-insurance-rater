"""Go Digit two-wheeler rate-card adapter.

Source: Large Insurance Brokers Mar'26 - Shared.xlsx (same workbook as the 4W adapter)

  - "2W RTO's": RTO code -> cluster. Column C is the cluster for "2W_1+1 & SATP".
  - "TW 1+1 & SATP": cluster + segment -> CD1 (col D), Max CD2 for 1+1 (col E),
    Max CD2 for SATP (col F).
  - Segments: SC/EV (scooters and electric), motorcycles by engine capacity
    (<= 180 cc, 180-350 cc, > 350 cc) and, within a band, by make
    (Hero/Honda[/TVS], Royal Enfield, Honda/Jawa/Avenger, Others). Some clusters
    print a slightly different segment set, so the segment is matched against the
    rows that exist for the policy's cluster.

As on the 4W sheets, "Max CD2" is read as the payout rate in decimal form
(0.61 = 61%). The 1+1 grid gives one rate for the whole policy; it is applied to
the OD premium and to the TP premium, which is disclosed on the decision.
The workbook's 1+5, 5+5 and SAOD sheets are not implemented yet and are
reported as unsupported rather than approximated.
"""
from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

from ..models import Component, ComponentDecision, DecisionStatus, PolicyInput, SourceRef, plain_decimal
from .godigit import GODIGIT_CARD_VERSION, GODIGIT_FILENAME, _sha256

RTO_SHEET = "2W RTO's"
GRID_SHEET = "TW 1+1 & SATP"
_RTO_CLUSTER_COL = 2          # column C: "2W_1+1 & SATP" cluster
_GRID_COLUMNS = {"TW 1+1": (4, "E"), "TW SATP": (5, "F")}   # Max CD2 columns

ASSUMPTION_MAX_CD2 = ("Assumption: 'Max CD2' is the payout rate (decimal form, e.g. 0.61 = 61%), "
                      "consistent with the CD2 rates on the Go Digit New Business 1+3 sheet.")
ASSUMPTION_ONE_RATE = ("Assumption: the 1+1 grid gives one rate for the whole policy, so it is applied to "
                       "both the OD premium and the TP premium (together, the net premium). Confirm with "
                       "Vaatun whether the payout is on the OD premium only.")


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9<>+]", "", str(text or "").casefold())


def segment_candidates(policy: PolicyInput) -> tuple[list[str], list[str]]:
    """Grid segments for the vehicle, most specific first, or the issues blocking that."""
    body = (policy.body_type or "").casefold()
    fuel = (policy.fuel or "").casefold()
    if body == "moped":
        return [], ["The Go Digit two-wheeler grid has no moped segment (only SC/EV and motorcycles)."]
    if fuel in {"electric", "ev"} or body == "scooter":
        return ["SC/EV"], []
    if body != "motorcycle":
        return [], ["Body type (scooter or motorcycle) is required for the Go Digit two-wheeler segment."]
    cc = policy.engine_cc
    if cc is None:
        return [], ["Engine capacity (cc) is required for the Go Digit two-wheeler motorcycle segment."]
    if cc > 350:
        return ["MC>350"], []
    make = _norm(policy.make)
    if not make:
        return [], ["Vehicle make is required for the Go Digit two-wheeler motorcycle segment."]
    if cc <= 180:
        candidates = []
        if any(name in make for name in ("hero", "honda", "tvs")):
            candidates.append("MC <= 180 Hero/Honda/TVS")
        if any(name in make for name in ("hero", "honda")):
            candidates.append("MC <= 180 Hero/Honda")
        return candidates + ["MC <= 180 Others"], []
    if "royalenfield" in make or make == "re":
        return ["MC_180-350_RE"], []
    if "bajaj" in make and not policy.model:
        return [], ["Model is required for a Bajaj 180-350 cc motorcycle: the grid treats the Avenger separately."]
    if any(name in make for name in ("honda", "jawa")) or ("bajaj" in make and "avenger" in _norm(policy.model)):
        return ["MC_180-350_HONDA/JAWA/Avenger", "MC_180-350_Other than RE", "MC_180-350_Others"], []
    return ["MC_180-350_Other than RE", "MC_180-350_Others"], []


class GoDigitTwoWheelerAdapter:
    """Go Digit two-wheeler adapter ("TW 1+1 & SATP" grid)."""
    insurer_key = "godigit"
    card_version = GODIGIT_CARD_VERSION

    def __init__(self, rate_card_root: str | Path):
        self._path = Path(rate_card_root) / "godigit" / "march-2026" / GODIGIT_FILENAME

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

        if product not in _GRID_COLUMNS:
            return fail(f"Go Digit {product}: the workbook has a sheet for this product, but it is not "
                        "implemented yet, so no rate is given.", DecisionStatus.UNSUPPORTED)
        if not self._path.exists():
            return fail(f"Go Digit source file missing: {GODIGIT_FILENAME}")
        rto = (policy.rto_code or "").upper().replace(" ", "").replace("-", "")
        if not rto:
            return fail("RTO code (e.g. UP78) is required for the Go Digit two-wheeler cluster.")
        segments, issues = segment_candidates(policy)
        if issues:
            for message in issues:
                fail(message)
            return od, tp

        file_sha = _sha256(self._path)
        col, col_letter = _GRID_COLUMNS[product]
        wb = openpyxl.load_workbook(self._path, data_only=True, read_only=True)
        try:
            cluster, rto_row = None, None
            for row_idx, row in enumerate(wb[RTO_SHEET].iter_rows(min_row=3, values_only=True), start=3):
                if row[1] is not None and _norm(row[1]) == _norm(rto):
                    cluster, rto_row = (str(row[_RTO_CLUSTER_COL]).strip() if row[_RTO_CLUSTER_COL] else None), row_idx
                    break
            grid_rows = []
            if cluster:
                for row_idx, row in enumerate(wb[GRID_SHEET].iter_rows(min_row=5, values_only=True), start=5):
                    if row[1] is not None and _norm(row[1]) == _norm(cluster):
                        grid_rows.append((row_idx, str(row[2] or "").strip(), row[col]))
        finally:
            wb.close()

        if rto_row is None:
            return fail(f"Go Digit {RTO_SHEET}: no row for RTO code '{rto}'.")
        rto_ref = SourceRef(GODIGIT_FILENAME, file_sha, sheet=RTO_SHEET, cell=f"C{rto_row}", role="rto_mapping")
        if not cluster:
            return fail(f"Go Digit {RTO_SHEET}: RTO '{rto}' has no 1+1 & SATP cluster (cell C{rto_row} is empty).")
        segment, matched = None, []
        for candidate in segments:
            matched = [r for r in grid_rows if _norm(r[1]) == _norm(candidate)]
            if matched:
                segment = candidate
                break
        conditions = {"rto": rto, "cluster": cluster, "segment": segment or segments[0], "product": product}
        for component in applicable:
            component.selected_conditions = dict(conditions)
            component.evidence = [rto_ref]
        if not matched:
            return fail(f"Go Digit {GRID_SHEET}: no row for cluster {cluster!r} and segment "
                        f"{' / '.join(segments)!r}.")
        if len(matched) > 1:
            return fail(f"Go Digit {GRID_SHEET}: {len(matched)} rows match cluster {cluster!r}, "
                        f"segment {segment!r}.")
        row_idx, _, raw = matched[0]
        cell_ref = SourceRef(GODIGIT_FILENAME, file_sha, sheet=GRID_SHEET, cell=f"{col_letter}{row_idx}",
                             role="rate_cell")
        for component in applicable:
            component.evidence.append(cell_ref)
        if raw is None or raw == "":
            return fail(f"Go Digit {GRID_SHEET}!{col_letter}{row_idx} is empty. Missing is not zero.")
        try:
            rate = plain_decimal((Decimal(str(raw)) * 100).quantize(Decimal("0.01")))
        except Exception:
            return fail(f"Go Digit {GRID_SHEET}!{col_letter}{row_idx} is not a number ({raw!r}).")

        for component, premium, basis in ((od, policy.od_premium, "OD premium"),
                                          (tp, policy.tp_premium, "TP premium")):
            if not component.applicable:
                continue
            component.status = DecisionStatus.RESOLVED
            component.rate_percent = rate
            component.rate_basis = basis
            component.issues.append(ASSUMPTION_MAX_CD2)
            if product == "TW 1+1":
                component.issues.append(ASSUMPTION_ONE_RATE)
            if rate == 0:
                component.issues.append(f"The source cell {col_letter}{row_idx} prints 0: no payout for this segment.")
            if premium is not None:
                component.premium_basis = premium
                component.commission_amount = (premium * rate / Decimal(100)).quantize(Decimal("0.01"))
                component.calculation = f"{basis} {premium} × {rate}% = {component.commission_amount}"
        return od, tp
