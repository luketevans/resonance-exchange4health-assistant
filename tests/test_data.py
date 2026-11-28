import pandas as pd
import pytest

from src.data import (
    clean_code,
    clean_evv,
    daily_evv,
    load_all,
    normalise_payer,
    parse_date,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("PY01", "PY01"),
        ("Northwind Health Plan", "PY01"),
        ("NORTHWIND HP", "PY01"),
        ("Harbor Medicaid", "PY02"),
        ("Harbor Medicaid Plan", "PY02"),
        ("SUMMIT CARE", "PY03"),
        ("Summit Care Partners", "PY03"),
        ("Acme", None),
        (None, None),
    ],
)
def test_normalise_payer(raw, expected):
    assert normalise_payer(raw) == expected


def test_parse_date_formats():
    assert parse_date("2026-06-09") == pd.Timestamp("2026-06-09")
    # US order: month first
    assert parse_date("07/09/2026") == pd.Timestamp("2026-07-09")
    assert parse_date("12/29/2026") == pd.Timestamp("2026-12-29")
    assert pd.isna(parse_date("not a date"))
    assert pd.isna(parse_date(None))


def test_clean_code():
    assert clean_code(" u1") == "U1"
    assert clean_code("T1019 ") == "T1019"
    assert clean_code("") is None
    assert clean_code(None) is None


def test_daily_evv_sums_multiple_visits_and_ignores_unverified():
    raw = pd.DataFrame(
        {
            "visit_id": ["V1", "V2", "V3", "V4"],
            "caregiver_id": ["CG1"] * 4,
            "patient_id": ["PT1"] * 4,
            "service_code": ["T1019"] * 4,
            "clock_in": ["2026-06-09 08:00", "2026-06-09 14:00", "2026-06-09 18:00", "2026-06-10 08:00"],
            "clock_out": ["2026-06-09 09:00", "2026-06-09 14:30", "2026-06-09 19:00", "2026-06-10 09:00"],
            "verification_status": ["verified", "verified", "rejected", "manual_edit_pending"],
        }
    )
    day = daily_evv(clean_evv(raw)).set_index("visit_date")
    d9 = day.loc[pd.Timestamp("2026-06-09")]
    assert d9["verified_minutes"] == 90 and d9["verified_visits"] == 2 and d9["rejected"] == 1
    d10 = day.loc[pd.Timestamp("2026-06-10")]
    assert d10["verified_minutes"] == 0 and d10["pending"] == 1


def test_evv_visit_past_midnight_belongs_to_clock_in_day():
    raw = pd.DataFrame(
        {
            "visit_id": ["V1"], "caregiver_id": ["CG1"], "patient_id": ["PT1"],
            "service_code": ["T1019"], "clock_in": ["2026-06-09 22:00"],
            "clock_out": ["2026-06-10 02:00"], "verification_status": ["verified"],
        }
    )
    day = daily_evv(clean_evv(raw))
    assert day.loc[0, "visit_date"] == pd.Timestamp("2026-06-09")
    assert day.loc[0, "verified_minutes"] == 240


@pytest.fixture(scope="module")
def ds():
    return load_all()


def test_load_all_clean_types(ds):
    for frame in (ds.history, ds.to_check):
        assert set(frame["payer"].dropna()) <= {"PY01", "PY02", "PY03"}
        assert set(frame["service_code"].dropna()) <= {"T1019", "T1005", "S5125"}
        assert set(frame["modifier"].dropna()) <= {"U1", "U2", "U3"}
        assert pd.api.types.is_datetime64_any_dtype(frame["date_of_service"])
        assert pd.api.types.is_datetime64_any_dtype(frame["submitted_date"])


def test_no_unreadable_values_in_pack(ds):
    assert (ds.history["data_issues"] == "").all()
    assert (ds.to_check["data_issues"] == "").all()


def test_export_duplicates_dropped(ds):
    assert ds.history["claim_id"].is_unique
    assert len(ds.history) == 3830  # 3862 rows less 32 exact duplicate export rows
