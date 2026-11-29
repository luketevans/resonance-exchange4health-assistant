"""Exchange4Health claims assistant. Run from the repo root:

    streamlit run src/app.py
"""

import sys
from pathlib import Path

# Streamlit runs this file as a script; make the repo root importable so the
# app can use the same `src.*` modules as the tests.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402

from src.ui import accuracy, worklist  # noqa: E402
from src.ui.state import decisions  # noqa: E402

st.set_page_config(page_title="Claims Assistant", page_icon="🩺", layout="wide")

page = st.navigation([
    st.Page(worklist.render, title="Worklist", icon="📋", url_path="worklist", default=True),
    st.Page(accuracy.render, title="How accurate is it?", icon="📊", url_path="accuracy"),
])

with st.sidebar:
    st.markdown("**Claims Assistant**")
    st.caption("Checks each claim against its payer's rules before submission, "
               "predicts denials and suggests the fix. Suggestions only: "
               "a person decides every claim.")
    if decisions():
        st.caption(f"{len(decisions())} decisions recorded this session.")

page.run()
