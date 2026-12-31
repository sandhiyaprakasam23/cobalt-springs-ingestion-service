"""Single source of truth for member outreach contact eligibility."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any


@dataclass(frozen=True)
class ContactEligibility:
    is_callable: bool
    reasons: tuple[str, ...]


def evaluate_contact_eligibility(
    *,
    deceased_date: date | str | None,
    contact_prefs_raw: Any,
    consent_opt_out_sticky: bool = False,
    consent_outreach: str | None = None,
) -> ContactEligibility:
    """
    Evaluate whether a member may be contacted by phone.

    Rules (fail-closed, sticky opt-out):
    - deceased_date present -> NOT callable ("deceased")
    - consent_opt_out_sticky is True -> NOT callable ("sticky_opt_out")
    - consent_outreach == "revoked" -> NOT callable ("consent_revoked")
    - contact_prefs absent or malformed (not a dict or missing bool phone/do_not_contact)
      -> NOT callable ("missing_or_malformed_consent")
    - do_not_contact is True -> NOT callable ("do_not_contact"), overrides phone=True
    - phone is False -> NOT callable ("phone_consent_false")
    """
    reasons: list[str] = []

    if deceased_date is not None and str(deceased_date).strip() != "":
        reasons.append("deceased")

    if isinstance(consent_outreach, str) and consent_outreach.strip().lower() == "revoked":
        reasons.append("consent_revoked")

    if not isinstance(contact_prefs_raw, dict):
        if consent_opt_out_sticky is True:
            reasons.append("sticky_opt_out")
        elif "consent_revoked" not in reasons:
            reasons.append("missing_or_malformed_consent")
    else:
        do_not_contact = contact_prefs_raw.get("do_not_contact")
        phone_consent = contact_prefs_raw.get("phone")
        if not isinstance(do_not_contact, bool) or not isinstance(phone_consent, bool):
            if consent_opt_out_sticky is True:
                reasons.append("sticky_opt_out")
            elif "consent_revoked" not in reasons:
                reasons.append("missing_or_malformed_consent")
        else:
            if do_not_contact is True:
                reasons.append("do_not_contact")
            if phone_consent is False:
                reasons.append("phone_consent_false")
            if consent_opt_out_sticky is True and "do_not_contact" not in reasons and "phone_consent_false" not in reasons:
                reasons.append("sticky_opt_out")
            elif consent_opt_out_sticky is True and "consent_revoked" in reasons:
                reasons.append("sticky_opt_out")

    return ContactEligibility(is_callable=(len(reasons) == 0), reasons=tuple(dict.fromkeys(reasons)))
