from .models import PolicyInput
from .identification import identify_insurer

TWO_WHEELER = "Two-wheeler"
# Two-wheeler products, named as the rate cards name their grids.
TW_PRODUCTS = ("TW 1+1", "TW SATP", "TW SAOD", "TW 1+5", "TW 5+5")
CAR_PRODUCTS = ("Package", "SAOD", "SATP")
TW_BODY_TYPES = ("scooter", "motorcycle", "moped")


def is_two_wheeler(policy: PolicyInput) -> bool:
    return (policy.vehicle_class or "").casefold() == TWO_WHEELER.casefold()


def classify_two_wheeler(policy: PolicyInput) -> tuple[str | None, list[str]]:
    """Two-wheeler product from an explicit choice, or from the OD/TP cover tenures.

    A two-wheeler schedule names the cover by its periods rather than by a title:
    OD 1 year + TP 1 year is "1+1", TP only is SATP, OD only is SAOD, and new
    vehicles carry 1+5 or 5+5. Nothing is assumed when a period is missing.
    """
    stated = (policy.policy_type or "").strip()
    if stated in TW_PRODUCTS:
        return stated, []
    if "liability only" in stated.casefold():
        return "TW SATP", []
    if "own damage only" in stated.casefold():
        return "TW SAOD", []
    od, tp = policy.od_tenure_years, policy.tp_tenure_years
    if od is None and tp is None:
        return None, ["Two-wheeler cover period is missing; cannot tell 1+1, SATP, SAOD, 1+5 or 5+5. "
                      "Choose the policy type in Review rating inputs."]
    if od and tp:
        product = f"TW {od}+{tp}"
        if product in TW_PRODUCTS:
            return product, []
        return None, [f"Two-wheeler cover of {od} year(s) OD + {tp} year(s) TP has no matching grid."]
    # Only one cover period was read. That is SATP or SAOD only if the schedule
    # really has no other cover, which a missed column cannot be told apart from.
    found = "TP" if tp else "OD"
    return None, [f"Only the {found} cover period was found; the other cover period is missing, so the "
                  "two-wheeler product (SATP / SAOD / 1+1) is not assumed. Choose it in Review rating inputs."]


def classify_policy(policy: PolicyInput) -> tuple[str | None, list[str]]:
    issues: list[str] = []
    stated = (policy.policy_type or "").strip()
    if is_two_wheeler(policy):
        if stated in CAR_PRODUCTS or stated == "Standalone TP":
            # Guard: a car grid must never rate a two-wheeler (or the reverse below).
            return None, [f"Policy type '{stated}' is a private-car product, but the vehicle is a two-wheeler."]
        return classify_two_wheeler(policy)
    if stated in TW_PRODUCTS:
        return None, [f"Policy type '{stated}' is a two-wheeler product, but the vehicle is not a two-wheeler. "
                      "Set the vehicle class to Two-wheeler in Review rating inputs if that is wrong."]
    if (policy.body_type or "").casefold() in TW_BODY_TYPES:
        # Guard: a scooter or motorcycle is never rated on a car grid, even when the
        # title and body type disagree and so the vehicle class is unknown.
        return None, [f"Body type '{policy.body_type}' is a two-wheeler, but the vehicle class is not "
                      "Two-wheeler. Check the vehicle class in Review rating inputs."]
    if not policy.policy_type and not policy.cover:
        return None, ["Policy type/cover is missing; cannot classify package, SAOD or SATP."]
    raw = f"{policy.policy_type or ''} {policy.cover or ''}".casefold().replace("-", " ")
    if any(kind in raw for kind in ("commercial", "two wheeler", "motorcycle", "goods carrier")):
        return None, [f"Policy type '{policy.policy_type or policy.cover}' is outside the verified private-car scope."]
    if "standalone" in raw and ("tp" in raw or "third party" in raw):
        return "SATP", issues
    if "saod" in raw or ("standalone" in raw and "damage" in raw):
        return "SAOD", issues
    if "package" in raw or "comprehensive" in raw:
        return "Package", issues
    return None, [f"Policy type '{policy.policy_type or policy.cover}' is not supported by the verified classifier."]


def classify_business(current_insurer: str | None, previous_insurer: str | None,
                      stated_business_type: str | None = None) -> tuple[str | None, list[str]]:
    if current_insurer and previous_insurer:
        current_key, _ = identify_insurer(current_insurer)
        previous_key, _ = identify_insurer(previous_insurer)
        if current_key and previous_key and current_key == previous_key:
            return "Renewal", []
        if current_key and previous_key and current_key != previous_key:
            return "Rollover", []
        if current_insurer.casefold().strip() == previous_insurer.casefold().strip():
            return "Renewal", []
        return None, ["Current and previous insurer could not be normalized to determine renewal versus rollover."]
    if stated_business_type:
        return stated_business_type, []
    return None, ["Business type cannot be derived without current and previous insurer or an explicit value."]
