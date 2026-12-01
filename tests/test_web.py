"""Web app: store, suggested fixes and the main user flows (FastAPI TestClient)."""

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.store import Store, apply_edits


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import src.web.app as web
    web._service = None
    web.STORE_PATH = tmp_path_factory.mktemp("store") / "store.json"
    yield TestClient(web.app)
    web._service = None


@pytest.fixture(scope="module")
def svc(client):
    import src.web.app as web
    return web.service()


# ---- store ------------------------------------------------------------------ #
def test_store_records_only_real_changes_and_logs_them(tmp_path):
    s = Store(tmp_path / "s.json")
    original = {"units": 34.0, "modifier": None, "auth_id": "A1", "submitted_date": pd.Timestamp("2026-09-04")}
    assert not s.edit("C1", original, {"units": 34, "auth_id": "A1"}, "u")
    assert s.edit("C1", original, {"units": 32}, "u")
    assert s.edits == {"C1": {"units": 32}}
    assert s.edit("C1", original, {"units": 34}, "u")  # back to original: edit removed
    assert s.edits == {}
    assert [e["kind"] for e in s.events] == ["edit", "edit"]
    assert Store(tmp_path / "s.json").events == s.events  # persisted


def test_apply_edits_does_not_touch_the_source():
    claims = pd.DataFrame({"claim_id": ["C1"], "units": [34.0], "modifier": [None], "auth_id": ["A1"],
                           "submitted_date": [pd.Timestamp("2026-09-04")]})
    out = apply_edits(claims, {"C1": {"units": 32, "submitted_date": "2026-09-01"}})
    assert out.loc[0, "units"] == 32 and out.loc[0, "submitted_date"] == pd.Timestamp("2026-09-01")
    assert claims.loc[0, "units"] == 34


# ---- suggested fixes ---------------------------------------------------------- #
@pytest.mark.parametrize("code", ["D02", "D03", "D04", "D06", "D09", "D10"])
def test_suggested_fix_clears_the_issue(svc, code):
    """Applying the recommended changes must clear the denial they target."""
    ids = [cid for cid, v in svc.verdicts.items() if v.denial_code == code and len(v.findings) == 1]
    if not ids:
        pytest.skip(f"no single-issue {code} claim")
    fixed = 0
    for cid in ids:
        s = svc.suggestion(cid)
        if s and s.changes:
            after = svc.preview(cid, s.changes)
            assert code not in {f.code for f in after.findings}, (cid, s.changes)
            fixed += 1
    assert fixed > 0


def test_suggested_auth_for_missing_auth(svc):
    for cid, v in svc.verdicts.items():
        if v.denial_code == "D07":
            s = svc.suggestion(cid)
            if s and "auth_id" in s.changes:
                assert "D07" not in {f.code for f in svc.preview(cid, s.changes).findings}
                return
    pytest.skip("no D07 claim with an authorization on file")


# ---- pages and flows ----------------------------------------------------------- #
@pytest.mark.parametrize("url", ["/claims", "/claims?tab=ready", "/claims?tab=done",
                                 "/claims?tab=attention&kind=fix", "/activity", "/about"])
def test_pages_render(client, url):
    r = client.get(url)
    assert r.status_code == 200
    assert "Claims Assistant" in r.text


def test_every_claim_page_renders(client, svc):
    for cid in list(svc.claims.index)[:60]:
        assert client.get(f"/claims/{cid}").status_code == 200, cid


def test_fix_save_and_approve_flow(client, svc):
    cid = next(c for c, v in svc.verdicts.items()
               if v.denial_code == "D09" and len(v.findings) == 1 and svc.store.status_of(c) is None)
    units = svc.suggestion(cid).changes["units"]
    c = svc.claims.loc[cid]
    form = {"units": str(units), "modifier": c["modifier"] if isinstance(c["modifier"], str) else "",
            "auth_id": c["auth_id"], "submitted_date": c["submitted_date"].strftime("%Y-%m-%d")}

    preview = client.get(f"/claims/{cid}/edit", params=form)
    assert "passes every rule" in preview.text

    r = client.post(f"/claims/{cid}/save", data=form)
    assert "now passes every rule" in r.text
    assert svc.bucket(cid) == "ready" and svc.store.edits[cid] == {"units": units}

    r = client.post(f"/claims/{cid}/decide", data={"status": "approved", "note": ""})
    assert r.status_code == 200
    assert svc.bucket(cid) == "done"
    assert any(e["claim_id"] == cid for e in svc.store.events)


def test_approving_a_flagged_claim_needs_a_note(client, svc):
    cid = next(c for c, v in svc.verdicts.items() if v.status == "denied" and svc.store.status_of(c) is None)
    r = client.post(f"/claims/{cid}/decide", data={"status": "approved", "note": ""})
    assert "Add a note" in r.text and svc.store.status_of(cid) is None
    client.post(f"/claims/{cid}/decide", data={"status": "approved", "note": "Payer confirmed by phone"})
    assert svc.store.status[cid]["override"] is True


