"""Claim assistant chat (Claude Haiku 5.5).

The model never decides whether a claim is paid. It is given the rules engine's
findings, the evidence and the payer's own documents, and answers questions
about them in plain English: why a claim will be denied, what to change, how to
explain it to the person who prepared it.

Cost control: one call per question (never per claim in bulk), low effort,
and identical questions on an unchanged claim are answered from a cache.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from .actions import DENIAL_CODES, SERVICE_NAMES
from .payers import PAYERS

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # git-ignored; holds ANTHROPIC_API_KEY
load_dotenv(ENV_FILE)

MODEL = "claude-haiku-5-5"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"

SUGGESTED_QUESTIONS = [
    "Why will this claim be denied?",
    "What exactly should I change?",
    "Draft a short note to the person who prepared this claim.",
]


def _payer_documents() -> str:
    """Every payer manual and bulletin, plus the shared billing guide and codes."""
    parts = []
    for name in ("billing_basics.md", "denial_codes.md"):
        parts.append(f"<document name=\"{name}\">\n{(DATA_DIR / name).read_text(encoding='utf-8')}\n</document>")
    for path in sorted((DATA_DIR / "payers").glob("*.md")):
        parts.append(f"<document name=\"{path.name}\">\n{path.read_text(encoding='utf-8')}\n</document>")
    return "\n\n".join(parts)


SYSTEM_PROMPT = f"""You are the claims assistant inside Exchange4Health's billing tool. You help billing staff at
home care agencies understand individual claims before they are submitted to the payer.

How the tool works, so you can explain it:
- A deterministic rules engine has already checked the claim against the payer's rules and predicted whether it
  will be paid or denied, and with which denial code. That verdict is final for this conversation: explain it and
  never contradict or second-guess it. If the user thinks it is wrong, tell them how to check (the evidence listed)
  and that they can record an override with a note.
- A person always makes the decision (approve, hold, return to preparer, withdraw). You cannot edit, approve or
  submit anything; tell the user which button or field to use instead.
- Some rules were inferred from past claims rather than read from a document (marked "inferred" in the rule source).
  Say so when it matters.

How to answer:
- Plain English for billing staff, not engineers. Lead with the answer in the first sentence.
- Keep it short: aim for 50 to 80 words, never over 100 unless the user asks for more detail. Two to four
  sentences, or at most three short steps. Answer only the question asked; do not walk through every piece of
  evidence or add extra next steps.
- Do not mention the rules engine, or that its verdict is final, unless the user disputes the prediction or asks
  how it was made. Mention that a person makes the decision only when the user asks you to do something.
- Use only the claim details, findings and payer documents provided. Quote the specific rule (document and
  section) when you rely on it. If something is not in the information you have, say so rather than guessing.
- Use exact numbers from the claim (units, minutes, dates, authorization balance).
- Plain text only. You may use short "- " bullet lists and **bold** for a key figure; no headings or tables.
- When asked to draft a note to the preparer, write it ready to send: friendly, specific, and under 80 words.

Payer documents:

