"""Load and clean the synthetic Exchange4Health data pack.

This is the single place where messy export formats are normalised, so every
other module can rely on clean types:

* payer            -> canonical id ``PY01`` / ``PY02`` / ``PY03``
* dates            -> ``datetime64`` (ISO ``YYYY-MM-DD`` or US ``MM/DD/YYYY``)
* service_code     -> stripped, upper-case
* modifier         -> stripped, upper-case, missing -> ``<NA>``
* units / amounts  -> numbers

Anything we cannot parse is left missing (never guessed) and listed in the
``data_issues`` column so the UI can show it to a human.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

PAYER_NAMES = {
    "PY01": "Northwind Health Plan",
    "PY02": "Harbor Medicaid Plan",
    "PY03": "Summit Care Partners",
}

# Keyword -> canonical id, used for free-text payer names such as
# "NORTHWIND HP", "Harbor Medicaid" or "Summit Care Partners".
_PAYER_KEYWORDS = {"northwind": "PY01", "harbor": "PY02", "summit": "PY03"}

# One unit is 15 minutes (data/README.md).
MINUTES_PER_UNIT = 15


# --------------------------------------------------------------------------- #
# Field-level cleaners (small, pure, easy to test)
# --------------------------------------------------------------------------- #
def normalise_payer(value) -> str | None:
    """Map any payer spelling to PY01/PY02/PY03, or None if unrecognised."""
    if pd.isna(value):
        return None
    text = str(value).strip()
    if text.upper() in PAYER_NAMES:
        return text.upper()
    lowered = text.lower()
    for keyword, payer_id in _PAYER_KEYWORDS.items():
        if keyword in lowered:
            return payer_id
    return None


def parse_date(value) -> pd.Timestamp:
    """Parse ``YYYY-MM-DD`` or ``MM/DD/YYYY``; return NaT if neither fits.

    Slash dates are US order: the data has slash dates with a second part
    above 12 (e.g. 12/29/2026) and none with a first part above 12.
    """
    if pd.isna(value):
        return pd.NaT
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return pd.Timestamp(pd.to_datetime(text, format=fmt))
        except (ValueError, TypeError):
            continue
    return pd.NaT


def clean_code(value) -> str | None:
    """Strip whitespace and upper-case a code (service code, modifier)."""
    if pd.isna(value):
        return None
    text = str(value).strip().upper()
    return text or None


# --------------------------------------------------------------------------- #
# Table loaders
# --------------------------------------------------------------------------- #
def _read(name: str, data_dir: Path) -> pd.DataFrame:
    return pd.read_csv(data_dir / name, dtype=str, keep_default_na=True)


def clean_claims(raw: pd.DataFrame) -> pd.DataFrame:
    """Normalise a claims table (history or to-check)."""
    df = raw.copy()
    # The history export contains exact duplicate rows (same claim_id, same
    # content). They are export artefacts, not real duplicate claims, and would
    # double-count units against an authorization, so drop them.
    df = df.drop_duplicates().reset_index(drop=True)

    df["payer_raw"] = df["payer"]
    df["payer"] = df["payer"].map(normalise_payer)
    df["service_code"] = df["service_code"].map(clean_code)
    df["modifier"] = df["modifier"].map(clean_code)
    df["date_of_service"] = df["date_of_service"].map(parse_date)
    df["submitted_date"] = df["submitted_date"].map(parse_date)
    df["units"] = pd.to_numeric(df["units"], errors="coerce")
    df["billed_amount"] = pd.to_numeric(df["billed_amount"], errors="coerce")
    df["frequency_code"] = df["frequency_code"].str.strip()
    for col in ("auth_id", "original_claim_id", "patient_id", "agency_id"):
        df[col] = df[col].str.strip().replace("", pd.NA)
    if "paid_amount" in df:
        df["paid_amount"] = pd.to_numeric(df["paid_amount"], errors="coerce")

    required = ["payer", "service_code", "date_of_service", "submitted_date", "units"]

    def issues(row) -> str:
        return "; ".join(f"unreadable {c}" for c in required if pd.isna(row[c]))

    df["data_issues"] = df.apply(issues, axis=1)
    return df


def clean_authorizations(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["start_date"] = df["start_date"].map(parse_date)
    df["end_date"] = df["end_date"].map(parse_date)
    df["units_authorized"] = pd.to_numeric(df["units_authorized"], errors="coerce")
    df["service_code"] = df["service_code"].map(clean_code)
    df["payer_id"] = df["payer_id"].map(normalise_payer)
    return df


def clean_evv(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["clock_in"] = pd.to_datetime(df["clock_in"], errors="coerce")
    df["clock_out"] = pd.to_datetime(df["clock_out"], errors="coerce")
    df["service_code"] = df["service_code"].map(clean_code)
    df["verification_status"] = df["verification_status"].str.strip().str.lower()
    df["minutes"] = (df["clock_out"] - df["clock_in"]).dt.total_seconds() / 60
    # A visit belongs to the day the caregiver clocked in, even past midnight
    # (data/billing_basics.md).
    df["visit_date"] = df["clock_in"].dt.normalize()
    return df


def daily_evv(evv: pd.DataFrame) -> pd.DataFrame:
    """Aggregate visits per patient / service / day.

    Payers add together multiple visits for the same patient, service and day
    (billing_basics.md). Only ``verified`` visits count as evidence of care;
    other statuses are kept as counts so rules and the UI can explain *why*
    there is no usable EVV.
    """
    key = ["patient_id", "service_code", "visit_date"]
    verified = evv[evv["verification_status"] == "verified"]
    out = evv.groupby(key).agg(
        visits=("visit_id", "count"),
        pending=("verification_status", lambda s: (s == "manual_edit_pending").sum()),
        rejected=("verification_status", lambda s: (s == "rejected").sum()),
    )
    out["verified_visits"] = verified.groupby(key)["visit_id"].count()
    out["verified_minutes"] = verified.groupby(key)["minutes"].sum()
    out[["verified_visits", "verified_minutes"]] = out[
        ["verified_visits", "verified_minutes"]
    ].fillna(0)
    return out.reset_index()


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
@dataclass
class Dataset:
    history: pd.DataFrame        # adjudicated claims, with outcomes
    to_check: pd.DataFrame       # not yet submitted, no outcomes
    authorizations: pd.DataFrame
    evv: pd.DataFrame            # one row per visit
    evv_daily: pd.DataFrame      # aggregated per patient/service/day


def load_all(data_dir: Path | str = DATA_DIR) -> Dataset:
    data_dir = Path(data_dir)
    evv = clean_evv(_read("evv_visits.csv", data_dir))
    return Dataset(
        history=clean_claims(_read("claims_history.csv", data_dir)),
        to_check=clean_claims(_read("claims_to_check.csv", data_dir)),
        authorizations=clean_authorizations(_read("authorizations.csv", data_dir)),
        evv=evv,
        evv_daily=daily_evv(evv),
    )


if __name__ == "__main__":
    ds = load_all()
    for name in ("history", "to_check", "authorizations", "evv", "evv_daily"):
        frame = getattr(ds, name)
        print(f"{name:15s} {len(frame):5d} rows")
    for name in ("history", "to_check"):
        frame = getattr(ds, name)
        bad = frame[frame["data_issues"] != ""]
        print(f"{name}: {len(bad)} rows with data issues; payers: "
              f"{frame['payer'].value_counts(dropna=False).to_dict()}")
