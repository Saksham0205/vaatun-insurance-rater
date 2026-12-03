"""Two-wheeler support: text-layer layout extraction, classification and the Go Digit TW grid."""
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from app.rating_engine import review
from app.rating_engine.adapters.godigit_tw import segment_candidates
from app.rating_engine.classification import classify_policy
from app.rating_engine.document_pipeline import document_to_decision
from app.rating_engine.engine import rate_policy
from app.rating_engine.models import PolicyInput, SourceRef

CARDS = Path(__file__).resolve().parents[1] / "rate_cards"
DOC = SourceRef("policy.pdf", "a" * 64, page=1, role="policy_fact")


def _scooter(**overrides) -> PolicyInput:
    values = dict(insurer="Go Digit General Insurance Ltd.", policy_type="Two-Wheeler", cover="Two-Wheeler",
                  vehicle_class="Two-wheeler", body_type="Scooter", fuel="Petrol", engine_cc=109,
                  make="Honda", model="ACTIVA/SCV 110", rto_code="UP78", od_tenure_years=1, tp_tenure_years=1,
                  od_premium=Decimal("101.20"), tp_premium=Decimal("1014.00"))
    values.update(overrides)
    return PolicyInput(**values, source_evidence={key: [DOC] for key in values})


# ------------------------------------------------------------- rate card --

def test_scooter_1_plus_1_in_up78_uses_up_uk_good2_sc_ev_max_cd2():
    decision = rate_policy(_scooter(), CARDS)
    assert decision.status.value == "resolved"
    for component, premium, amount in ((decision.od, "101.20", "61.73"), (decision.tp, "1014.00", "618.54")):
        assert component.rate_percent == Decimal("61")
        assert component.premium_basis == Decimal(premium)
        assert component.commission_amount == Decimal(amount)
        assert component.selected_conditions["cluster"] == "UP+UK_Good2"
        assert component.selected_conditions["segment"] == "SC/EV"
        cells = {(ref.sheet, ref.cell) for ref in component.evidence}
        assert ("2W RTO's", "C1436") in cells and ("TW 1+1 & SATP", "E329") in cells
        assert any("Assumption" in issue and "1+1" in issue for issue in component.issues)


def test_two_wheeler_satp_uses_the_satp_column_and_has_no_od():
    decision = rate_policy(_scooter(od_tenure_years=None, policy_type="TW SATP"), CARDS)
    assert not decision.od.applicable and decision.od.status.value == "not_applicable"
    assert decision.tp.rate_percent == Decimal("63")
    assert any(ref.cell == "F329" for ref in decision.tp.evidence)


@pytest.mark.parametrize("make,model,cc,expected", [
    ("Honda", "Shine", 125, "MC <= 180 Hero/Honda"),
    ("Bajaj", "Pulsar", 150, "MC <= 180 Others"),
    ("Royal Enfield", "Classic", 349, "MC_180-350_RE"),
    ("Bajaj", "Avenger 220", 220, "MC_180-350_HONDA/JAWA/Avenger"),
    ("Yamaha", "R15", 250, "MC_180-350_Others"),
    ("KTM", "390 Duke", 373, "MC>350"),
])
def test_motorcycle_segment_follows_engine_band_and_make(make, model, cc, expected):
    policy = _scooter(body_type="Motorcycle", make=make, model=model, engine_cc=cc)
    decision = rate_policy(policy, CARDS)
    assert decision.od.selected_conditions["segment"] == expected


def test_cluster_specific_segment_names_are_matched():
    # DL_Delhi prints "MC_180-350_Other than RE" instead of separate Honda/Jawa and Others rows.
    policy = _scooter(body_type="Motorcycle", make="Honda", model="CB350", engine_cc=348, rto_code="DL01")
    decision = rate_policy(policy, CARDS)
    assert decision.od.selected_conditions["cluster"] == "DL_Delhi"
    assert decision.od.selected_conditions["segment"] == "MC_180-350_Other than RE"
    assert decision.od.rate_percent == Decimal("32.5")
    assert any(ref.cell == "E82" for ref in decision.od.evidence)


def test_motorcycle_without_engine_capacity_is_not_guessed():
    segments, issues = segment_candidates(_scooter(body_type="Motorcycle", engine_cc=None))
    assert segments == [] and "Engine capacity" in issues[0]


# -------------------------------------------------------- classification --

def test_one_cover_period_alone_does_not_assume_satp_or_saod():
    product, issues = classify_policy(_scooter(od_tenure_years=None))
    assert product is None and "missing" in issues[0]
    assert rate_policy(_scooter(od_tenure_years=None), CARDS).status.value == "ambiguous"


def test_car_grid_can_never_rate_a_two_wheeler():
    decision = rate_policy(_scooter(policy_type="Package", cover="Package"), CARDS)
    assert decision.status.value == "unsupported"
    assert decision.od.rate_percent is None and decision.tp.rate_percent is None


