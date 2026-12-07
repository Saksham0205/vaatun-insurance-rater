"""The review form asks only for what the policy's own grid selects on."""
from decimal import Decimal

from app.rating_engine import rate_policy
from app.rating_engine.models import PolicyInput
from app.rating_engine.review import required_inputs

TW_ONLY = {"body_type", "territory"}


def car(insurer, policy_type, **kw):
    return PolicyInput(insurer=insurer, policy_type=policy_type, cover=policy_type,
                       vehicle_class="Private car", **kw)


def test_private_car_policies_never_ask_for_two_wheeler_inputs():
    for insurer in ("HDFC ERGO", "Reliance General", "Go Digit", "Tata AIG"):
        for product in ("Private Car Package Policy", "Standalone TP Liability Only", "Standalone Own Damage SAOD"):
            needed = required_inputs(car(insurer, product))
            assert not TW_ONLY & set(needed), (insurer, product, needed)
            assert "vehicle_class" not in needed


def test_tp_only_and_od_only_products_skip_the_other_premium():
    satp = required_inputs(car("Go Digit", "Standalone TP"))
    assert "tp_premium" in satp and "od_premium" not in satp
    saod = required_inputs(car("Reliance General", "SAOD"))
    assert "od_premium" in saod and "tp_premium" not in saod and "fuel" not in saod


def test_two_wheeler_lists_body_type_and_motorcycle_needs_cc_and_make():
    scooter = PolicyInput(insurer="Go Digit", vehicle_class="Two-wheeler", policy_type="TW 1+1", body_type="Scooter")
    assert required_inputs(scooter) == ["rto_code", "body_type", "od_premium", "tp_premium"]
    bike = PolicyInput(insurer="Go Digit", vehicle_class="Two-wheeler", policy_type="TW SATP", body_type="Motorcycle")
    assert required_inputs(bike) == ["rto_code", "body_type", "engine_cc", "make", "tp_premium"]


def test_unclassified_policy_asks_for_class_and_type_only():
    assert required_inputs(PolicyInput(insurer="Go Digit")) == ["vehicle_class", "policy_type"]
    assert required_inputs(PolicyInput(insurer="Unknown Insurer")) == []


def test_reliance_satp_rates_without_fuel():
    policy = car("Reliance General", "Standalone TP", geography="Uttar Pradesh", rto="UTTAR PRADESH -Noida",
                 tp_premium=Decimal("2519"))
    decision = rate_policy(policy)
    assert not any("Fuel" in issue for issue in decision.tp.issues), decision.tp.issues


def test_show_all_never_offers_another_insurers_fields():
    from pathlib import Path

    from app.rating_engine.document_pipeline import document_to_decision
    from app.rating_engine.review import optional_inputs

    samples = Path(__file__).resolve().parents[2] / "sample-policies"
    foreign = {
        "hdfc": {"territory", "vehicle_segment", "body_type", "rto_code"},
        "reliance": {"territory", "vehicle_segment", "zone", "body_type"},
        "go-digit": {"territory", "vehicle_segment", "zone", "body_type"},
        "tata-aig": {"zone", "body_type"},
    }
    for name, banned in foreign.items():
        pdf = next(samples.glob(f"pvt-car-*{name}*.pdf"))
        shown = set(optional_inputs(document_to_decision(pdf).policy_input))
        assert not shown & banned, (pdf.name, shown & banned)
    hdfc = document_to_decision(next(samples.glob("pvt-car-*hdfc*.pdf"))).policy_input
    assert "zone" in optional_inputs(hdfc)
