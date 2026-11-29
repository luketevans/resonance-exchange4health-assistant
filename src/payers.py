"""Per-payer billing parameters.

Everything a payer decides lives here (filing limits, rounding, modifiers,
daily maximums, contract terms), each with the document it came from, so the
rules in ``rules.py`` stay generic and the UI/LLM can cite a source.

Bulletins change rules on an effective date, so lookups take a date of service.
Values marked INFERRED are not stated in the manuals; they were derived from the
claims history (see tests/test_backtest.py) and should be confirmed with the payer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date

import pandas as pd

MINUTES_PER_UNIT = 15


# Kinds of rule change a person can approve without code changes. Anything else
# a bulletin asks for needs a developer (see rule_drafts.py).
UPDATE_KINDS = {
    "filing_limit_days": "Timely filing limit (days after the date of service; none = no limit)",
    "daily_max_units": "Maximum units per member per day, all services combined (none = no maximum)",
    "unit_rounding": "How visit minutes become units: 8_minute or whole_units",
    "whole_hours_only": "Units must be whole hours (multiples of 4)",
    "required_modifier": "Modifier a service must carry, on all days, weekdays or weekends",
    "authorization_required": "Whether every claim must carry a prior authorization number",
}


@dataclass(frozen=True)
class RuleUpdate:
    """A rule change approved by a person, applying from a date of service."""
    id: str
    payer_id: str
    kind: str                 # one of UPDATE_KINDS
    effective_from: date
    value: dict               # e.g. {"days": 90}, {"service_code": "T1019", "modifier": "U3", "applies_on": "weekends"}
    summary: str
    source: str               # document it came from
    quote: str = ""           # the sentence the change is based on


def _day_matches(applies_on: str, dos: pd.Timestamp) -> bool:
    weekend = dos.day_of_week >= 5
    return applies_on == "all_days" or (applies_on == "weekends") == weekend


@dataclass(frozen=True)
class PayerRules:
    payer_id: str
    name: str
    # (effective-from date of service, days allowed), latest applicable wins.
    # None = payer applies no timely filing limit.
    filing_limits: tuple[tuple[date, int], ...] | None
    # "8_minute": a remainder of 8+ minutes earns one more unit.
    # "whole_units": only complete 15-minute units are billable.
    rounding: str
    daily_max_units: int | None = None
    auth_required: bool = True
    # Harbor Provider Notice 2026-08: weekend T1019 needs U3 from this date of service.
    weekend_u3_from: date | None = None
    # Summit contract amendment 3: whole hours only from this date of service (INFERRED).
    whole_hours_from: date | None = None
    sources: dict[str, str] = field(default_factory=dict)
    updates: tuple[RuleUpdate, ...] = ()  # approved changes, applied on top of the above

    # -- approved updates ---------------------------------------------------- #
    def active_update(self, kind: str, dos: pd.Timestamp, match=None) -> RuleUpdate | None:
        """The latest approved update of this kind in force on ``dos``, if any."""
        live = [u for u in self.updates
                if u.kind == kind and dos.date() >= u.effective_from and (match is None or match(u))]
        return max(live, key=lambda u: u.effective_from) if live else None

    def source(self, key: str, kind: str, dos: pd.Timestamp) -> str:
        u = self.active_update(kind, dos)
        return f"{u.source} (approved update)" if u else self.sources.get(key, "payer documents")

    # -- date-aware lookups ------------------------------------------------ #
    def filing_limit_days(self, dos: pd.Timestamp) -> int | None:
        u = self.active_update("filing_limit_days", dos)
        if u:
            return u.value.get("days")
        if self.filing_limits is None:
            return None
        applicable = [d for eff, d in self.filing_limits if dos.date() >= eff]
        # earliest entry has eff = date.min so something always applies
        return applicable[-1]

    def required_modifier(self, service_code: str, dos: pd.Timestamp) -> str | None:
        """Modifier the payer demands for this service/date, or None if no rule."""
        u = self.active_update("required_modifier", dos, match=lambda u: (
            u.value.get("service_code") == service_code and _day_matches(u.value.get("applies_on", "all_days"), dos)))
        if u:
            return u.value.get("modifier")
        if self.payer_id == "PY02" and service_code == "T1019":
            weekend = dos.day_of_week >= 5
            if self.weekend_u3_from and dos.date() >= self.weekend_u3_from and weekend:
                return "U3"
            return "U2"
        return None

    def whole_hours_only(self, dos: pd.Timestamp) -> bool:
        """Summit contract amendment 3: bill in whole hours (multiples of 4 units)."""
        u = self.active_update("whole_hours_only", dos)
        if u:
            return bool(u.value.get("enabled"))
        return self.whole_hours_from is not None and dos.date() >= self.whole_hours_from

    def daily_max(self, dos: pd.Timestamp) -> int | None:
        u = self.active_update("daily_max_units", dos)
        return u.value.get("units") if u else self.daily_max_units

    def auth_needed(self, dos: pd.Timestamp) -> bool:
        u = self.active_update("authorization_required", dos)
        return bool(u.value.get("enabled")) if u else self.auth_required

    def rounding_on(self, dos: pd.Timestamp | None) -> str:
        u = self.active_update("unit_rounding", dos) if dos is not None else None
        return u.value.get("rounding", self.rounding) if u else self.rounding

    def supported_units(self, verified_minutes: float, dos: pd.Timestamp | None = None) -> int:
        """Units the verified EVV time supports under this payer's rounding on ``dos``."""
        full, remainder = divmod(verified_minutes, MINUTES_PER_UNIT)
        if self.rounding_on(dos) == "8_minute" and remainder >= 8:
            full += 1
        return int(full)


