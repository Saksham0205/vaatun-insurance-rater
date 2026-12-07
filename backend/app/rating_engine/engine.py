from pathlib import Path

from .adapters import (GoDigitAdapter, GoDigitTwoWheelerAdapter, HDFCAdapter, RelianceAdapter,
                       RelianceTwoWheelerAdapter, TataAIGAdapter, TataAIGTwoWheelerAdapter)
from .classification import TW_PRODUCTS, classify_business, classify_policy
from .identification import identify_from_policy
from .models import (AnalysisDecision, Component, ComponentDecision, DecisionStatus, plain_decimal,
                     PolicyInput)


RATE_CARD_ROOT = Path(__file__).resolve().parents[2] / "rate_cards"
ADAPTERS = {
    "godigit": GoDigitAdapter,
    "hdfc-ergo": HDFCAdapter,
    "reliance-indusind": RelianceAdapter,
    "tata-aig": TataAIGAdapter,
}
# Two-wheeler grids. HDFC ERGO's card is private-car only.
TW_ADAPTERS = {
    "godigit": GoDigitTwoWheelerAdapter,
    "reliance-indusind": RelianceTwoWheelerAdapter,
    "tata-aig": TataAIGTwoWheelerAdapter,
}


def _overall(od: ComponentDecision, tp: ComponentDecision) -> DecisionStatus:
    unresolved = [c.status for c in (od, tp) if c.applicable and c.status != DecisionStatus.RESOLVED]
    if not unresolved:
        return DecisionStatus.RESOLVED
    if DecisionStatus.AMBIGUOUS in unresolved:
        return DecisionStatus.AMBIGUOUS
    return DecisionStatus.UNSUPPORTED


def rate_policy(policy: PolicyInput, rate_card_root: str | Path = RATE_CARD_ROOT) -> AnalysisDecision:
    insurer, insurer_issue = identify_from_policy(policy)
    if insurer_issue:
        empty = ComponentDecision(Component.OD, DecisionStatus.AMBIGUOUS, True, issues=[insurer_issue])
        tp = ComponentDecision(Component.TP, DecisionStatus.AMBIGUOUS, True, issues=[insurer_issue])
        return AnalysisDecision(DecisionStatus.AMBIGUOUS, insurer, None, empty, tp,
                                trace=["Insurer identification did not produce one supplied rate-card family."],
                                issues=[insurer_issue])

    product, product_issues = classify_policy(policy)
    if not product:
        # Missing or contradictory inputs are for the reviewer to settle (ambiguous);
        # anything else is outside the supplied rate cards (unsupported).
        fixable = ("missing", "check the vehicle class")
        status = (DecisionStatus.AMBIGUOUS if any(word in issue.casefold() for issue in product_issues
                                                  for word in fixable) else DecisionStatus.UNSUPPORTED)
        od = ComponentDecision(Component.OD, status, True, issues=product_issues)
        tp = ComponentDecision(Component.TP, status, True, issues=product_issues)
        return AnalysisDecision(status, insurer, None, od, tp,
                                trace=["Policy classification failed; no grid was selected."], issues=product_issues)

    if product in TW_PRODUCTS and insurer not in TW_ADAPTERS:
        issue = (f"No two-wheeler grid exists for {insurer}: its rate card covers private cars only. "
                 "Two-wheelers are rated for Go Digit, Reliance and Tata AIG.")
        od = ComponentDecision(Component.OD, DecisionStatus.UNSUPPORTED, True, issues=[issue])
        tp = ComponentDecision(Component.TP, DecisionStatus.UNSUPPORTED, True, issues=[issue])
        return AnalysisDecision(DecisionStatus.UNSUPPORTED, insurer, None, od, tp,
                                trace=[f"Policy classified as {product}; no grid was selected."], issues=[issue])

    operator_business_type = any(ref.source_file == "Operator review"
                                 for ref in policy.source_evidence.get("business_type", []))
    if operator_business_type and policy.business_type:
        business_type, business_issues = policy.business_type, ["Business type supplied by operator review."]
    else:
        business_type, business_issues = classify_business(
            policy.insurer, policy.previous_insurer, policy.business_type)
    policy.business_type = business_type
    adapter = (TW_ADAPTERS if product in TW_PRODUCTS else ADAPTERS)[insurer](rate_card_root)
    od, tp = adapter.rate(policy, product)
    trace = [f"Insurer identified deterministically as {insurer}.",
             f"Policy classified as {product}.",
             f"Selected rate-card version: {adapter.card_version}.",
             "No LLM participates in insurer, rate-card, or commission resolution."]
    overridden = sorted({key for key, refs in policy.source_evidence.items()
                         if any(ref.source_file == "Operator review" for ref in refs)})
    if overridden:
        trace.append("Inputs supplied by operator review: " + ", ".join(overridden) + ".")
    if business_type:
        trace.append(f"Business type: {business_type}.")
    if business_issues:
        trace.extend(business_issues)
    for component in (od, tp):
        if component.rate_percent is not None:
            # One spelling for every insurer: 38, 12.5 (not 38.00, 0.0 or 3E+1).
            component.rate_percent = plain_decimal(component.rate_percent)
        if (component.applicable and component.status == DecisionStatus.RESOLVED
                and component.commission_amount is None
                and not any("Commission amount not calculated" in issue for issue in component.issues)):
            component.issues.append(f"Commission amount not calculated: the {component.rate_basis or 'premium basis'} "
                                    "is missing. Enter it in Review rating inputs.")
    issues = list(dict.fromkeys(od.issues + tp.issues + business_issues))
    return AnalysisDecision(_overall(od, tp), insurer, adapter.card_version, od, tp, trace, issues)
