"""Regressions found by running generated policy schedules (text-layer and scanned) through the pipeline.

Each test pins one real failure: OCR spellings, layout traps, grid wording and
location mapping that previously produced a wrong or missing rate.
"""
from decimal import Decimal

import pymupdf
import pytest

from app.rating_engine import rate_policy
from app.rating_engine.adapters.godigit import _cluster_names
from app.rating_engine.classification import classify_policy
from app.rating_engine.document_pipeline import document_to_decision, result_dict
from app.rating_engine.identification import identify_insurer
from app.rating_engine.insurer_rules import _money, _split_make, p_date, p_registration
from app.rating_engine.models import PolicyInput, SourceRef, plain_decimal
from app.rating_engine.review import required_inputs

REF = SourceRef("policy.pdf", "x", page=1, role="ocr_extracted_policy_fact")


def schedule(tmp_path, name, rows, *, title, insurer, footer=None, page2=None):
    """A one-page schedule: insurer and title on top, a label | value grid below."""
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_text((40, 30), insurer, fontsize=12)
    page.insert_text((40, 70), title, fontsize=12)
    y = 120
    for label, value, label2, value2 in rows:
        page.insert_text((40, y), label, fontsize=9)
        page.insert_text((190, y), value, fontsize=9)
        if label2:
            page.insert_text((310, y), label2, fontsize=9)
            page.insert_text((460, y), value2, fontsize=9)
        y += 18
    if footer:
        page.insert_text((40, 780), footer, fontsize=9)
    if page2:
        pdf.new_page(width=595, height=842).insert_text((40, 100), page2, fontsize=9)
    path = tmp_path / f"{name}.pdf"
    pdf.save(path)
    return path


# ------------------------------------------------------------ number display --

@pytest.mark.parametrize("raw, shown", [("15,200.00", "15200"), ("900.00", "900"), ("601.20", "601.2"),
                                        ("1,315.20", "1315.2"), ("12,904", "12904")])
def test_amounts_never_display_in_scientific_notation(raw, shown):
    assert str(_money(raw)) == shown


def test_rates_are_plain_for_every_insurer():
    assert str(plain_decimal(Decimal("30.00"))) == "30"
    assert str(plain_decimal(Decimal("0.0"))) == "0"
    decision = rate_policy(PolicyInput(insurer="Go Digit", policy_type="Standalone TP", vehicle_class="Private car",
                                       rto_code="DL3C", fuel="Diesel", engine_cc=1800, vehicle_age_years=3,
                                       tp_premium=Decimal("3416")))
    assert str(decision.tp.rate_percent) == "35"


# ------------------------------------------------------------- policy title --

def test_car_saod_title_is_recognised(tmp_path):
    path = schedule(tmp_path, "saod", [("Fuel Type", "Diesel", "Cubic Capacity", "2393"),
                                        ("Net Own Damage Premium (a)", "14,250.00", "", "")],
                    title="PRIVATE CAR STANDALONE OWN DAMAGE POLICY", insurer="HDFC ERGO General Insurance Company Limited")
    result = document_to_decision(path)
    assert classify_policy(result.policy_input)[0] == "SAOD"
    assert result.policy_input.vehicle_class == "Private car"


@pytest.mark.parametrize("footer, page2", [
    ("Insure your scooter with Two Wheeler Insurance - 10% off", None),
    (None, "Protect your bike too! Buy Two Wheeler Insurance online."),
])
def test_two_wheeler_advert_does_not_override_the_car_title(tmp_path, footer, page2):
    path = schedule(tmp_path, "ad", [("Fuel Type", "Petrol", "CC/HP", "1498")], title="Private Car Package Policy",
                    insurer="Reliance General Insurance Company Limited", footer=footer, page2=page2)
    result = document_to_decision(path)
    assert result.policy_input.vehicle_class == "Private car"
    assert classify_policy(result.policy_input)[0] == "Package"


@pytest.mark.parametrize("title, product", [("TwoWheelerPackagePolicy", None),  # OCR without spaces
                                            ("Two Wheeler Standalone Own Damage Policy", "TW SAOD"),
                                            ("Two-Wheeler Liability Only Policy", "TW SATP")])
