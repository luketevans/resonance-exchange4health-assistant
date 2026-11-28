"""Unit tests for individual rules on small hand-made claims."""

import pandas as pd

from src.data import Dataset, clean_authorizations, clean_claims, clean_evv, daily_evv
from src.predict import pick_primary, predict_claim
from src.rules import Context, run_all


def make_ds(claims, evv_rows=(), auth_rows=()):
    evv = pd.DataFrame(
        evv_rows,
        columns=["visit_id", "caregiver_id", "patient_id", "service_code",
                 "clock_in", "clock_out", "verification_status"],
    )
    auths = pd.DataFrame(
        auth_rows,
        columns=["auth_id", "patient_id", "payer_id", "service_code",
                 "start_date", "end_date", "units_authorized"],
    )
    evv_c = clean_evv(evv.astype(str))
    return Dataset(
        history=clean_claims(claims),
        to_check=clean_claims(claims),
        authorizations=clean_authorizations(auths.astype(str)),
        evv=evv_c,
        evv_daily=daily_evv(evv_c),
    )


def claim(**kw):
    base = dict(claim_id="C1", agency_id="AG1", payer="PY01", patient_id="PT1",
                service_code="T1019", date_of_service="2026-08-10",
                submitted_date="2026-08-12", units="8", auth_id="AUTH1", modifier="",
                frequency_code="1", original_claim_id="", billed_amount="48.8")
    base.update({k: str(v) for k, v in kw.items()})
    return pd.DataFrame([base])


GOOD_EVV = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:00", "verified")]
GOOD_AUTH = [("AUTH1", "PT1", "PY01", "T1019", "2026-06-01", "2026-11-30", "100")]


def codes(claims, evv=GOOD_EVV, auths=GOOD_AUTH):
    ds = make_ds(claims, evv, auths)
    ctx = Context(ds)
    c = ds.history.iloc[0]
    return sorted(f.code for f in run_all(c, ctx))


def test_clean_claim_has_no_findings():
    assert codes(claim()) == []


def test_d01_pending_evv_is_not_verified():
    pending = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:00", "manual_edit_pending")]
    assert codes(claim(), evv=pending) == ["D01"]
    assert codes(claim(), evv=[]) == ["D01"]


def test_d09_northwind_8_minute_rule():
    # 2h07m = 8 units + 7 min -> 8 units; 2h08m -> 9 units
    seven = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:07", "verified")]
    eight = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:08", "verified")]
    assert codes(claim(units=9), evv=seven) == ["D09"]
    assert codes(claim(units=9), evv=eight) == []


def test_d09_harbor_whole_units_only():
    eight = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:08", "verified")]
    auth = [("AUTH1", "PT1", "PY02", "T1019", "2026-06-01", "2026-11-30", "100")]
    assert codes(claim(payer="PY02", units=9, modifier="U2"), evv=eight, auths=auth) == ["D09"]


def test_d03_northwind_limit_changes_on_1_august():
    # DOS 31 Jul: 30-day limit -> 31 days late. DOS 1 Aug: 45-day limit -> fine.
    late = claim(date_of_service="2026-07-10", submitted_date="2026-08-20")
    evv = [("V1", "CG1", "PT1", "T1019", "2026-07-10 08:00", "2026-07-10 10:00", "verified")]
    assert codes(late, evv=evv) == ["D03"]
    ok = claim(date_of_service="2026-08-01", submitted_date="2026-09-10")
    evv2 = [("V1", "CG1", "PT1", "T1019", "2026-08-01 08:00", "2026-08-01 10:00", "verified")]
    assert codes(ok, evv=evv2) == []


def test_d03_harbor_has_no_limit():
    auth = [("AUTH1", "PT1", "PY02", "T1019", "2026-06-01", "2026-11-30", "100")]
    c = claim(payer="PY02", modifier="U2", submitted_date="2026-11-30")
    assert codes(c, auths=auth) == []


