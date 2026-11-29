"""Turn rule findings into a single verdict per claim.

A claim can break several rules but the payer reports only one denial code.
``PRECEDENCE`` is the order in which each payer reports them. It is INFERRED
from the claims history (claims that broke two or more rules and which code
the payer reported); it is not in any payer document. The inference is checked
by tests/test_backtest.py.

Claims are processed in submission order because paid claims draw down
authorizations and daily maximums for the claims that follow.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

import pandas as pd

from .data import Dataset, load_all
from .rules import Context, Finding, Ledger, run_all

# First code in the list that a claim breaks is the one reported.
PRECEDENCE: dict[str, list[str]] = {
    "PY01": ["D01", "D09", "D07", "D08", "D02", "D03", "D05"],
    "PY02": ["D01", "D09", "D07", "D08", "D04", "D05", "D06", "D02"],
    "PY03": ["D01", "D07", "D08", "D10", "D09", "D02", "D03", "D05"],
}


@dataclass
class Verdict:
    claim_id: str
    status: str                 # "paid" | "denied"
    denial_code: str | None
    primary: Finding | None     # the finding behind denial_code
    findings: list[Finding] = field(default_factory=list)  # everything broken

    @property
    def also_broken(self) -> list[Finding]:
        return [f for f in self.findings if f is not self.primary]


def pick_primary(payer: str, findings: list[Finding]) -> Finding | None:
    if not findings:
        return None
    order = PRECEDENCE[payer]
    rank = {code: i for i, code in enumerate(order)}
    return min(findings, key=lambda f: rank.get(f.code, len(order)))


def predict_claim(c, ctx: Context) -> Verdict:
    findings = run_all(c, ctx)
    primary = pick_primary(c["payer"], findings)
    if primary is None:
        return Verdict(c["claim_id"], "paid", None, None, [])
    return Verdict(c["claim_id"], "denied", primary.code, primary, findings)


def in_submission_order(claims: pd.DataFrame) -> pd.DataFrame:
    return claims.sort_values(["submitted_date", "claim_id"]).reset_index(drop=True)


def replay(
    ds: Dataset, snapshots: dict[str, Ledger] | None = None
) -> tuple[list[Verdict], list[Verdict]]:
    """Judge every claim, history and to-check, on one submission timeline.

    The two files overlap in time (submission dates interleave), and claims in
    either file draw down the same authorizations. So both are replayed in
    submission order: an adjudicated claim advances the ledger with its *real*
    outcome; a to-check claim advances it with our *prediction*. Each claim is
    judged only against what was submitted before it.

    Returns (history verdicts, to-check verdicts). History verdicts are what the
    backtest scores. If ``snapshots`` is given it is filled with the ledger state
    each to-check claim was judged against (used by ``recheck``).
    """
    timeline = pd.concat(
        [ds.history.assign(_checking=False), ds.to_check.assign(_checking=True)],
        ignore_index=True,
    )
    ctx = Context(ds)
    history_v, to_check_v = [], []
    for c in in_submission_order(timeline).to_dict("records"):
        if c["_checking"] and snapshots is not None:
            snapshots[c["claim_id"]] = ctx.ledger.snapshot_for(c)
        v = predict_claim(c, ctx)
        if c["_checking"]:
            ctx.ledger.record(c, paid=v.status == "paid")
            to_check_v.append(v)
        else:
            ctx.ledger.record(c, paid=c["status"] == "paid")
            history_v.append(v)
    return history_v, to_check_v


def recheck(claim, ctx: Context, snapshot: Ledger) -> Verdict:
    """Judge an edited claim against the state the original was judged on."""
    local = copy.copy(ctx)
    local.ledger = snapshot
    return predict_claim(claim, local)


def predict_all(ds: Dataset) -> list[Verdict]:
    """Verdicts for the claims not yet submitted, in submission order."""
    return replay(ds)[1]


def write_predictions(path: str = "predictions.csv") -> pd.DataFrame:
    verdicts = predict_all(load_all())
    out = pd.DataFrame(
        [{"claim_id": v.claim_id, "status": v.status, "denial_code": v.denial_code or ""}
         for v in verdicts]
    ).sort_values("claim_id")
    out.to_csv(path, index=False)
    return out


if __name__ == "__main__":
    out = write_predictions()
    print(out["status"].value_counts().to_string())
    print(out["denial_code"].replace("", "paid").value_counts().to_string())
