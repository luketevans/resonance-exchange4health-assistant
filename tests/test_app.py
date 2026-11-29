"""Smoke tests for the Streamlit UI, run headless with Streamlit's AppTest."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.actions import build_worklist
from src.data import load_all
from src.predict import replay

APP = str(Path(__file__).resolve().parent.parent / "src" / "app.py")


@pytest.fixture(scope="module")
def worklist():
    ds = load_all()
    _, verdicts = replay(ds)
    return build_worklist(ds.to_check, verdicts), {v.claim_id: v for v in verdicts}


def open_claim(claim_id: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.session_state["selected_claim"] = claim_id
    at.run()
    assert not at.exception, at.exception
    return at


def test_worklist_loads_without_a_claim_selected():
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    assert at.title[0].value == "Claims worklist"


def _accuracy_page():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path.cwd()))
    from src.ui import accuracy
    accuracy.render()


def test_accuracy_page_loads():
    at = AppTest.from_function(_accuracy_page, default_timeout=120).run()
    assert not at.exception, at.exception
    assert at.title[0].value == "How accurate is it?"


@pytest.mark.parametrize("action", ["fix", "deadline", "hold", "duplicate", "ready"])
def test_detail_panel_renders_for_every_action(worklist, action):
    wl, _ = worklist
    claim_id = wl[wl["action"] == action]["claim_id"].iloc[0]
    at = open_claim(claim_id)
    banners = [e.value for e in at.success] + [e.value for e in at.error] + [e.value for e in at.warning]
    assert banners, "verdict banner missing"


def test_what_if_reducing_units_clears_a_d09(worklist):
    wl, verdicts = worklist
    candidates = [cid for cid in wl[wl["denial_code"] == "D09"]["claim_id"]
                  if len(verdicts[cid].findings) == 1]
    claim_id = candidates[0]
    supported = verdicts[claim_id].primary.evidence["supported_units"]
    at = open_claim(claim_id)
    at.number_input[0].set_value(supported)
    next(b for b in at.button if b.label == "Re-check").click()
    at.run()
    assert not at.exception
    assert any("passes every rule" in s.value for s in at.success)