def test_two_wheeler_product_is_refused_for_a_private_car():
    decision = rate_policy(_scooter(vehicle_class="Private car", policy_type="TW 1+1"), CARDS)
    assert decision.status.value == "unsupported"


def test_two_wheeler_of_an_insurer_without_a_tw_grid_is_unsupported():
    decision = rate_policy(_scooter(insurer="HDFC ERGO General Insurance"), CARDS)
    assert decision.status.value == "unsupported"
    assert "two-wheeler" in decision.issues[0]


def test_reviewer_can_supply_two_wheeler_inputs():
    policy = _scooter(od_tenure_years=None, tp_tenure_years=None, body_type=None)
    result = {"document": {"ocr_pages_limited": False}, "policy_input": review.policy_to_dict(policy)}
    updated = review.rerate(result, {"policy_type": "TW 1+1", "body_type": "motorcycle"}, CARDS)
    assert updated["decisions"]["OD"]["selected_conditions"]["segment"] == "MC <= 180 Hero/Honda"
    assert updated["decisions"]["OD"]["rate_percent"] == "49"
    assert updated["rating_inputs"]["body_type"] == {"value": "Motorcycle", "source": "operator"}


# ------------------------------------------------- text-layer extraction --

def _write_schedule(path: Path) -> None:
    """A text-layer schedule laid out like a Go Digit two-wheeler certificate (synthetic values)."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    put = lambda x, y, text: page.insert_text((x, y), text, fontsize=7)
    put(45, 40, "Go Digit General Insurance Ltd.")
    put(45, 56, "Digit Two-Wheeler Insurance")
    put(299, 124, "Vehicle Registration No.")
    put(400, 124, "UP78AB1234")
    # Period table: one column per cover, From above To.
    put(47, 358, "Period of Policy")
    put(112, 358, "Own Damage Cover and Optional cover(s) if Opted")
    put(311, 358, "Third Party Liability Cover")
    put(443, 358, "PA Owner Driver")
    put(47, 369, "From")
    for x in (120, 311, 443):
        put(x, 367, "04-Nov-2026")
        put(x, 380, "03-Nov-2027")
    put(47, 381, "To")
    # Vehicle details grid; the model label wraps over three lines.
    put(46, 473, "RTO Location")
    put(107, 475, "Kanpur Nagar,UTTAR PRADESH")
    put(213, 473, "Make")
    put(274, 473, "HONDA")
    put(380, 471, "Model/Vehicle")
    put(380, 479, "Variant (Sub-")
    put(380, 487, "Type)")
    put(440, 479, "ACTIVA/SCV 110")
    put(46, 513, "Body Type")
    put(107, 513, "Scooter")
    put(213, 513, "Fuel Type")
    put(274, 513, "Petrol")
    put(380, 497, "Year of")
    put(380, 505, "Regn/Year of")
    put(380, 513, "Mfg.")
    put(440, 512, "2018/--")
    put(213, 524, "Cubic Capacity")
    put(274, 524, "109 CC")
    # Premium table: each amount on its label's row, to the right.
    page2 = doc.new_page(width=595, height=842)
    put2 = lambda x, y, text: page2.insert_text((x, y), text, fontsize=7)
    put2(47, 122, "NCB (50 %)")
    put2(230, 122, "101.20")
    put2(47, 169, "Total OD Premium")
    put2(230, 169, "101.20")
    put2(277, 169, "Total Act Premium")
    put2(510, 169, "1014.00")
    put2(47, 181, "Net Premium")
    put2(277, 181, "1115.20")
    doc.save(path)
    doc.close()


@pytest.mark.no_ocr
def test_text_layer_schedule_is_read_by_position_and_rated(tmp_path):
    pdf = tmp_path / "two-wheeler.pdf"
    _write_schedule(pdf)
    result = document_to_decision(pdf, rate_card_root=CARDS)
    facts, policy = result.facts, result.policy_input
    assert facts.od_premium.value == Decimal("101.2")
    assert facts.tp_premium.value == Decimal("1014")
    assert facts.net_premium.value == Decimal("1115.2")
    assert facts.model.value == "ACTIVA/SCV 110"
    assert facts.registration_year.value == 2018
    assert facts.manufacture_year is None  # printed as "--"
    assert facts.od_period.value == ("2026-11-04", "2027-11-03")
    assert facts.tp_period.value == ("2026-11-04", "2027-11-03")
    assert policy.vehicle_class == "Two-wheeler" and policy.body_type == "Scooter"
    assert (policy.od_tenure_years, policy.tp_tenure_years) == (1, 1)
    assert policy.vehicle_age_years == 8
    decision = result.decision
    assert decision.status.value == "resolved"
    assert decision.od.rate_percent == Decimal("61")
    assert decision.od.commission_amount + decision.tp.commission_amount == Decimal("680.27")
