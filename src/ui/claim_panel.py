"""Detail panel for one claim: verdict, evidence, what-if and reviewer decision."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from src.actions import D99_BASE_RATE, DENIAL_CODES, SERVICE_NAMES, action_for
from src.payers import PAYERS
from src.predict import Verdict, recheck
from src.ui.state import AppState, decisions

MODIFIERS = ["(none)", "U1", "U2", "U3"]


def render(state: AppState, claim_id: str) -> None:
    c = state.claims.loc[claim_id]
    v = state.verdicts[claim_id]
    payer = PAYERS[c["payer"]]

    st.markdown(f"### {claim_id}")
    st.caption(f"{payer.name} · Agency {c['agency_id']} · Patient {c['patient_id']}")

    service = SERVICE_NAMES.get(c["service_code"], c["service_code"])
    modifier = f" ({c['modifier']})" if pd.notna(c["modifier"]) else ""
    st.markdown(f"**{service}** {c['service_code']}{modifier} · **{c['date_of_service']:%a %d %b %Y}** · "
                f"**{int(c['units'])} units** ({int(c['units']) * 15} min) · **${c['billed_amount']:,.2f}**")

    _verdict(v)

    evidence, whatif, decide = st.tabs(["Evidence", "What-if", "Decision"])
    with evidence:
        _evidence(state, c)
    with whatif:
        _what_if(state, c)
    with decide:
        _decision(claim_id, v)


def _verdict(v: Verdict) -> None:
    action = action_for(v)
    if v.primary is None:
        st.success(f"{action.icon} **Ready to submit.** It passes every payer rule we check.")
        st.caption(f"About {D99_BASE_RATE:.0%} of claims are referred for manual review (D99) "
                   "for reasons the data does not show, so no claim is a certainty.")
        return
    show = st.warning if action.key in ("deadline", "hold") else st.error
    show(f"{action.icon} **{action.label}:** {v.primary.title}\n\n{v.primary.message}")
    st.info(f"**Suggested fix:** {v.primary.fix}")
    for f in v.also_broken:
        st.markdown(f"**Also needs attention: {f.title}.** {f.message} *Fix:* {f.fix}")
    st.caption(f"Expected denial code {v.denial_code}: {DENIAL_CODES[v.denial_code]}. "
               f"Rule source: {v.primary.evidence.get('rule', 'n/a')}")


# --------------------------------------------------------------------------- #
def _evidence(state: AppState, c) -> None:
    ds, payer = state.ds, PAYERS[c["payer"]]
    snap = state.snapshots[c["claim_id"]]

    st.markdown("**Visit verification (EVV)**")
    visits = ds.evv[(ds.evv["patient_id"] == c["patient_id"])
                    & (ds.evv["service_code"] == c["service_code"])
                    & (ds.evv["visit_date"] == c["date_of_service"])]
    if visits.empty:
        st.write("No visit recorded for this patient, service and date.")
    else:
        badge = {"verified": "✅ verified", "rejected": "❌ rejected",
                 "manual_edit_pending": "⏳ manual edit pending"}
        lines = [f"- {v['clock_in']:%H:%M} to {v['clock_out']:%H:%M} · {v['minutes']:.0f} min · "
                 f"{badge.get(v['verification_status'], v['verification_status'])} · "
                 f"caregiver {v['caregiver_id']}" for _, v in visits.iterrows()]
        st.markdown("\n".join(lines))
        verified = visits.loc[visits["verification_status"] == "verified", "minutes"].sum()
        supported = payer.supported_units(verified)
        st.write(f"{verified:.0f} verified minutes support **{supported} units** "
                 f"({'8-minute rule' if payer.rounding == '8_minute' else 'whole 15-minute units only'}); "
                 f"claim bills {int(c['units'])}.")

    st.markdown("**Authorization**")
    if pd.isna(c["auth_id"]):
        st.write("No authorization number on the claim.")
    elif c["auth_id"] not in state.ctx.auths.index:
        st.write(f"{c['auth_id']} is not in the authorization records.")
    else:
        auth = state.ctx.auths.loc[c["auth_id"]]
        granted, used = auth["units_authorized"], snap.auth_used.get(c["auth_id"], 0.0)
        remaining = max(granted - used, 0)
        st.write(f"{c['auth_id']} · {auth['service_code']} for {auth['patient_id']} · "
                 f"{auth['start_date']:%d %b} to {auth['end_date']:%d %b %Y}")
        st.progress(min(used / granted, 1.0) if granted else 1.0,
                    text=f"{int(used)} of {int(granted)} units used before this claim; "
                         f"{int(remaining)} left, claim needs {int(c['units'])}")

    st.markdown("**Filing deadline**")
    limit = payer.filing_limit_days(c["date_of_service"])
    if limit is None:
        st.write(f"{payer.name} has no timely filing limit.")
    else:
        deadline = c["date_of_service"] + pd.Timedelta(days=limit)
        days = (c["submitted_date"] - c["date_of_service"]).days
        st.write(f"Limit {limit} days, so submit by **{deadline:%d %b %Y}**. "
                 f"Planned submission {c['submitted_date']:%d %b %Y} ({days} days).")

    if payer.daily_max_units:
        already = snap.day_paid_units.get((c["patient_id"], c["date_of_service"]), 0)
        st.markdown("**Daily maximum**")
        st.write(f"{int(already)} units already paid for this patient that day; "
                 f"this claim brings it to {int(already + c['units'])} of {payer.daily_max_units}.")


# --------------------------------------------------------------------------- #
def _what_if(state: AppState, c) -> None:
    st.caption("Try a correction and re-check it against the same payer rules. "
               "Nothing is changed or submitted.")
    cid = c["claim_id"]
    with st.form(f"whatif-{cid}", border=False):
        col1, col2 = st.columns(2)
        units = col1.number_input("Units", min_value=1, max_value=96, value=int(c["units"]))
        current_mod = c["modifier"] if pd.notna(c["modifier"]) else "(none)"
        modifier = col2.selectbox("Modifier", MODIFIERS, index=MODIFIERS.index(current_mod))
        auth_id = col1.text_input("Authorization number",
                                  value=c["auth_id"] if pd.notna(c["auth_id"]) else "")
        submitted = col2.date_input("Submission date", value=c["submitted_date"].date())
        go = st.form_submit_button("Re-check", type="primary")
    if not go:
        return
    edited = c.copy()
    edited["units"] = units
    edited["modifier"] = None if modifier == "(none)" else modifier
    edited["auth_id"] = auth_id.strip().upper() or pd.NA
    edited["submitted_date"] = pd.Timestamp(submitted)
    result = recheck(edited, state.ctx, state.snapshots[cid])
    if result.primary is None:
        st.success("✅ With these changes the claim passes every rule we check.")
    else:
        st.error(f"Still expected to be denied ({result.denial_code}): "
                 f"{result.primary.title}. {result.primary.message}")
        st.info(f"**Next fix:** {result.primary.fix}")


# --------------------------------------------------------------------------- #
DECISIONS = {
    "accept": "✅ Accept suggestion",
    "return": "↩️ Send back to preparer",
    "override": "⚠️ Override: submit as is",
}


def _decision(claim_id: str, v: Verdict) -> None:
    store = decisions()
    current = store.get(claim_id)
    if current:
        st.success(f"Decision recorded: **{DECISIONS[current['decision']]}** "
                   f"at {current['time']:%H:%M}" + (f". Note: {current['note']}" if current["note"] else ""))
    st.caption("The assistant only suggests. A person decides what happens to each claim, "
               "and every decision is recorded.")
    with st.form(f"decide-{claim_id}", border=False):
        choice = st.radio("Decision", list(DECISIONS), format_func=DECISIONS.get,
                          index=0 if v.primary else 2, horizontal=True, label_visibility="collapsed")
        note = st.text_input("Note (optional)", placeholder="e.g. coordinator confirmed visit times")
        if st.form_submit_button("Record decision"):
            store[claim_id] = {"decision": choice, "note": note.strip(), "time": datetime.now(),
                               "predicted": v.denial_code or "paid"}
            st.rerun()