def test_decision_moves_to_next_claim_in_queue(client, svc):
    queue = svc.queue(None)
    cid, expected_next = queue[0], queue[1]
    r = client.post(f"/claims/{cid}/decide", data={"status": "on_hold", "note": ""}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/claims/{expected_next}")


def test_sort_by_billed_amount(client):
    import src.web.app as web
    r = client.get("/claims", params={"tab": "attention", "sort": "amount", "dir": "desc"})
    assert r.status_code == 200
    rows = web.service().list_rows("attention", None, sort="amount", desc=True)
    amounts = [x["amount"] for x in rows]
    assert amounts == sorted(amounts, reverse=True)


def test_reset_clears_edits_and_history(client, svc):
    client.post("/reset")
    assert svc.store.edits == {} and svc.store.status == {} and svc.store.events == []


def test_user_switcher_attributes_actions(client, svc):
    client.cookies.set("user", "Priya Shah")
    cid = next(c for c, v in svc.verdicts.items() if v.status == "denied" and svc.store.status_of(c) is None)
    client.post(f"/claims/{cid}/decide", data={"status": "returned", "note": "Check visit times"})
    assert svc.store.status[cid]["user"] == "Priya Shah"
    page = client.get("/activity", params={"person": "Priya Shah"}).text
    assert cid in page
    client.cookies.set("user", "Not A Member")
    assert "Alex Morgan" in client.get("/claims").text  # unknown names fall back to the default
    client.cookies.delete("user")


def test_chat_endpoint_streams_and_keeps_history(client, svc, monkeypatch):
    import src.web.app as web
    monkeypatch.setattr(web.chat, "ask", lambda ctx, history, q: iter(["Because ", "units exceed EVV."]))
    cid = next(iter(svc.verdicts))
    r = client.post(f"/claims/{cid}/chat", data={"question": "Why?"})
    assert r.text == "Because units exceed EVV."
    page = client.get(f"/claims/{cid}").text
    assert "Because units exceed EVV." in page


def test_daily_max_wording_without_prior_units(svc):
    for v in svc.verdicts.values():
        for f in v.findings:
            if f.code == "D06" and f.evidence["already_paid"] == 0:
                assert "With 0 units" not in f.message and "alone" in f.message
                return
    pytest.skip("no D06 claim with zero prior units")


def test_rule_changes_restore_rules_and_list_direct_effects(client, svc):
    from src.payers import PAYERS, RULE_CHANGES, rules_without
    harbor = PAYERS["PY02"]
    with rules_without(next(c for c in RULE_CHANGES if c.id == "harbor-weekend-u3")):
        assert PAYERS["PY02"].weekend_u3_from is None
    assert PAYERS["PY02"] is harbor
    impact = {i["change"].id: i for i in svc.rule_change_impact()}
    summit = impact["summit-whole-hours"]
    assert summit["at_risk"] and summit["past_denied"] > 0
    assert all("D10" in {f.code for f in svc.verdicts[r["claim_id"]].findings} for r in summit["at_risk"])
    assert impact["northwind-filing-45"]["cleared"]  # the extension rescues some late claims
    assert client.get("/updates").status_code == 200


def test_user_and_agency_switch_are_post_only_and_redirects_stay_on_site(client):
    assert client.get("/set-user", params={"name": "Jordan Reyes"}).status_code == 405
    assert client.get("/set-agency", params={"agency": "A01"}).status_code == 405
    for target in ["//evil.example", "/" + chr(92) + "evil.example", "https://evil.example"]:
        r = client.post("/set-user", data={"name": "Priya Shah", "next": target}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/claims"
    r = client.post("/set-user", data={"name": "Priya Shah", "next": "/activity"}, follow_redirects=False)
    assert r.headers["location"] == "/activity"
    client.cookies.delete("user")


def test_unknown_claim_and_bad_input_give_clean_errors(client):
    assert client.post("/claims/NOPE/decide", data={"status": "approved", "note": "x"}).status_code == 404
    assert client.post("/claims/NOPE/save", data={}).status_code == 404
    assert client.post("/claims/NOPE/chat", data={"question": "hi"}).status_code == 404
    assert client.get("/claims/NOPE/edit").status_code == 404
    cid = "C020321"
    assert client.post(f"/claims/{cid}/decide", data={"status": "bogus"}).status_code == 400
    r = client.post(f"/claims/{cid}/save", data={"units": "²", "submitted_date": "not a date", "auth_id": "A<b>1"},
                    follow_redirects=False)
    assert r.status_code == 303  # unreadable values are ignored, not a server error
    client.post(f"/claims/{cid}/revert")
