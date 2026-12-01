"""Rule updates drafted by Claude: validation, preview, approval and undo (no API calls)."""

from datetime import date

import pandas as pd
import pytest

from src.payers import PAYERS, RuleUpdate, apply_updates
from src.rule_drafts import ProposedChange, to_update
from src.store import Store


def change(**kw):
    base = dict(payer_id="PY03", kind="filing_limit_days", effective_from="2026-10-01", summary="s", quote="q")
    base.update(kw)
    return ProposedChange(**base)


def test_validation_accepts_good_and_rejects_bad_proposals():
    u, problem = to_update(change(days=90), "doc")
    assert problem is None and u.value == {"days": 90} and u.effective_from == date(2026, 10, 1)
    assert to_update(change(days=5000), "doc")[0] is None
    assert to_update(change(effective_from="next month", days=90), "doc")[0] is None
    assert to_update(change(kind="required_modifier", modifier="U3"), "doc")[0] is None  # missing service/days
    u, _ = to_update(change(payer_id="PY02", kind="daily_max_units", units=28), "doc")
    assert u.value == {"units": 28}


def test_quote_must_appear_in_the_bulletin_and_payer_must_match():
    bulletin = "Summit Care Partners: from 1 October 2026 claims must be received within **90 calendar days**."
    ok, _ = to_update(change(quote="claims must be received within 90 calendar days"), "doc", bulletin, "PY03")
    assert ok is not None  # markdown and punctuation differences do not matter
    u, problem = to_update(change(quote="claims may be filed within 120 days"), "doc", bulletin, "PY03")
    assert u is None and "does not appear" in problem
    u, problem = to_update(change(quote=""), "doc", bulletin, "PY03")
    assert u is None
    u, problem = to_update(change(payer_id="PY02", quote="received within 90 calendar days"), "doc", bulletin, "PY03")
    assert u is None and "PY02" in problem


def test_updates_apply_only_from_their_date_and_can_be_removed():
    apply_updates([RuleUpdate("t", "PY03", "filing_limit_days", date(2026, 10, 1), {"days": 90}, "s", "doc")])
    try:
        assert PAYERS["PY03"].filing_limit_days(pd.Timestamp("2026-09-30")) == 60
        assert PAYERS["PY03"].filing_limit_days(pd.Timestamp("2026-10-01")) == 90
    finally:
        apply_updates([])
    assert PAYERS["PY03"].filing_limit_days(pd.Timestamp("2026-10-01")) == 60


def test_weekend_modifier_update_leaves_weekdays_alone():
    apply_updates([RuleUpdate("m", "PY02", "required_modifier", date(2026, 11, 1),
                              {"service_code": "T1005", "modifier": "U1", "applies_on": "weekends"}, "s", "doc")])
    try:
        assert PAYERS["PY02"].required_modifier("T1005", pd.Timestamp("2026-11-07")) == "U1"  # Saturday
        assert PAYERS["PY02"].required_modifier("T1005", pd.Timestamp("2026-11-09")) is None  # Monday
    finally:
        apply_updates([])


@pytest.fixture()
def svc(tmp_path):
    from src.web.service import ClaimsService
    s = ClaimsService(Store(tmp_path / "store.json"))
    yield s
    apply_updates([])


def test_preview_recognises_a_rule_already_in_force(svc):
    real = RuleUpdate("r", "PY02", "required_modifier", date(2026, 9, 1),
                      {"service_code": "T1019", "modifier": "U3", "applies_on": "weekends"}, "s", "doc")
    p = svc.preview_update(real)
    assert p["no_change"] and not p["newly_denied"] and not p["newly_ok"]


def test_preview_flags_a_change_past_outcomes_contradict(svc):
    fake = RuleUpdate("f", "PY03", "filing_limit_days", date(2026, 10, 1), {"days": 90}, "s", "doc")
    p = svc.preview_update(fake)
    assert p["newly_ok"] and p["history_changed"] > 0 and p["history_agree"] == 0


def test_approve_then_undo_rechecks_claims_and_logs(svc):
    upd = RuleUpdate("a", "PY02", "daily_max_units", date(2026, 11, 1), {"units": 20}, "Harbor cap 20", "doc")
    before = sum(v.status == "denied" for v in svc.verdicts.values())
    svc.proposals[upd.id] = upd
    svc.approve_update(upd.id, "Jordan Reyes")
    after = sum(v.status == "denied" for v in svc.verdicts.values())
    assert after > before
    assert Store(svc.store.path).approved_updates()[0].value == {"units": 20}  # persisted
    svc.revoke_update(upd.id, "Jordan Reyes")
    assert sum(v.status == "denied" for v in svc.verdicts.values()) == before
    kinds = [e["kind"] for e in svc.store.events]
    assert kinds == ["rule_approved", "rule_revoked"]


def test_draft_page_renders_proposals(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    import src.web.app as web
    web._service = None
    monkeypatch.setattr(web, "STORE_PATH", tmp_path / "s.json")
    upd = RuleUpdate("d", "PY03", "filing_limit_days", date(2026, 10, 1), {"days": 90}, "Summit 90 days", "doc", "quote")
    usage = type("U", (), {"input_tokens": 2000, "output_tokens": 200})()
    monkeypatch.setattr(web, "read_bulletin", lambda text, source: {
        "payer_id": "PY03", "updates": [upd], "unchanged": [], "unsupported": ["Needs a care plan field"],
        "questions": [], "problems": [], "usage": usage})
    client = TestClient(web.app)
    r = client.post("/updates/draft", data={"text": "bulletin", "source": "doc"})
    assert r.status_code == 200
    assert "Summit 90 days" in r.text and "Needs a developer" in r.text and "Filing limit 60 days" in r.text
    r = client.post("/updates/approve", data={"update_id": "d"})
    assert "Approved" in r.text or r.status_code == 200
    assert web.service().store.approved_updates()[0].id == "d"
    web.service().reset()
    web._service = None