def test_d04_harbor_weekend_modifier_from_september():
    auth = [("AUTH1", "PT1", "PY02", "T1019", "2026-06-01", "2026-11-30", "100")]
    # 2026-09-05 is a Saturday: needs U3; 2026-08-08 (also Saturday) still U2.
    sat_sep = claim(payer="PY02", date_of_service="2026-09-05", submitted_date="2026-09-07", modifier="U2")
    evv = [("V1", "CG1", "PT1", "T1019", "2026-09-05 08:00", "2026-09-05 10:00", "verified")]
    assert codes(sat_sep, evv=evv, auths=auth) == ["D04"]
    sat_aug = claim(payer="PY02", date_of_service="2026-08-08", submitted_date="2026-08-10", modifier="U2")
    evv2 = [("V1", "CG1", "PT1", "T1019", "2026-08-08 08:00", "2026-08-08 10:00", "verified")]
    assert codes(sat_aug, evv=evv2, auths=auth) == []


def test_d07_and_d08():
    assert codes(claim(auth_id="")) == ["D07"]
    wrong_patient = [("AUTH1", "PT9", "PY01", "T1019", "2026-06-01", "2026-11-30", "100")]
    assert codes(claim(), auths=wrong_patient) == ["D08"]
    expired = [("AUTH1", "PT1", "PY01", "T1019", "2026-06-01", "2026-07-31", "100")]
    assert codes(claim(), auths=expired) == ["D08"]


def test_d02_uses_remaining_units_after_earlier_paid_claims():
    ds = make_ds(claim(units=8), GOOD_EVV, [("AUTH1", "PT1", "PY01", "T1019", "2026-06-01", "2026-11-30", "20")])
    ctx = Context(ds)
    earlier = clean_claims(claim(claim_id="C0", units=16, date_of_service="2026-08-05")).iloc[0]
    ctx.ledger.record(earlier, paid=True)  # 4 units left
    assert [f.code for f in run_all(ds.history.iloc[0], ctx)] == ["D02"]


def test_d05_duplicate_but_corrected_claim_is_not():
    ds = make_ds(claim(), GOOD_EVV, GOOD_AUTH)
    ctx = Context(ds)
    ctx.ledger.record(clean_claims(claim(claim_id="C0")).iloc[0], paid=False)
    assert [f.code for f in run_all(ds.history.iloc[0], ctx)] == ["D05"]
    corrected = clean_claims(claim(frequency_code=7, original_claim_id="C0")).iloc[0]
    assert run_all(corrected, ctx) == []


def test_d06_harbor_daily_max_counts_paid_units_across_services():
    auth = [("AUTH1", "PT1", "PY02", "T1019", "2026-06-01", "2026-11-30", "200")]
    ds = make_ds(claim(payer="PY02", modifier="U2", units=8), GOOD_EVV, auth)
    ctx = Context(ds)
    other = clean_claims(claim(claim_id="C0", payer="PY02", service_code="T1005", units=28, auth_id="AUTHX")).iloc[0]
    ctx.ledger.record(other, paid=True)  # 28 + 8 = 36 > 32
    assert [f.code for f in run_all(ds.history.iloc[0], ctx)] == ["D06"]


def test_d10_summit_whole_hours_from_july():
    auth = [("AUTH1", "PT1", "PY03", "T1019", "2026-06-01", "2026-11-30", "100")]
    evv = [("V1", "CG1", "PT1", "T1019", "2026-08-10 08:00", "2026-08-10 10:00", "verified")]
    assert codes(claim(payer="PY03", units=7), evv=evv, auths=auth) == ["D10"]
    assert codes(claim(payer="PY03", units=8), evv=evv, auths=auth) == []


def test_precedence_is_payer_specific():
    # D03 + D07 on Northwind: D07 wins. D09 + D07 on Northwind: D09 wins; on Summit: D07 wins.
    ds = make_ds(claim(auth_id="", date_of_service="2026-07-10", submitted_date="2026-09-01"),
                 [("V1", "CG1", "PT1", "T1019", "2026-07-10 08:00", "2026-07-10 10:00", "verified")], GOOD_AUTH)
    v = predict_claim(ds.history.iloc[0], Context(ds))
    assert v.denial_code == "D07" and {f.code for f in v.findings} == {"D03", "D07"}
    assert v.status == "denied"
    from src.rules import Finding
    f9, f7 = Finding("D09", "", "", ""), Finding("D07", "", "", "")
    assert pick_primary("PY01", [f7, f9]).code == "D09"
    assert pick_primary("PY03", [f7, f9]).code == "D07"
