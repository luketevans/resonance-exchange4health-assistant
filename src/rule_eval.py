"""Check that Claude reads bulletins into the right rule updates.

The two real bulletins in the data pack are the best test: the rules written by
hand from them are known to be right (98% backtest). Each is given to Claude
with the rules as they were *before* that bulletin; it must propose exactly the
change we wrote by hand. The made-up examples check a new value, a payer with
no prior rule of that kind, a requirement the rules cannot express, and a
bulletin that changes nothing.

Makes about seven real API calls to Claude Sonnet 5.5 (a few cents).

    python -m src.rule_eval            -> writes docs/rule_eval.md
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path

from .payers import RULE_CHANGES, rules_without
from .rule_drafts import EXAMPLE_BULLETINS, MODEL, read_bulletin

DATA = Path(__file__).resolve().parent.parent / "data" / "payers"
REPORT = Path(__file__).resolve().parent.parent / "docs" / "rule_eval.md"


def change(cid):
    return next(c for c in RULE_CHANGES if c.id == cid)


CASES = [
    {"label": "Real: Northwind filing 30 to 45 days", "text": (DATA / "PY01_northwind_bulletin_2026-07.md").read_text(),
     "context": lambda: rules_without(change("northwind-filing-45")),
     "expect": [("PY01", "filing_limit_days", date(2026, 8, 1), {"days": 45})]},
    {"label": "Real: Harbor weekend modifier U3", "text": (DATA / "PY02_harbor_bulletin_2026-08.md").read_text(),
     "context": lambda: rules_without(change("harbor-weekend-u3")),
     "expect": [("PY02", "required_modifier", date(2026, 9, 1),
                 {"service_code": "T1019", "modifier": "U3", "applies_on": "weekends"})]},
    {"label": "Real Northwind bulletin, already in the rules", "text": (DATA / "PY01_northwind_bulletin_2026-07.md").read_text(),
     "context": nullcontext, "expect": []},
    {"label": "Made up: Summit filing 60 to 90 days", "text": EXAMPLE_BULLETINS["summit-filing-90"][1],
     "context": nullcontext, "expect": [("PY03", "filing_limit_days", date(2026, 10, 1), {"days": 90})]},
    {"label": "Made up: Harbor daily maximum 32 to 28", "text": EXAMPLE_BULLETINS["harbor-daily-28"][1],
     "context": nullcontext, "expect": [("PY02", "daily_max_units", date(2026, 11, 1), {"units": 28})]},
    {"label": "Made up: Northwind care plan field (cannot be expressed)", "text": EXAMPLE_BULLETINS["northwind-care-plan"][1],
     "context": nullcontext, "expect": [], "expect_unsupported": True},
]


def grade(case, reading) -> tuple[bool, str]:
    got = [(u.payer_id, u.kind, u.effective_from, u.value) for u in reading["updates"]]
    want = sorted(case["expect"], key=str)
    got_sorted = sorted(got, key=str)
    notes = []
    ok = got_sorted == want
    if not ok:
        notes.append(f"expected {want or 'no change'}, got {got_sorted or 'no change'}")
    if reading["problems"]:
        ok = False
        notes.append(f"validation problems: {reading['problems']}")
    if case.get("expect_unsupported") and not reading["unsupported"]:
        ok = False
        notes.append("should have flagged an unsupported requirement")
    return ok, "; ".join(notes)


def main() -> None:
    results, tokens_in, tokens_out = [], 0, 0
    for case in CASES:
        with case["context"]():
            reading = read_bulletin(case["text"], case["label"])
        tokens_in += reading["usage"].input_tokens
        tokens_out += reading["usage"].output_tokens
        ok, note = grade(case, reading)
        results.append((case, reading, ok, note))
        print(f"{'PASS' if ok else 'FAIL'}  {case['label']}" + (f"  ({note})" if note else ""))

    passed = sum(r[2] for r in results)
    cost = tokens_in * 2 / 1e6 + tokens_out * 10 / 1e6
    lines = ["# Rule drafting check", "",
             f"Run {datetime.now():%d %b %Y %H:%M} with `{MODEL}`. {passed} of {len(results)} bulletins read correctly. "
             f"Tokens: {tokens_in:,} in, {tokens_out:,} out (about ${cost:.2f}).", "",
             "Each bulletin's proposed updates are compared field by field with the expected change (payer, setting, "
             "first date of service, value). The two real bulletins are read against the rules as they were before them, "
             "so Claude must reproduce the change written by hand.", "",
             "| Bulletin | Expected | Claude proposed | Result |", "|---|---|---|---|"]
    for case, reading, ok, note in results:
        exp = "; ".join(f"{k} {v} from {d}" for _, k, d, v in case["expect"]) or "no change"
        if case.get("expect_unsupported"):
            exp += ", flag as needing a developer"
        got = "; ".join(f"{u.kind} {u.value} from {u.effective_from}" for u in reading["updates"]) or "no change"
        if reading["unsupported"]:
            got += f"; needs a developer: {reading['unsupported'][0]}"
        if reading["unchanged"]:
            got += f"; set aside as already in the rules: {len(reading['unchanged'])}"
        lines.append(f"| {case['label']} | {exp} | {got} | {'pass' if ok else '**fail**: ' + note} |")
    lines.append("")
    for case, reading, _, _ in results:
        if reading["questions"]:
            lines += [f"**Questions raised for {case['label']}:** " + " ".join(reading["questions"]), ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(results)} passed, about ${cost:.2f}. Report: {REPORT}")


if __name__ == "__main__":
    main()
