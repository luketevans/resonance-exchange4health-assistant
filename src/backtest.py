"""Score the rules engine against claims whose outcome we know.

Each historical claim is judged in submission order. The ledger is advanced with
the payer's *actual* outcome (not our prediction) so one early mistake does not
cascade into later authorization or daily-maximum checks.
"""

from __future__ import annotations

import pandas as pd

from .data import Dataset, load_all
from .predict import in_submission_order, predict_claim
from .rules import Context


def run_backtest(ds: Dataset) -> pd.DataFrame:
    """One row per historical claim: actual vs predicted status and code."""
    ctx = Context(ds)
    rows = []
    for _, c in in_submission_order(ds.history).iterrows():
        v = predict_claim(c, ctx)
        paid = c["status"] == "paid"
        ctx.ledger.record(c, paid=paid)
        rows.append({
            "claim_id": c["claim_id"], "payer": c["payer"], "agency_id": c["agency_id"],
            "actual_status": c["status"], "actual_code": "" if paid else c["denial_code"],
            "pred_status": v.status, "pred_code": v.denial_code or "",
            "billed_amount": c["billed_amount"],
        })
    return pd.DataFrame(rows)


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
    codes = sorted(set(bt["actual_code"]) | set(bt["pred_code"]) - {""})
    per_code = []
    for code in [c for c in codes if c]:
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