# INFERRED from remarks "Contract amendment 3: services must be billed in whole
# hours" (all Summit, none before July 2026). Manual section 9.5 only says
# contract terms "may apply". Confirm exact date with the payer.
SUMMIT_AMENDMENT_3_EFFECTIVE = date(2026, 7, 1)

PAYERS: dict[str, PayerRules] = {
    "PY01": PayerRules(
        payer_id="PY01",
        name="Northwind Health Plan",
        filing_limits=((date.min, 30), (date(2026, 8, 1), 45)),
        rounding="8_minute",
        sources={
            "evv": "Northwind Provider Manual 4.2",
            "units": "Northwind Provider Manual 4.3 (8-minute rule)",
            "auth": "Northwind Provider Manual 4.5",
            "filing": "Manual 6.1 (30 days); Provider Bulletin 2026-07 (45 days from DOS 2026-08-01)",
            "duplicate": "Northwind Provider Manual 6.4",
        },
    ),
    "PY02": PayerRules(
        payer_id="PY02",
        name="Harbor Medicaid Plan",
        filing_limits=None,
        rounding="whole_units",
        daily_max_units=32,
        weekend_u3_from=date(2026, 9, 1),
        sources={
            "evv": "Harbor Billing Guide: Visit verification",
            "units": "Harbor Billing Guide: only complete 15-minute increments",
            "auth": "Harbor Billing Guide: Authorizations",
            "modifier": "Harbor Billing Guide: Modifiers; Provider Notice 2026-08 (weekend U3 from 2026-09-01)",
            "daily_max": "Harbor Billing Guide: Daily maximum (32 units/day, all services)",
            "filing": "Harbor Billing Guide: no timely filing limit",
            "duplicate": "Harbor Billing Guide: Duplicates",
        },
    ),
    "PY03": PayerRules(
        payer_id="PY03",
        name="Summit Care Partners",
        filing_limits=((date.min, 60),),
        rounding="whole_units",
        whole_hours_from=SUMMIT_AMENDMENT_3_EFFECTIVE,
        sources={
            "evv": "Summit Handbook 9.1",
            "units": "Summit Handbook 9.1 (partial units not billable)",
            "auth": "Summit Handbook 9.2",
            "filing": "Summit Handbook 9.3 (60 days)",
            "duplicate": "Summit Handbook 9.4",
            "contract": "Summit Handbook 9.5 + remarks citing 'contract amendment 3' (whole hours); date INFERRED",
        },
    ),
}


# --------------------------------------------------------------------------- #
# Rule changes during the year (bulletins and contract amendments)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RuleChange:
    id: str
    payer_id: str
    kind: str          # "Provider bulletin" | "Contract amendment"
    code: str          # the denial code this change can trigger or avoid
    document: str
    title: str
    effective: date    # applies to dates of service on or after this date
    before: str
    after: str
    inferred: bool
    without: Callable[[PayerRules], PayerRules]  # the payer's rules as they were before


RULE_CHANGES: list[RuleChange] = [
    RuleChange(
        id="northwind-filing-45", payer_id="PY01", kind="Provider bulletin", code="D03",
        document="Northwind Provider Bulletin 2026-07",
        title="Timely filing extended from 30 to 45 days",
        effective=date(2026, 8, 1),
        before="Claims must be received within 30 days of the date of service.",
        after="45 days for dates of service from 1 August 2026; earlier dates keep 30.",
        inferred=False,
        without=lambda r: replace(r, filing_limits=((date.min, 30),)),
    ),
    RuleChange(
        id="harbor-weekend-u3", payer_id="PY02", kind="Provider bulletin", code="D04",
        document="Harbor Provider Notice 2026-08",
        title="Weekend personal care must use modifier U3",
        effective=date(2026, 9, 1),
        before="Personal care (T1019) is billed with modifier U2 every day.",
        after="Saturday and Sunday T1019 from 1 September 2026 uses U3; weekdays keep U2.",
        inferred=False,
        without=lambda r: replace(r, weekend_u3_from=None),
    ),
    RuleChange(
        id="summit-whole-hours", payer_id="PY03", kind="Contract amendment", code="D10",
        document="Summit contract amendment 3 (seen in denial remarks; not in the handbook)",
        title="Services must be billed in whole hours",
        effective=SUMMIT_AMENDMENT_3_EFFECTIVE,
        before="Any number of whole 15-minute units can be billed.",
        after="Units must be a multiple of 4 (whole hours). Start date inferred from past denials.",
        inferred=True,
        without=lambda r: replace(r, whole_hours_from=None),
    ),
]


@contextmanager
def rules_without(change: RuleChange) -> Iterator[None]:
    """Temporarily put one payer's rules back to how they were before ``change``."""
    original = PAYERS[change.payer_id]
    PAYERS[change.payer_id] = change.without(original)
    try:
        yield
    finally:
        PAYERS[change.payer_id] = original


# --------------------------------------------------------------------------- #
# Approved updates (from the AI-drafted, person-approved rule changes)
# --------------------------------------------------------------------------- #
BASE_PAYERS: dict[str, PayerRules] = dict(PAYERS)


def apply_updates(updates: list[RuleUpdate]) -> None:
    """Rebuild PAYERS as the documented rules plus every approved update."""
    for pid, base in BASE_PAYERS.items():
        PAYERS[pid] = replace(base, updates=tuple(u for u in updates if u.payer_id == pid))


@contextmanager
def rules_with(update: RuleUpdate) -> Iterator[None]:
    """Temporarily add one proposed update, to preview its effect."""
    original = PAYERS[update.payer_id]
    PAYERS[update.payer_id] = replace(original, updates=original.updates + (update,))
    try:
        yield
    finally:
        PAYERS[update.payer_id] = original
