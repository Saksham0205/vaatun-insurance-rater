"""Two-wheeler grids for Reliance ("TW SCOOTER GRID") and Tata AIG ("TW"), against the real rate cards."""
from decimal import Decimal
from pathlib import Path

import pytest

from app.rating_engine import review
from app.rating_engine.engine import rate_policy
from app.rating_engine.models import PolicyInput

CARDS = Path(__file__).resolve().parents[1] / "rate_cards"
RELIANCE = "Reliance General Insurance Company Limited"
TATA = "TATA AIG General Insurance Company Limited"


def _tw(insurer: str, **overrides) -> PolicyInput:
    values = dict(insurer=insurer, vehicle_class="Two-wheeler", body_type="Scooter", fuel="Petrol", make="TVS",
                  rto_code="UP78", policy_type="TW 1+1", business_type="Renewal",
                  od_premium=Decimal("1000"), tp_premium=Decimal("714"))
    values.update(overrides)
    return PolicyInput(**values)


def _cells(component) -> set[tuple[str, str]]:
    return {(ref.sheet, ref.cell) for ref in component.evidence}


# ---------------------------------------------------------------- Reliance --

def test_reliance_scooter_1_plus_1_uses_state_row_comp_column():
    decision = rate_policy(_tw(RELIANCE), CARDS)
    assert decision.status.value == "resolved"
    assert decision.od.rate_percent == decision.tp.rate_percent == Decimal("57.5")
    assert decision.od.commission_amount == Decimal("575.00")
    assert decision.tp.commission_amount == Decimal("410.55")
    assert decision.od.selected_conditions["state_group"] == "UP & UK"
    assert ("TW SCOOTER GRID", "E12") in _cells(decision.od)
    assert any("Assumption" in issue for issue in decision.od.issues)


def test_reliance_mumbai_rto_uses_mumbai_pune_row_and_honda_fresh_discount():
    decision = rate_policy(_tw(RELIANCE, rto_code="MH01", make="Honda", policy_type="TW 1+5"), CARDS)
    assert decision.od.selected_conditions["state_group"] == "Mumbai,Pune"
    assert decision.od.rate_percent == Decimal("55")          # C3 57.5 - 2.5 (K3)
    assert {("TW SCOOTER GRID", "C3"), ("TW SCOOTER GRID", "K3"), ("TW SCOOTER GRID", "K6")} <= _cells(decision.od)


@pytest.mark.parametrize("rto,expected", [("MH09", "20"), ("WB30", "20"), ("WB01", "45")])
def test_reliance_fresh_k4_regions_pay_flat_20_but_kolkata_does_not(rto, expected):
    decision = rate_policy(_tw(RELIANCE, rto_code=rto, policy_type="TW 1+5"), CARDS)
    assert decision.status.value == "resolved"
    assert decision.od.rate_percent == Decimal(expected)


def test_reliance_conflicting_fresh_terms_are_not_resolved():
    decision = rate_policy(_tw(RELIANCE, rto_code="MH09", fuel="Electric", policy_type="TW 1+5"), CARDS)
    assert decision.status.value == "ambiguous"
    assert decision.od.rate_percent is None


def test_reliance_motorcycle_comp_is_excluded_by_k5():
    decision = rate_policy(_tw(RELIANCE, body_type="Motorcycle"), CARDS)
    assert decision.status.value == "unsupported"
    assert ("TW SCOOTER GRID", "K5") in _cells(decision.od)


def test_reliance_motorcycle_saod_is_rated_with_disclosed_assumption():
    decision = rate_policy(_tw(RELIANCE, body_type="Motorcycle", rto_code="MH12", policy_type="TW SAOD"), CARDS)
    assert decision.status.value == "resolved" and not decision.tp.applicable
    assert decision.od.rate_percent == Decimal("52.5")
    assert any("motorcycle SA OD" in issue for issue in decision.od.issues)


def test_reliance_maharashtra_without_rto_is_not_guessed():
    decision = rate_policy(_tw(RELIANCE, rto_code=None, geography="Maharashtra"), CARDS)
    assert decision.status.value == "ambiguous"


# ---------------------------------------------------------------- Tata AIG --

def test_tata_scooter_renewal_1_plus_1_reads_territory_column():
    decision = rate_policy(_tw(TATA, territory="UP1"), CARDS)
    assert decision.status.value == "resolved"
    assert decision.od.rate_percent == decision.tp.rate_percent == Decimal("45")
    assert ("TW", "BL16") in _cells(decision.od)
    assert ("General Guidelines", "C8") in _cells(decision.od)


def test_tata_motorcycle_rollover_saod_from_geography():
    decision = rate_policy(_tw(TATA, geography="Delhi", body_type="Motorcycle", business_type="Rollover",
                               policy_type="TW SAOD"), CARDS)
    assert decision.od.rate_percent == Decimal("22.5") and not decision.tp.applicable
    assert ("TW", "Q24") in _cells(decision.od)


def test_tata_1_plus_5_is_brand_new_whatever_the_business_type():
    decision = rate_policy(_tw(TATA, territory="KA3", body_type="Moped", policy_type="TW 1+5",
                               business_type=None), CARDS)
    assert decision.od.selected_conditions["business_type"] == "Brand New"
    assert ("TW", "AC8") in _cells(decision.od)


def test_tata_brand_new_motorcycle_satp_row():
    decision = rate_policy(_tw(TATA, territory="UP1", body_type="Motorcycle", policy_type="TW SATP",
                               business_type="New"), CARDS)
    assert decision.tp.rate_percent == Decimal("34.5")
    assert ("TW", "BL7") in _cells(decision.tp)


def test_tata_territory_is_required_and_not_guessed_from_rto():
    assert rate_policy(_tw(TATA), CARDS).status.value == "ambiguous"


def test_tata_pvtcar_spelling_of_a_territory_finds_the_tw_column():
    decision = rate_policy(_tw(TATA, territory="ANDHRA PRADESH"), CARDS)
    assert decision.status.value == "resolved"


def test_tata_new_1_plus_1_is_refused():
    assert rate_policy(_tw(TATA, territory="UP1", business_type="New"), CARDS).status.value == "ambiguous"


def test_review_offers_tw_territories_and_moped():
    choices = review.FIELDS["territory"][2]
    assert {"UP4", "KA3", "ROE1"} <= set(choices) and "UP1" in choices
    assert "Moped" in review.FIELDS["body_type"][2]
