"""Learned rules must hold up on months they were not learned from."""

from src import holdout


def test_rules_learned_on_jun_aug_hold_on_sep_nov():
    r = holdout.run()
    test = r["test_with_learned"]
    assert test["status_accuracy"] >= 0.97
    assert test["exact_match_excl_d99"] >= 0.99
    # The learned Summit start must bracket the date the rules use (1 July 2026).
    assert r["summit_last_paid"] < holdout.pd.Timestamp("2026-07-01") <= r["summit_first_denied"]
