"""Worklist: every claim due for submission, grouped by what to do with it."""

from __future__ import annotations

import streamlit as st

from src.actions import ACTIONS
from src.ui import claim_panel
from src.ui.state import decisions, get_state


def render() -> None:
    state = get_state()
    wl = state.worklist.copy()
    done = decisions()
    wl["reviewed"] = wl["claim_id"].isin(done)

    st.title("Claims worklist")
    st.caption("Every claim due for submission, checked against each payer's rules before it goes out.")

    at_risk = wl[wl["action"] != "ready"]
    fixable = wl["action"].isin(["fix", "deadline"]).sum()
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Claims to check", f"{len(wl)}", f"{len(done)} reviewed", delta_color="off", delta_arrow="off", border=True)
    k2.metric("Likely to be denied", f"{len(at_risk)}", f"{len(at_risk) / len(wl):.0%} of claims",
              delta_color="off", delta_arrow="off", border=True)
    k3.metric("Value at risk", f"${at_risk['billed_amount'].sum():,.0f}", border=True)
    k4.metric("Fixable before submission", f"{fixable}", border=True)

    # ---- filters ---------------------------------------------------------- #
    counts = wl["action"].value_counts()
    options = ["all"] + list(ACTIONS)

    def label(key: str) -> str:
        if key == "all":
            return f"All ({len(wl)})"
        a = ACTIONS[key]
        return f"{a.icon} {a.short} ({counts.get(key, 0)})"

    action = st.segmented_control("Show", options, format_func=label, default="all",
                                  label_visibility="collapsed") or "all"
    f1, f2, f3 = st.columns([2, 2, 3])
    agencies = f1.multiselect("Agency", sorted(wl["agency_id"].unique()), placeholder="All agencies")
    payers = f2.multiselect("Payer", sorted(wl["payer_name"].unique()), placeholder="All payers")
    search = f3.text_input("Search", placeholder="Claim or patient ID", label_visibility="visible")

    view = wl
    if action != "all":
        view = view[view["action"] == action]
    if agencies:
        view = view[view["agency_id"].isin(agencies)]
    if payers:
        view = view[view["payer_name"].isin(payers)]
    if search.strip():
        q = search.strip().upper()
        view = view[view["claim_id"].str.contains(q) | view["patient_id"].str.contains(q)]
    view = view.reset_index(drop=True)

    if action != "all":
        st.caption(f"**{ACTIONS[action].label}.** {ACTIONS[action].help}")

    # ---- master / detail ---------------------------------------------------- #
    left, right = st.columns([11, 9], gap="large")
    with left:
        table_key = f"wl-{action}-{','.join(agencies)}-{','.join(payers)}-{search}"
        event = st.dataframe(
            view[["reviewed", "action_short", "claim_id", "agency_id", "payer_name", "service",
                  "date_of_service", "units", "billed_amount", "issue"]],
            key=table_key, on_select="rerun", selection_mode="single-row",
            hide_index=True, width="stretch", height=620,
            column_config={
                "reviewed": st.column_config.CheckboxColumn("✓", width=40, help="Decision recorded"),
                "action_short": st.column_config.TextColumn("Action", width="small"),
                "claim_id": st.column_config.TextColumn("Claim"),
                "agency_id": st.column_config.TextColumn("Agency", width="small"),
                "payer_name": st.column_config.TextColumn("Payer"),
                "service": st.column_config.TextColumn("Service"),
                "date_of_service": st.column_config.DateColumn("Date", format="D MMM"),
                "units": st.column_config.NumberColumn("Units", width="small"),
                "billed_amount": st.column_config.NumberColumn("Billed", format="$%.2f"),
                "issue": st.column_config.TextColumn("Issue", width="medium"),
            },
        )
        st.caption(f"{len(view)} claims shown. Click a row to review it.")
        rows = event.selection.rows if event else []
        if rows:
            st.session_state["selected_claim"] = view.loc[rows[0], "claim_id"]

    with right:
        selected = st.session_state.get("selected_claim")
        with st.container(border=True, height=780):
            if selected is None:
                st.markdown("#### Select a claim")
                st.write("Click any row to see whether it will be paid, why, "
                         "the evidence behind it and how to fix it.")
            else:
                claim_panel.render(state, selected)