def test_two_wheeler_titles(tmp_path, title, product):
    path = schedule(tmp_path, "tw", [("Body Type", "Scooter", "Fuel Type", "Petrol")], title=title,
                    insurer="Reliance General Insurance Company Limited")
    result = document_to_decision(path)
    assert result.policy_input.vehicle_class == "Two-wheeler"
    if product:
        assert classify_policy(result.policy_input)[0] == product


def test_scooter_is_never_rated_on_a_car_grid():
    policy = PolicyInput(insurer="Reliance General", policy_type="Private Car Package", body_type="Scooter",
                         geography="Gujarat", fuel="Petrol", od_premium=Decimal("900"))
    product, issues = classify_policy(policy)
    assert product is None and "two-wheeler" in issues[0]
    assert rate_policy(policy).status.value == "ambiguous"


# -------------------------------------------------------------- OCR spellings --

def test_tata_aig_read_as_aig_with_lowercase_l():
    assert identify_insurer("TATAAlGGeneralInsuranceCompanyLimited")[0] == "tata-aig"


@pytest.mark.parametrize("text, iso", [("From25-Mar-202600:00:01", "2026-03-25"),
                                       ("From29Mar,202600:01hrs", "2026-03-29"),
                                       ("Valid From 01/04/2026 (00:00 Hrs)", "2026-04-01"),
                                       ("23-Dec-2025", "2025-12-23")])
def test_dates_glued_to_words_and_times(text, iso):
    assert p_date(text) == iso


@pytest.mark.parametrize("mark, compact", [("DL-3C-AB-1234", "DL3CAB1234"), ("DL 3C AB 1234", "DL3CAB1234"),
                                           ("MH-12-AB-1234", "MH12AB1234"), ("KA 05 AB 1122", "KA05AB1122")])
def test_registration_marks_including_delhi_category_letter(mark, compact):
    assert p_registration(mark) == compact


@pytest.mark.parametrize("text, make", [("MARUTISUZUKI", "Maruti Suzuki"), ("ROYALENFIELD CLASSIC", "Royal Enfield"),
                                        ("MAHINDRA", "Mahindra")])
def test_makes_read_without_spaces(text, make):
    assert _split_make(text)[0] == make


def test_value_is_taken_from_the_labels_own_column(tmp_path):
    # "Year of Manufacture 2019" sits on the same row as "Cubic Capacity 109",
    # a little closer vertically: the cc must still be 109, and make must not be "Model".
    path = schedule(tmp_path, "cols", [("Make", "HONDA", "Model", "ACTIVA 6G"),
                                       ("Cubic Capacity", "109", "Year of Manufacture", "2019")],
                    title="Two-Wheeler Insurance Policy", insurer="Go Digit General Insurance Ltd.")
    facts = document_to_decision(path).facts
    assert facts.engine_cc.value == 109
    assert facts.make.value == "Honda"


# --------------------------------------------------------- Go Digit 4W SATP --

def test_satp_combined_clusters():
    assert _cluster_names("Delhi/NCR") == {"DELHI", "NCR"}
    assert _cluster_names("AP TS_Good1/Good2") == {"AP TS_GOOD1", "AP TS_GOOD2"}
    assert _cluster_names("JH_Bad/JH_Good") == {"JH_BAD", "JH_GOOD"}


@pytest.mark.parametrize("rto, fuel, cc, age, rate, cell", [
    ("UP78", "CNG", 1086, 10, "0", "E289"),       # grid row 'CNG' covers every cc
    ("DL3C", "Petrol", 1197, 4, "32", "E71"),    # 'Delhi/NCR' + 'Petrol 1000-1500'
    ("KL07", "Petrol", 1200, 3, "0", "E162"),    # Kerala: narrower 'Petrol 1000-1500 <10' beats 'Petrol>1000 All'
    ("KL07", "Petrol", 1200, 12, "21", "E163"),
])
def test_satp_segment_wording_and_specificity(rto, fuel, cc, age, rate, cell):
    decision = rate_policy(PolicyInput(insurer="Go Digit", policy_type="Standalone TP", vehicle_class="Private car",
                                       rto_code=rto, fuel=fuel, engine_cc=cc, vehicle_age_years=age,
                                       tp_premium=Decimal("3000")))
    assert decision.tp.status.value == "resolved", decision.tp.issues
    assert str(decision.tp.rate_percent) == rate
    assert cell in [ref.cell for ref in decision.tp.evidence]


