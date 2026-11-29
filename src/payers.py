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

    # -- date-aware lookups ------------------------------------------------ #
    def filing_limit_days(self, dos: pd.Timestamp) -> int | None:
        if self.filing_limits is None:
            return None
        applicable = [d for eff, d in self.filing_limits if dos.date() >= eff]
        # earliest entry has eff = date.min so something always applies
        return applicable[-1]

    def required_modifier(self, service_code: str, dos: pd.Timestamp) -> str | None:
        """Modifier the payer demands for this service/date, or None if no rule."""
        if self.payer_id == "PY02" and service_code == "T1019":
            weekend = dos.day_of_week >= 5
            if self.weekend_u3_from and dos.date() >= self.weekend_u3_from and weekend:
                return "U3"
            return "U2"
        return None

    def whole_hours_only(self, dos: pd.Timestamp) -> bool:
        """Summit contract amendment 3: bill in whole hours (multiples of 4 units)."""
        return self.whole_hours_from is not None and dos.date() >= self.whole_hours_from

    def supported_units(self, verified_minutes: float) -> int:
        """Units the verified EVV time supports under this payer's rounding."""
        full, remainder = divmod(verified_minutes, MINUTES_PER_UNIT)
        if self.rounding == "8_minute" and remainder >= 8:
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
