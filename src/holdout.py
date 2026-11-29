"""Held-out check: is the backtest result overfitted?

Two things in the rules engine were learned from the claims history rather than
read from a payer document: the order in which each payer reports denial codes
when a claim breaks several rules, and the start date of Summit's whole-hours
contract term. The main backtest learns and scores on the same claims, which
flatters it.

Here they are learned again from claims with a date of service in June to
August only, then scored on September to November claims the learning never
saw. If the scores hold up, the rules generalise; if they drop, the gap is the
overfitting.

    python -m src.holdout
"""

from __future__ import annotations

from collections import Counter, defaultdict

import pandas as pd

from .data import Dataset, load_all
from .predict import PRECEDENCE, replay

SPLIT = pd.Timestamp("2026-09-01")  # date of service before this = learning set

# Tie-break for code pairs never seen together in the learning set.
FALLBACK_ORDER = ["D01", "D09", "D07", "D08", "D10", "D04", "D02", "D03", "D05", "D06"]


def claim_rules(ds: Dataset) -> pd.DataFrame:
    """Per historical claim: which rules it breaks, and what the payer reported."""
    history_v, _ = replay(ds)
    found = {v.claim_id: frozenset(f.code for f in v.findings) for v in history_v}
    h = ds.history
    return pd.DataFrame({
        "claim_id": h["claim_id"],
        "payer": h["payer"],
        "date_of_service": h["date_of_service"],
        "actual": h["denial_code"].fillna("paid"),
        "found": h["claim_id"].map(found),
    })


def infer_precedence(rows: pd.DataFrame) -> dict[str, list[str]]:
    """For each payer, order codes by which one the payer reported when both were broken."""
    order = {}
    for payer, group in rows.groupby("payer"):
        beats: Counter = Counter()
        codes = set()
        for found, actual in zip(group["found"], group["actual"]):
            codes |= found
            if actual in found and len(found) > 1:
                for other in found - {actual}:
                    beats[(actual, other)] += 1

        # Rank by head-to-head record: +1 for each code it beats more often than it
        # loses to, -1 for the reverse. Deterministic, and robust to the odd
        # inconsistent pair. Ties (incl. pairs never seen together) use the fallback.
        def net_wins(a, beats=beats, codes=codes):
            return sum((beats[(a, b)] > beats[(b, a)]) - (beats[(a, b)] < beats[(b, a)])
                       for b in codes if b != a)

        order[payer] = sorted(codes, key=lambda a: (-net_wins(a), FALLBACK_ORDER.index(a)))
    return order


def infer_summit_start(rows: pd.DataFrame, ds: Dataset) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Last paid and first denied Summit claim billed in part-hours (units not a multiple of 4)."""
    h = ds.history.set_index("claim_id")
    s = rows[rows["payer"] == "PY03"].copy()
    s["units"] = s["claim_id"].map(h["units"])
    s = s[s["units"] % 4 != 0]
    last_paid = s.loc[s["actual"] == "paid", "date_of_service"].max()
    first_denied = s.loc[s["actual"] == "D10", "date_of_service"].min()
    return last_paid, first_denied


def score(rows: pd.DataFrame, precedence: dict[str, list[str]]) -> dict:
    def predict(r):
        if not r["found"]:
            return "paid"
        rank = {c: i for i, c in enumerate(precedence[r["payer"]])}
        return min(r["found"], key=lambda c: rank.get(c, len(rank)))

    pred = rows.apply(predict, axis=1)
    actual = rows["actual"]
    denied_a, denied_p = actual != "paid", pred != "paid"
    return {
        "claims": len(rows),
        "status_accuracy": float(((denied_a) == (denied_p)).mean()),
        "exact_match": float((pred == actual).mean()),
        "exact_match_excl_d99": float((pred == actual)[actual != "D99"].mean()),
        "always_paid_baseline": float((actual == "paid").mean()),
    }


def run(ds: Dataset | None = None) -> dict:
    ds = ds or load_all()
    rows = claim_rules(ds)
    learn, test = rows[rows["date_of_service"] < SPLIT], rows[rows["date_of_service"] >= SPLIT]
    learned = infer_precedence(learn)
    last_paid, first_denied = infer_summit_start(learn, ds)
    return {
        "learn_claims": len(learn),
        "test_claims": len(test),
        "learned_precedence": learned,
        "summit_last_paid": last_paid,
        "summit_first_denied": first_denied,
        "test_with_learned": score(test, learned),
        "test_with_full": score(test, PRECEDENCE),
        "learn_with_learned": score(learn, learned),
    }


if __name__ == "__main__":
    r = run()
    print(f"Learned from {r['learn_claims']} claims (DOS Jun-Aug); tested on {r['test_claims']} (DOS Sep-Nov)\n")
    for payer, order in r["learned_precedence"].items():
        print(f"  {payer} order learned: {' > '.join(order)}")
    print("  (codes that never occur together on one claim can sit in any order without effect)")
    print(f"\n  Summit whole-hours term: last part-hour claim paid {r['summit_last_paid']:%d %b}, "
          f"first denied {r['summit_first_denied']:%d %b}")
    for label, key in [("Learning set (Jun-Aug)", "learn_with_learned"),
                       ("Held-out set (Sep-Nov)", "test_with_learned")]:
        s = r[key]
        print(f"\n{label}: paid/denied {s['status_accuracy']:.1%}, exact code {s['exact_match']:.1%}, "
              f"exact code excluding D99 {s['exact_match_excl_d99']:.1%} "
              f"(always-paid baseline {s['always_paid_baseline']:.1%})")
    full = r["test_with_full"]
    print(f"\nHeld-out set scored with the order learned from all months instead: exact code "
          f"{full['exact_match']:.1%} (excluding D99 {full['exact_match_excl_d99']:.1%})")