# ---------------------------------------------------------- location mapping --

@pytest.mark.parametrize("rto, state, region, rate", [
    ("TIRUNELVELI", "Tamil Nadu", "tamilnadu", "12.5"),           # 'ne' inside the name is not North-East
    ("NELLORE", "Andhra Pradesh", "rest of ka,ts,ap", "15"),
    ("Guwahati", "Assam", "ne , odisha, chhattisgarh", "15"),
    ("KARNATAKA - Bangalore", "Karnataka", "banglore, hyderabad", "22.5"),
])
def test_reliance_region_matches_whole_words(rto, state, region, rate):
    decision = rate_policy(PolicyInput(insurer="Reliance General", policy_type="Package", vehicle_class="Private car",
                                       rto=rto, geography=state, fuel="Petrol", engine_cc=1200,
                                       od_premium=Decimal("5000"), tp_premium=Decimal("3000")))
    assert decision.od.selected_conditions["region"] == region
    assert str(decision.od.rate_percent) == rate


@pytest.mark.parametrize("state, rto, zone", [("West Bengal", "KOLKATA", "Zone 1"), ("Karnataka", "Bangalore", "Zone 1"),
                                              ("Karnataka", "MYSORE", "Zone 2"), ("Gujarat", "SURAT", "Zone 2"),
                                              ("Assam", "NAGAON", "Zone 2"), ("Tamil Nadu", "CHENNAI", "Zone 2")])
def test_hdfc_zone_for_every_listed_state(state, rto, zone):
    evidence = {key: [REF] for key in ("state", "geography", "rto", "fuel", "od_premium")}
    decision = rate_policy(PolicyInput(insurer="HDFC ERGO", policy_type="Package", vehicle_class="Private car",
                                       geography=state, rto=rto, fuel="Petrol", ncb_state="NCB",
                                       od_premium=Decimal("5000"), source_evidence=evidence))
    assert decision.od.status.value == "resolved", decision.od.issues
    assert decision.od.selected_conditions["zone"] == zone


def test_tata_territory_from_printed_rto_text_only_when_unambiguous():
    def territory(rto, state):
        decision = rate_policy(PolicyInput(insurer="Tata AIG", policy_type="Standalone TP", vehicle_class="Private car",
                                           rto=rto, geography=state, fuel="Petrol", business_type="Renewal",
                                           vehicle_segment="Mini", net_premium=Decimal("3000")))
        return decision.tp.selected_conditions.get("territory")
    assert territory("MAHARASHTRA - Pune", "Maharashtra") == "PUNE"
    assert territory("Kanpur Nagar,UTTAR PRADESH", "Uttar Pradesh") is None  # UP1/UP2/UP3: not guessed


# ------------------------------------------------------- end-to-end document --

def test_text_schedule_end_to_end_lists_only_its_own_inputs(tmp_path):
    path = schedule(tmp_path, "digit-satp", [("Vehicle Registration No.", "DL-3C-AB-1234", "RTO Location", "DELHI"),
                                             ("Fuel Type", "Petrol", "Cubic Capacity", "1197"),
                                             ("Year of Manufacture", "2022", "Period of Insurance", "From 10-Jan-2026"),
                                             ("Net Premium", "3,416.00", "", "")],
                    title="Digit Private Car Liability Only Policy", insurer="Go Digit General Insurance Ltd.")
    result = result_dict(document_to_decision(path))
    assert result["required_inputs"] == ["rto_code", "fuel", "engine_cc", "vehicle_age_years", "tp_premium"]
    assert result["rating_inputs"]["rto_code"]["value"] == "DL3C"
    tp = result["decisions"]["TP"]
    assert tp["status"] == "resolved" and tp["commission_amount"] == "1093.12"  # 3416 x 32%
    assert required_inputs(document_to_decision(path).policy_input) == result["required_inputs"]
