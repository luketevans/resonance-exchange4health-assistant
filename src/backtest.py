"""Score the rules engine against claims whose outcome we know.

Uses ``predict.replay``: history and to-check claims are judged on one
submission timeline. Historical claims advance the ledger with the payer's
*actual* outcome (so one early mistake cannot cascade); to-check claims, which
also draw down authorizations, advance it with our prediction.
"""

from __future__ import annotations

import pandas as pd

from .data import Dataset, load_all
from .predict import replay


def run_backtest(ds: Dataset, history_verdicts=None) -> pd.DataFrame:
    """One row per historical claim: actual vs predicted status and code.

    Pass ``history_verdicts`` from an earlier ``replay`` to avoid running it twice.
    """
    history_v = history_verdicts if history_verdicts is not None else replay(ds)[0]
    pred = pd.DataFrame(
        [{"claim_id": v.claim_id, "pred_status": v.status, "pred_code": v.denial_code or ""}
         for v in history_v]
    )
    h = ds.history
    actual = pd.DataFrame({
        "claim_id": h["claim_id"], "payer": h["payer"], "agency_id": h["agency_id"],
        "actual_status": h["status"],
        "actual_code": h["denial_code"].fillna(""),
        "billed_amount": h["billed_amount"],
    })
    return actual.merge(pred, on="claim_id", validate="one_to_one")


def summarise(bt: pd.DataFrame) -> dict:
    """Headline numbers plus per-code precision/recall."""
    denied_actual = bt["actual_status"] == "denied"
    denied_pred = bt["pred_status"] == "denied"
    tp = (denied_actual & denied_pred).sum()
    result = {
        "claims": len(bt),
        "status_accuracy": float((bt["actual_status"] == bt["pred_status"]).mean()),
        "denial_precision": float(tp / max(denied_pred.sum(), 1)),
        "denial_recall": float(tp / max(denied_actual.sum(), 1)),
        "exact_match": float(((bt["actual_status"] == bt["pred_status"])
                              & (bt["actual_code"] == bt["pred_code"])).mean()),
    }
    codes = sorted((set(bt["actual_code"]) | set(bt["pred_code"])) - {""})
    per_code = []
    for code in codes:
        a, p = bt["actual_code"] == code, bt["pred_code"] == code
        hit = (a & p).sum()
        per_code.append({"code": code, "actual": int(a.sum()), "predicted": int(p.sum()),
                         "correct": int(hit),
                         "precision": hit / p.sum() if p.sum() else float("nan"),
                         "recall": hit / a.sum() if a.sum() else float("nan")})
    result["per_code"] = pd.DataFrame(per_code)
    return result


if __name__ == "__main__":
    bt = run_backtest(load_all())
    s = summarise(bt)
    per_code = s.pop("per_code")
    for k, v in s.items():
        print(f"{k:18s} {v:.3f}" if isinstance(v, float) else f"{k:18s} {v}")
    print(per_code.round(3).to_string(index=False))
