"""Translate verdicts into what a billing person should *do*.

Billing staff think in actions, not denial codes. Each predicted denial code
maps to one action bucket; the worklist groups and sorts by these. This module
has no Streamlit dependency so it can be tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .payers import PAYERS
from .predict import Verdict


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    short: str
    icon: str
    help: str
    order: int  # worklist sort order: most urgent first


ACTIONS: dict[str, Action] = {
    "fix": Action("fix", "Fix before submitting", "Fix", "🔧",
                  "The claim will be denied as it stands, but it can be corrected now.", 0),
    "deadline": Action("deadline", "Submit sooner", "Submit sooner", "⏰",
                       "Planned submission is past the payer's filing limit. Submit by the deadline.", 1),
    "hold": Action("hold", "Hold: no verified visit", "Hold", "⏸",
                   "No verified EVV visit yet. Wait for verification or ask the coordinator.", 2),
    "duplicate": Action("duplicate", "Don't submit: duplicate", "Duplicate", "🚫",
                        "Already submitted for this member, service and date.", 3),
    "ready": Action("ready", "Ready to submit", "Ready", "✅",
                    "No rule problems found.", 4),
}

CODE_TO_ACTION = {
    "D01": "hold",
    "D03": "deadline",
    "D05": "duplicate",
    **{c: "fix" for c in ("D02", "D04", "D06", "D07", "D08", "D09", "D10")},
}

DENIAL_CODES = {
    "D01": "No verified EVV visit for the date of service",
    "D02": "Units exceed the authorization's remaining units",
    "D03": "Claim received after the payer's timely filing limit",
    "D04": "Missing or invalid modifier",
    "D05": "Duplicate claim",
    "D06": "Daily unit maximum exceeded",
    "D07": "Prior authorization number missing",
    "D08": "Authorization not valid for this patient, service or date of service",
    "D09": "Billed units exceed the EVV-verified time",
    "D10": "Payer contract-specific denial",
    "D99": "Other / referred for manual review",
}

SERVICE_NAMES = {"T1019": "Personal care", "T1005": "Respite care", "S5125": "Attendant care"}

# Share of historical claims the payer referred for manual review (D99) for no
# reason visible in the data. Shown as a baseline caveat, never predicted.
D99_BASE_RATE = 0.019


def action_for(v: Verdict) -> Action:
    return ACTIONS["ready" if v.denial_code is None else CODE_TO_ACTION[v.denial_code]]


def build_worklist(claims: pd.DataFrame, verdicts: list[Verdict]) -> pd.DataFrame:
    """One row per claim to check, with its action and headline issue."""
    by_id = {v.claim_id: v for v in verdicts}
    rows = []
    for _, c in claims.iterrows():
        v = by_id[c["claim_id"]]
        a = action_for(v)
        rows.append({
            "claim_id": c["claim_id"],
            "action": a.key,
            "action_label": f"{a.icon} {a.label}",
            "action_short": f"{a.icon} {a.short}",
            "action_order": a.order,
            "issue": v.primary.title if v.primary else "",
            "issues": len(v.findings),
            "fix": v.primary.fix if v.primary else "",
            "agency_id": c["agency_id"],
            "payer": c["payer"],
            "payer_name": PAYERS[c["payer"]].name,
            "patient_id": c["patient_id"],
            "service": SERVICE_NAMES.get(c["service_code"], c["service_code"]),
            "date_of_service": c["date_of_service"],
            "submitted_date": c["submitted_date"],
            "units": int(c["units"]),
            "billed_amount": float(c["billed_amount"]),
            "denial_code": v.denial_code or "",
        })
    wl = pd.DataFrame(rows)
    return wl.sort_values(["action_order", "billed_amount"], ascending=[True, False]).reset_index(drop=True)
