"""Chat assistant: context building, offline message, streaming and caching (no real API calls)."""

import pytest

import src.llm as llm
from src.llm import ClaimChat, claim_context


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    from src.store import Store
    from src.web.service import ClaimsService
    return ClaimsService(Store(tmp_path_factory.mktemp("s") / "store.json"))


def test_context_carries_verdict_findings_and_evidence(svc):
    cid = next(c for c, v in svc.verdicts.items() if v.denial_code == "D09")
    ctx = claim_context(svc.claim_view(cid, None))
    assert cid in ctx and "DENIED with code D09" in ctx
    assert "verified minutes support" in ctx and "Suggested fix" in ctx


def test_system_prompt_includes_payer_documents():
    for name in ("PY01_northwind_provider_manual.md", "PY02_harbor_bulletin_2026-08.md", "denial_codes.md"):
        assert name in llm.SYSTEM_PROMPT


def test_offline_message_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm, "ENV_FILE", llm.ENV_FILE.with_name("no-such.env"))
    out = "".join(ClaimChat().ask("ctx", [], "Why?"))
    assert "no ANTHROPIC_API_KEY" in out


class FakeStream:
    def __init__(self, chunks):
        self.text_stream = iter(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return type("M", (), {"stop_reason": "end_turn", "usage": None})()


class FakeClient:
    def __init__(self):
        self.calls = []
        self.messages = self

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return FakeStream(["Units exceed ", "**verified** time."])


def test_streams_uses_haiku_and_caches(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    chat = ClaimChat()
    fake = FakeClient()
    chat._client = fake
    first = "".join(chat.ask("claim facts", [], "Why?"))
    second = "".join(chat.ask("claim facts", [], "Why?"))
    assert first == second == "Units exceed **verified** time."
    assert len(fake.calls) == 1  # second answer came from the cache
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert "claim facts" in call["messages"][-1]["content"]
