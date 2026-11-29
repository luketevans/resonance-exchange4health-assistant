"""How well the rules predict real payer decisions (backtest on claims history)."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from src.actions import DENIAL_CODES
from src.payers import PAYERS
from src.ui.state import get_state


def render() -> None:
    state = get_state()
    s, bt = state.summary, state.backtest

    st.title("How accurate is it?")
    st.caption(f"We ran every one of the {s['claims']:,} past claims through the same rules and "
               "compared the prediction with what the payer actually did.")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Paid or denied correct", f"{s['status_accuracy']:.1%}", border=True)
    k2.metric("Exact denial code correct", f"{s['exact_match']:.1%}", border=True)
    false_alarms = int(((bt["actual_status"] == "paid") & (bt["pred_status"] == "denied")).sum())
    paid = int((bt["actual_status"] == "paid").sum())
    k3.metric("Paid claims wrongly flagged", f"{false_alarms} of {paid:,}", border=True)
    k4.metric("Denials caught", f"{s['denial_recall']:.1%}", border=True)

    st.subheader("By denial reason")
    pc = s["per_code"].copy()
    pc["reason"] = pc["code"].map(DENIAL_CODES)
    st.dataframe(
        pc[["code", "reason", "actual", "predicted", "correct", "recall", "precision"]],
        hide_index=True, width="stretch",
        column_config={
            "code": "Code", "reason": st.column_config.TextColumn("Reason", width="large"),
            "actual": "Real denials", "predicted": "We predicted", "correct": "Correct",
            "recall": st.column_config.ProgressColumn("Caught", format="percent", min_value=0, max_value=1),
            "precision": st.column_config.NumberColumn("Precision", format="percent"),
        },
    )

    st.subheader("What it gets wrong, and why")
    misses = bt[(bt["actual_code"] != bt["pred_code"])]
    table = (misses.assign(actual=misses["actual_code"].replace("", "paid"),
                           predicted=misses["pred_code"].replace("", "paid"))
             .groupby(["actual", "predicted"]).size().rename("claims").reset_index())
    st.dataframe(table, hide_index=True)
    st.markdown(
        "- **D99 (referred for manual review)** hits about 2% of claims across every payer, "
        "agency and service, with nothing in the data that predicts it. We do not guess it; "
        "the app shows it as a baseline risk instead.\n"
        "- Where a claim breaks Summit's whole-hours rule but was sent to manual review "
        "instead, we predict D10. The claim is still denied, so the paid/denied call is right.\n"
        "- The single paid claim we flagged depends on a not-yet-submitted claim we expected "
        "to be paid first, so its authorization balance is an estimate."
    )

    st.subheader("Where the rules come from")
    st.caption("Every check cites the payer document it comes from. Items marked INFERRED "
               "were worked out from the claims history and should be confirmed with the payer.")
    for p in PAYERS.values():
        with st.expander(p.name):
            st.table(pd.DataFrame({"Rule": list(p.sources), "Source": list(p.sources.values())}))
    st.caption("Also INFERRED: which denial code a payer reports when a claim breaks several rules "
               "(from claims that broke two or more).")
