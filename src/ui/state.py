"""Load data and run the rules once per app process; shared by all pages."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import streamlit as st

from src.actions import build_worklist
from src.backtest import run_backtest, summarise
from src.data import Dataset, load_all
from src.predict import Verdict, replay
from src.rules import Context, Ledger


@dataclass
class AppState:
    ds: Dataset
    ctx: Context
    claims: pd.DataFrame              # to-check claims, indexed by claim_id
    verdicts: dict[str, Verdict]      # to-check verdicts by claim_id
    snapshots: dict[str, Ledger]      # ledger each claim was judged against
    worklist: pd.DataFrame
    backtest: pd.DataFrame
    summary: dict


@st.cache_resource(show_spinner="Checking every claim against the payer rules...")
def get_state() -> AppState:
    ds = load_all()
    snapshots: dict[str, Ledger] = {}
    history_v, to_check_v = replay(ds, snapshots=snapshots)
    bt = run_backtest(ds, history_v)
    return AppState(
        ds=ds,
        ctx=Context(ds),
        claims=ds.to_check.set_index("claim_id", drop=False),
        verdicts={v.claim_id: v for v in to_check_v},
        snapshots=snapshots,
        worklist=build_worklist(ds.to_check, to_check_v),
        backtest=bt,
        summary=summarise(bt),
    )


def decisions() -> dict[str, dict]:
    """Reviewer decisions for this browser session (claim_id -> decision)."""
    return st.session_state.setdefault("decisions", {})
