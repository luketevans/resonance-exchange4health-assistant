"""Regression test: the rules must keep scoring well on the claims history.

Thresholds sit just under today's results (see README) so a rules change that
makes things worse fails loudly. D99 ("referred for manual review") and part of
D02 are not predictable from the data pack and are excluded from the bar.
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
    assert s["denial_recall"] >= 0.92
    assert s["exact_match"] >= 0.97


def test_no_paid_claim_is_flagged(result):
    bt, _ = result
    assert ((bt["actual_status"] == "paid") & (bt["pred_status"] == "denied")).sum() == 0


@pytest.mark.parametrize("code", ["D01", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10"])
def test_per_code_recall(result, code):
    _, s = result
    row = s["per_code"].set_index("code").loc[code]
    # D09/D10 have a few misses where the payer reported D99 instead
    assert row["recall"] >= 0.94
