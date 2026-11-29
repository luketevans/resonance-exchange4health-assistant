"""Regression test: the rules must keep scoring well on the claims history.

Thresholds sit just under today's results (see README) so a rules change that
makes things worse fails loudly. D99 ("referred for manual review") is spread at
random (~2% of claims, no feature in the data predicts it) and is excluded.
"""

import pytest

from src.backtest import run_backtest, summarise
from src.data import load_all


@pytest.fixture(scope="module")
def result():
    bt = run_backtest(load_all())
    return bt, summarise(bt)


def test_headline_numbers(result):
    _, s = result
    assert s["status_accuracy"] >= 0.97
    assert s["denial_precision"] >= 0.99  # almost never flags a claim that was paid
    assert s["denial_recall"] >= 0.94
    assert s["exact_match"] >= 0.97


def test_paid_claims_are_almost_never_flagged(result):
    # Today: 1 of 2,731. It is a D02 driven by a to-check claim we predicted
    # would pay, since to-check outcomes are unknown.
    bt, _ = result
    assert ((bt["actual_status"] == "paid") & (bt["pred_status"] == "denied")).sum() <= 2


@pytest.mark.parametrize("code", ["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10"])
def test_per_code_recall(result, code):
    _, s = result
    row = s["per_code"].set_index("code").loc[code]
    assert row["recall"] >= 0.97