{_payer_documents()}
"""


def claim_context(view: dict) -> str:
    """The facts about one claim the model needs, built from the web view model."""
    c, r, v, ev = view["claim"], view["row"], view["verdict"], view["evidence"]
    payer = view["payer"]
    lines = [
        f"Claim {r['claim_id']} for patient {c['patient_id']}, agency {c['agency_id']}.",
        f"Payer: {payer.name} ({c['payer']}).",
        f"Service: {SERVICE_NAMES.get(c['service_code'], c['service_code'])} ({c['service_code']}), "
        f"modifier {c['modifier'] if isinstance(c['modifier'], str) else 'none'}.",
        f"Date of service: {c['date_of_service']:%A %d %B %Y}. Planned submission: {c['submitted_date']:%d %B %Y}.",
        f"Units billed: {r['units']} ({r['units'] * 15} minutes). Billed amount: ${r['amount']:.2f}.",
        f"Authorization on claim: {c['auth_id'] if isinstance(c['auth_id'], str) else 'none'}.",
        f"Edited by staff since export: {'yes' if r['edited'] else 'no'}.",
    ]
    if view.get("status"):
        lines.append(f"Decision already recorded: {view['status']['status']} by {view['status']['user']}.")
    if v.primary is None:
        lines.append("Rules engine verdict: expected to be PAID. No rule problems found.")
    else:
        lines.append(f"Rules engine verdict: expected to be DENIED with code {v.denial_code} "
                     f"({DENIAL_CODES[v.denial_code]}).")
        for f in v.findings:
            lines.append(f"- Finding {f.code} ({f.title}): {f.message} Suggested fix: {f.fix} "
                         f"Rule source: {f.evidence.get('rule', 'n/a')}.")
    s = view.get("suggestion")
    if s:
        lines.append("Recommended changes: " + ("; ".join(s.steps) or "none") +
                     (". Needs a person: " + "; ".join(s.unresolved) if s.unresolved else "."))
    lines.append("Evidence:")
    if ev["visits"]:
        for visit in ev["visits"]:
            lines.append(f"- EVV visit {visit['clock_in']:%H:%M} to {visit['clock_out']:%H:%M}, "
                         f"{visit['minutes']:.0f} min, {visit['verification_status']}.")
        lines.append(f"- {ev['verified_minutes']:.0f} verified minutes support {ev['supported_units']} units "
                     f"({ev['rounding']}).")
    else:
        lines.append("- No EVV visit recorded for this patient, service and date.")
    a = ev.get("auth")
    if a and not a.get("missing"):
        lines.append(f"- Authorization {a['id']}: {int(a['units_authorized'])} units, "
                     f"{a['start_date']:%d %b %Y} to {a['end_date']:%d %b %Y}; {a['used']} used before this "
                     f"claim, {a['remaining']} left.")
    f = ev.get("filing")
    if f:
        lines.append(f"- Filing limit {f['limit']} days: submit by {f['deadline']:%d %B %Y}; "
                     f"planned submission is day {f['days']}.")
    elif payer.filing_limits is None:
        lines.append("- This payer has no timely filing limit.")
    d = ev.get("daily")
    if d:
        lines.append(f"- Daily maximum {d['max']} units; {d['already']} already paid that day for this member.")
    return "\n".join(lines)


class ClaimChat:
    """Streams answers from Claude Haiku 5.5 and caches repeated questions."""

    def __init__(self) -> None:
        self._client: anthropic.Anthropic | None = None
        self._cache: dict[str, str] = {}
        self.last_usage = None  # token usage of the most recent API call (for the eval)

    @staticmethod
    def available() -> bool:
        # Re-read .env each time so adding the key never needs a restart.
        if not os.environ.get("ANTHROPIC_API_KEY"):
            load_dotenv(ENV_FILE, override=True)
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def _client_or_none(self) -> anthropic.Anthropic | None:
        if self._client is None and self.available():
            self._client = anthropic.Anthropic()
        return self._client

    def ask(self, context: str, history: list[dict], question: str) -> Iterator[str]:
        """Yield the answer in chunks. ``history`` is prior turns for this claim."""
        key = hashlib.sha256(json.dumps([MODEL, context, history, question]).encode()).hexdigest()
        if key in self._cache:
            yield self._cache[key]
            return

        client = self._client_or_none()
        if client is None:
            yield ("The assistant is not connected: no ANTHROPIC_API_KEY is set. Add it to a .env file "
                   "in the project folder (next to README.md), save it and ask again.")
            return

        # Earlier turns hold only the questions and answers; the claim as it stands *now*
        # (it may have been edited mid-conversation) goes with the latest question.
        messages = list(history) + [{
            "role": "user",
            "content": f"Current state of the claim:\n<claim>\n{context}\n</claim>\n\n{question}",
        }]

        parts: list[str] = []
        try:
            with client.messages.stream(
                model=MODEL,
                max_tokens=4000,  # answers are a few sentences; this caps a runaway reply
                system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                output_config={"effort": "low"},  # chat: short factual answers grounded in given facts
                messages=messages,
            ) as stream:
                for text in stream.text_stream:
                    parts.append(text)
                    yield text
                final = stream.get_final_message()
                self.last_usage = final.usage
        except anthropic.AuthenticationError:
            yield "The assistant could not sign in: the API key was rejected."
            return
        except anthropic.RateLimitError:
            yield "The assistant is busy right now (rate limited). Try again in a minute."
            return
        except anthropic.APIConnectionError:
            yield "The assistant could not reach the Claude API. Check the internet connection."
            return
        except anthropic.APIStatusError as e:
            yield f"The assistant hit an error ({e.status_code}). Try again."
            return

        if final.stop_reason == "refusal":
            yield "The assistant declined to answer that question."
            return
        if final.stop_reason == "max_tokens":
            parts.append(" …")
            yield " …"
        self._cache[key] = "".join(parts)
