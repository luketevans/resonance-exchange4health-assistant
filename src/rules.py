"""Rules engine: one check per denial code.

Each check looks at one claim plus a ``Context`` and returns a ``Finding`` (the
rule is broken) or ``None``. Checks are independent and deterministic. Which
finding the payer actually *reports* when several fire is decided in
``predict.py``; here we only detect violations.

The ``Context`` holds what a check needs beyond the claim itself: EVV per day,
authorizations, and a ``Ledger`` of claims processed earlier (authorization
draw-down, paid units per day, claims already seen for duplicate detection).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import pandas as pd

from .data import Dataset
from .payers import MINUTES_PER_UNIT, PAYERS


@dataclass
class Finding:
    code: str
    title: str
    message: str  # plain-English reason, safe to show to billing staff
    fix: str      # suggested next step
    evidence: dict = field(default_factory=dict)


class Ledger:
    """Running state of claims processed so far, in submission order."""

    def __init__(self) -> None:
        self.auth_used: dict[str, float] = defaultdict(float)
        self.day_paid_units: dict[tuple, float] = defaultdict(float)
        self.seen: dict[tuple, str] = {}  # duplicate key -> first claim_id

    @staticmethod
    def dup_key(c) -> tuple:
        return (c["payer"], c["patient_id"], c["service_code"], c["date_of_service"])

    def record(self, c, paid: bool) -> None:
        if str(c["frequency_code"]) == "1":
            self.seen.setdefault(self.dup_key(c), c["claim_id"])
        if paid:
            if pd.notna(c["auth_id"]):
                self.auth_used[c["auth_id"]] += c["units"]
            self.day_paid_units[(c["patient_id"], c["date_of_service"])] += c["units"]

    def snapshot_for(self, c) -> "Ledger":
        """Copy of the state this claim was judged against, so the UI can
        re-check an edited version of it (what-if) without replaying."""
        snap = Ledger()
        snap.auth_used = defaultdict(float, self.auth_used)
        day = (c["patient_id"], c["date_of_service"])
        snap.day_paid_units[day] = self.day_paid_units.get(day, 0.0)
        key = self.dup_key(c)
        if key in self.seen:
            snap.seen[key] = self.seen[key]
        return snap


class Context:
    def __init__(self, ds: Dataset, ledger: Ledger | None = None) -> None:
        self.ledger = ledger or Ledger()
        self.auths = ds.authorizations.set_index("auth_id")
        # Plain dicts: rules run thousands of times per replay and pandas
        # .loc lookups dominate the runtime.
        self.auth_map: dict[str, dict] = self.auths.to_dict("index")
        daily = ds.evv_daily.set_index(["patient_id", "service_code", "visit_date"])
        self.evv_map: dict[tuple, dict] = daily.to_dict("index")

    def evv_for(self, c) -> dict | None:
        return self.evv_map.get((c["patient_id"], c["service_code"], c["date_of_service"]))


# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #
def check_d01_no_evv(c, ctx: Context) -> Finding | None:
    evv = ctx.evv_for(c)
    if evv is not None and evv["verified_visits"] > 0:
        return None
    if evv is None:
        detail = "No EVV visit exists for this member, service and date."
        fix = ("Check the visit date and service code on the claim; if care was given, "
               "ask the coordinator whether the clock-in was recorded.")
    else:
        detail = (f"EVV exists but none is verified ({int(evv['pending'])} pending manual edit, "
                  f"{int(evv['rejected'])} rejected).")
        fix = "Hold the claim until the EVV record is verified, or have the coordinator correct it."
    return Finding("D01", "No verified EVV", detail, fix,
                   {"rule": PAYERS[c["payer"]].sources["evv"]})


def check_d09_units_exceed_evv(c, ctx: Context) -> Finding | None:
    evv = ctx.evv_for(c)
    if evv is None or evv["verified_visits"] == 0:
        return None  # covered by D01
    payer = PAYERS[c["payer"]]
    supported = payer.supported_units(evv["verified_minutes"], c["date_of_service"])
    if c["units"] <= supported:
        return None
    return Finding(
        "D09", "Units exceed verified EVV time",
        f"Claim bills {int(c['units'])} units but verified visit time "
        f"({evv['verified_minutes']:.0f} min) supports {supported} under this payer's rounding.",
        f"Reduce units to {supported}, or fix the visit times if they were recorded wrongly.",
        {"billed_units": int(c["units"]), "supported_units": supported,
         "verified_minutes": float(evv["verified_minutes"]),
         "rule": payer.source("units", "unit_rounding", c["date_of_service"])},
    )


def check_d03_timely_filing(c, ctx: Context) -> Finding | None:
    payer = PAYERS[c["payer"]]
    limit = payer.filing_limit_days(c["date_of_service"])
    if limit is None:
        return None
    days = (c["submitted_date"] - c["date_of_service"]).days
    if days <= limit:
        return None
    deadline = c["date_of_service"] + pd.Timedelta(days=limit)
    return Finding(
        "D03", "Filed too late",
        f"Planned submission is {days} days after the date of service; the limit is {limit} days.",
        f"Submit on or before {deadline:%d %b %Y}. If that date has passed, editing cannot fix "
        "it: check for proof of timely filing or escalate for an appeal.",
        {"days_elapsed": days, "limit_days": limit, "submit_by": deadline,
         "rule": payer.source("filing", "filing_limit_days", c["date_of_service"])},
    )


def check_d04_modifier(c, ctx: Context) -> Finding | None:
    required = PAYERS[c["payer"]].required_modifier(c["service_code"], c["date_of_service"])
    if required is None or c["modifier"] == required:
        return None
    given = c["modifier"] if pd.notna(c["modifier"]) else "none"
    return Finding(
        "D04", "Missing or invalid modifier",
        f"Modifier is '{given}' but this payer requires '{required}' for this service on this date.",
        f"Resubmit as a corrected claim (frequency code 7) with modifier {required}.",
        {"given": given, "required": required,
         "rule": PAYERS[c["payer"]].source("modifier", "required_modifier", c["date_of_service"])},
    )


def check_d05_duplicate(c, ctx: Context) -> Finding | None:
    if str(c["frequency_code"]) != "1":
        return None  # corrected claims are processed in their own right
    first = ctx.ledger.seen.get(Ledger.dup_key(c))
    if first is None:
        return None
    return Finding(
        "D05", "Duplicate claim",
        f"A claim for the same member, service, date and payer was already submitted ({first}).",
        "Do not resubmit. If the first claim was denied for a fixable reason, send a corrected "
        "claim (frequency code 7) referencing it instead.",
        {"original_claim": first, "rule": PAYERS[c["payer"]].sources["duplicate"]},
    )


def check_d06_daily_max(c, ctx: Context) -> Finding | None:
    payer = PAYERS[c["payer"]]
    daily_max = payer.daily_max(c["date_of_service"])
    if daily_max is None:
        return None
    already = ctx.ledger.day_paid_units[(c["patient_id"], c["date_of_service"])]
    total = already + c["units"]
    if total <= daily_max:
        return None
    if already:
        message = (f"With {int(already)} units already paid that day, this claim takes the member "
                   f"to {int(total)} units; the daily maximum is {daily_max}.")
    else:
        message = (f"This claim alone bills {int(total)} units for the day; the daily maximum "
                   f"is {daily_max} units per member.")
    return Finding(
        "D06", "Daily unit maximum exceeded",
        message,
        f"Reduce units to at most {max(int(daily_max - already), 0)}.",
        {"already_paid": int(already), "max": daily_max,
         "rule": payer.source("daily_max", "daily_max_units", c["date_of_service"])},
    )


def check_d07_auth_missing(c, ctx: Context) -> Finding | None:
    if pd.notna(c["auth_id"]) or not PAYERS[c["payer"]].auth_needed(c["date_of_service"]):
        return None
    return Finding(
        "D07", "Authorization number missing",
        "The claim has no prior authorization number.",
        "Look up the member's authorization for this service and add it (corrected claim, frequency 7).",
        {"rule": PAYERS[c["payer"]].sources["auth"]},
    )


def check_d08_auth_invalid(c, ctx: Context) -> Finding | None:
    if pd.isna(c["auth_id"]):
        return None
    payer = PAYERS[c["payer"]]
    if c["auth_id"] not in ctx.auth_map:
        return Finding("D08", "Authorization not found",
                       f"Authorization {c['auth_id']} does not exist in the authorization records.",
                       "Check the authorization number for typos.", {"rule": payer.sources["auth"]})
    a = ctx.auth_map[c["auth_id"]]
    problems = []
    if a["patient_id"] != c["patient_id"]:
        problems.append("belongs to a different member")
    if a["service_code"] != c["service_code"]:
        problems.append(f"covers {a['service_code']}, not {c['service_code']}")
    if a["payer_id"] != c["payer"]:
        problems.append("was issued by a different payer")
    if not (a["start_date"] <= c["date_of_service"] <= a["end_date"]):
        problems.append(f"covers {a['start_date']:%Y-%m-%d} to {a['end_date']:%Y-%m-%d}, "
                        f"not the date of service")
    if not problems:
        return None
    return Finding(
        "D08", "Authorization not valid",
        f"Authorization {c['auth_id']} " + "; ".join(problems) + ".",
        "Find the correct authorization for this member, service and date, or request a new one.",
        {"problems": problems, "rule": payer.sources["auth"]},
    )


def check_d02_auth_exhausted(c, ctx: Context) -> Finding | None:
    if pd.isna(c["auth_id"]) or c["auth_id"] not in ctx.auth_map:
        return None
    granted = ctx.auth_map[c["auth_id"]]["units_authorized"]
    used = ctx.ledger.auth_used[c["auth_id"]]
    remaining = granted - used
    if c["units"] <= remaining:
        return None
    if used:
        message = (f"Authorization has {int(remaining)} units left ({int(used)} of {int(granted)} "
                   f"used) but the claim bills {int(c['units'])}.")
    else:
        message = (f"Authorization covers {int(granted)} units in total, fewer than the "
                   f"{int(c['units'])} this claim bills.")
    return Finding(
        "D02", "Units exceed authorization",
        message,
        "Request an authorization extension, or reduce units to the balance.",
        {"remaining": int(remaining), "granted": int(granted), "rule": PAYERS[c["payer"]].sources["auth"]},
    )


def check_d10_contract(c, ctx: Context) -> Finding | None:
    payer = PAYERS[c["payer"]]
    if not payer.whole_hours_only(c["date_of_service"]):
        return None
    if c["units"] % (60 // MINUTES_PER_UNIT) == 0:
        return None
    return Finding(
        "D10", "Contract term: whole hours only",
        f"Under this payer's contract amendment 3, services are billed in whole hours "
        f"(multiples of 4 units); the claim bills {int(c['units'])}.",
        "Round to whole hours supported by the visit, or confirm the amendment with the payer.",
        {"rule": payer.source("contract", "whole_hours_only", c["date_of_service"])},
    )


ALL_CHECKS = [
    check_d01_no_evv,
    check_d02_auth_exhausted,
    check_d03_timely_filing,
    check_d04_modifier,
    check_d05_duplicate,
    check_d06_daily_max,
    check_d07_auth_missing,
    check_d08_auth_invalid,
    check_d09_units_exceed_evv,
    check_d10_contract,
]


def run_all(c, ctx: Context) -> list[Finding]:
    """Every rule the claim breaks (unordered by payer precedence)."""
    return [f for check in ALL_CHECKS if (f := check(c, ctx)) is not None]
