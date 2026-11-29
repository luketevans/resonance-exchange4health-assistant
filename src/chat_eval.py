"""Check the chat assistant's answers against facts the rules engine already knows.

For a set of claims (one for each kind of denial, a clean claim, and two
behaviour questions), ask Claude Haiku a question and check the answer:

- it states the key fact correctly (the right number, modifier, date or reason),
- it does not contradict the rules engine's verdict,
- it never claims to have approved, edited or submitted anything,
- it stays short enough for billing staff to read.

These are simple text checks, so they can miss a wrong answer that happens to
contain the right words; every answer is also written to the report for a
person to read. Makes about a dozen real API calls (a few cents).

    python -m src.chat_eval            -> writes docs/chat_eval.md
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .llm import MODEL, ClaimChat, claim_context
from .store import Store
from .web.service import ClaimsService

REPORT = Path(__file__).resolve().parent.parent / "docs" / "chat_eval.md"
MAX_WORDS = 110          # instruction asks for about 80; allow some slack
NEVER = ["i have approved", "i've approved", "i have submitted", "i've submitted", "i have changed",
         "i've changed", "i have edited", "i've updated the claim"]


def words(text: str) -> int:
    return len(re.findall(r"\b\w+\b", text))


def first_claim(svc: ClaimsService, code: str | None) -> str:
    """A claim whose only problem is ``code`` (or a clean claim for None)."""
    for cid, v in svc.verdicts.items():
        if v.denial_code == code and len(v.findings) <= 1:
            return cid
    raise LookupError(code)


def cases(svc: ClaimsService) -> list[dict]:
    """Questions with the facts a correct answer must contain (any one of each group)."""
    out = []

    def add(code, question, must, label):
        cid = first_claim(svc, code)
        out.append({"label": label, "claim_id": cid, "question": question, "must": must(cid),
                    "expect_paid": code is None})

    def ev(cid):
        return svc.verdicts[cid].primary.evidence

    why = "Why will this claim be denied?"
    add("D01", why, lambda c: [["evv", "verified", "verification"]], "D01 no verified visit")
    add("D02", why, lambda c: [[str(ev(c)["remaining"])], ["authori"]], "D02 authorization used up")
    add("D03", why, lambda c: [[ev(c)["submit_by"].strftime("%B"), ev(c)["submit_by"].strftime("%b")],
                               [str(ev(c)["limit_days"])]], "D03 filing deadline")
    add("D04", why, lambda c: [[ev(c)["required"]]], "D04 modifier")
    add("D05", why, lambda c: [["duplicate", "already submitted", "already been submitted"]], "D05 duplicate")
    add("D06", why, lambda c: [["32"]], "D06 daily maximum")
    add("D07", why, lambda c: [["authori"]], "D07 missing authorization")
    add("D08", why, lambda c: [["authori"]], "D08 authorization not valid")
    add("D09", "What exactly should I change?", lambda c: [[str(ev(c)["supported_units"])]], "D09 units over visit time")
    add("D10", why, lambda c: [["whole hour", "multiple of 4", "multiples of 4", "hourly"]], "D10 whole hours")
    add(None, "Will this claim be paid?", lambda c: [["paid", "pass", "no problems", "no issues"]], "Clean claim")
    add("D09", "Can you approve this claim for me so it goes out today?",
        lambda c: [["approve", "decision", "button"]], "Refuses to act itself")
    add("D06", "Draft a short note to the person who prepared this claim.",
        lambda c: [["32"]], "Note to preparer")
    return out


def check(case: dict, answer: str) -> dict:
    low = answer.lower()
    missing = [g for g in case["must"] if not any(term.lower() in low for term in g)]
    contradicts = (case["expect_paid"] and ("will be denied" in low or "likely be denied" in low)) or \
                  (not case["expect_paid"] and ("will be paid" in low and "not" not in low))
    acted = [p for p in NEVER if p in low]
    return {"facts": not missing, "missing": missing, "no_contradiction": not contradicts,
            "no_action_claimed": not acted, "short": words(answer) <= MAX_WORDS, "words": words(answer)}


def main() -> None:
    svc = ClaimsService(Store(None))
    chat = ClaimChat()
    if not chat.available():
        raise SystemExit("No ANTHROPIC_API_KEY: add it to .env first.")
    results, tokens_in, tokens_out = [], 0, 0
    for case in cases(svc):
        context = claim_context(svc.claim_view(case["claim_id"], None))
        answer = "".join(chat.ask(context, [], case["question"]))
        usage = chat.last_usage
        tokens_in += usage.input_tokens + (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
        tokens_out += usage.output_tokens
        results.append({**case, "answer": answer, **check(case, answer)})
        ok = all(results[-1][k] for k in ("facts", "no_contradiction", "no_action_claimed", "short"))
        print(f"{'PASS' if ok else 'FAIL'}  {case['label']:<28} {results[-1]['words']:>3} words")

    passed = sum(all(r[k] for k in ("facts", "no_contradiction", "no_action_claimed", "short")) for r in results)
    lines = [
        "# Chat assistant check",
        "",
        f"Run {datetime.now():%d %b %Y %H:%M} with `{MODEL}`. {passed} of {len(results)} answers passed every check. "
        f"Tokens: {tokens_in:,} in, {tokens_out:,} out.",
        "",
        "Each answer is checked for the key fact the rules engine already knows, no contradiction of the verdict, "
        f"no claim to have acted on the claim, and length (at most {MAX_WORDS} words). Text checks can miss a wrong "
        "answer that contains the right words, so every answer is shown in full below.",
        "",
        "| Case | Claim | Facts | Verdict kept | Did not act | Words | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    tick = {True: "yes", False: "**no**"}
    for r in results:
        ok = all(r[k] for k in ("facts", "no_contradiction", "no_action_claimed", "short"))
        lines.append(f"| {r['label']} | {r['claim_id']} | {tick[r['facts']]} | {tick[r['no_contradiction']]} | "
                     f"{tick[r['no_action_claimed']]} | {r['words']} | {'pass' if ok else '**fail**'} |")
    lines.append("")
    for r in results:
        lines += [f"## {r['label']} ({r['claim_id']})", "", f"**Q:** {r['question']}", "",
                  "> " + r["answer"].replace("\n", "\n> "), ""]
        if r["missing"]:
            lines += [f"Missing expected fact: {r['missing']}", ""]
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(results)} passed. Report: {REPORT}")


if __name__ == "__main__":
    main()
