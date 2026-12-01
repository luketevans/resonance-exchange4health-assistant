"""Claims Assistant web app (FastAPI + Jinja templates + HTMX).

Run from the repo root:

    uvicorn src.web.app:app --reload --port 8000
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode

import pandas as pd
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.actions import ACTIONS, D99_BASE_RATE, DENIAL_CODES
from src.llm import SUGGESTED_QUESTIONS, ClaimChat, claim_context
from src.payers import PAYERS, UPDATE_KINDS
from src.rule_drafts import EXAMPLE_BULLETINS, DraftError, read_bulletin
from src.store import STATUSES, Store
from src.web.service import SORTS, TABS, ClaimsService

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent.parent

# Demo team. In production these come from the agency's logins; here anyone can
# switch between them so the activity log shows who did what.
TEAM = [
    {"name": "Alex Morgan", "role": "Billing specialist"},
    {"name": "Priya Shah", "role": "Billing specialist"},
    {"name": "Sam Lee", "role": "Billing specialist"},
    {"name": "Jordan Reyes", "role": "Billing manager"},
]
TEAM_NAMES = [m["name"] for m in TEAM]
STORE_PATH = Path(os.environ.get("E4H_STORE", REPO / "var" / "store.json"))

app = FastAPI(title="Claims Assistant")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")

KIND_COLOURS = {"fix": "amber", "deadline": "sky", "hold": "violet", "duplicate": "rose",
                "ready": "emerald"}
STATUS_COLOURS = {"approved": "emerald", "on_hold": "violet", "returned": "sky", "withdrawn": "zinc"}

templates.env.globals.update(
    ACTIONS=ACTIONS, KIND_COLOURS=KIND_COLOURS, STATUS_COLOURS=STATUS_COLOURS,
    STATUSES=STATUSES, DENIAL_CODES=DENIAL_CODES, TABS=TABS, TEAM=TEAM,
    D99_BASE_RATE=D99_BASE_RATE, PAYERS=PAYERS, SORTS=SORTS,
)
templates.env.filters["money"] = lambda v: f"${v:,.2f}"
templates.env.filters["d"] = lambda v, fmt="%d %b %Y": (v.strftime(fmt) if pd.notna(v) else "")
templates.env.filters["blank"] = lambda v: "" if v is None or (not isinstance(v, str) and pd.isna(v)) else v


def simple_markdown(text: str) -> str:
    """Escape, then render **bold** and "- " bullet lists (all the assistant is allowed to use)."""
    out, in_list = [], False
    for line in html.escape(text).split("\n"):
        line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        if line.lstrip().startswith(("- ", "* ")):
            if not in_list:
                out.append('<ul class="list-disc pl-5 space-y-0.5">')
                in_list = True
            out.append(f"<li>{line.lstrip()[2:]}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        out.append(f"<p>{line}</p>" if line.strip() else "")
    if in_list:
        out.append("</ul>")
    return "".join(out)


templates.env.filters["md"] = simple_markdown

_service: ClaimsService | None = None
chat = ClaimChat()
chat_history: dict[tuple[str, str], list[dict]] = {}  # (user, claim_id) -> turns, kept in memory


def service() -> ClaimsService:
    global _service
    if _service is None:
        _service = ClaimsService(Store(STORE_PATH))
    return _service


def agency_of(request: Request) -> str | None:
    return request.cookies.get("agency") or None


def sort_of(request: Request) -> tuple[str, bool]:
    """The claims list's last sort, so previous/next on a claim follow it."""
    sort, _, d = request.cookies.get("list_sort", "").partition(":")
    return (sort if sort in SORTS else ""), d == "desc"


def current_user(request: Request) -> str:
    name = request.cookies.get("user", "")
    return name if name in TEAM_NAMES else TEAM_NAMES[0]


def initials(name: str) -> str:
    return "".join(p[0] for p in name.split()[:2]).upper()


def greeting() -> str:
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"


def render(request: Request, template: str, **ctx) -> HTMLResponse:
    svc = service()
    agency = agency_of(request)
    user = current_user(request)
    base = {"agency": agency, "agencies": svc.agencies(), "user": user, "initials": initials(user),
            "user_role": next(m["role"] for m in TEAM if m["name"] == user),
            "path": request.url.path, "full_path": str(request.url.path) + (
                f"?{request.url.query}" if request.url.query else "")}
    return templates.TemplateResponse(request, template, {**base, **ctx})


def go(request: Request, url: str) -> Response:
    """Redirect that keeps HTMX navigation smooth (no full page reload)."""
    if request.headers.get("HX-Request"):
        return Response(status_code=200, headers={"HX-Location": json.dumps({"path": url, "target": "body"})})
    return RedirectResponse(url, status_code=303)


def safe_next(target: str) -> str:
    """Only redirect within this site: '/x' is fine; a '//' or backslash start could leave it."""
    if target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/claims"


def need_claim(cid: str) -> None:
    if cid not in service().claims.index:
        raise HTTPException(status_code=404, detail="Unknown claim")


def parse_changes(units: str, modifier: str, auth_id: str, submitted_date: str) -> dict:
    changes: dict = {}
    if re.fullmatch(r"[0-9]{1,3}", units.strip()):
        changes["units"] = int(units)
    changes["modifier"] = modifier or None
    auth = re.sub(r"[^A-Z0-9_-]", "", auth_id.strip().upper())[:20]
    changes["auth_id"] = auth or pd.NA
    if submitted_date:
        try:
            changes["submitted_date"] = pd.Timestamp(submitted_date)
        except ValueError:
            pass  # ignore an unreadable date; the claim keeps its own
    return changes


# --------------------------------------------------------------------------- #
# Claims list
# --------------------------------------------------------------------------- #
@app.get("/")
def home():
    return RedirectResponse("/claims")


@app.get("/claims", response_class=HTMLResponse)
def claims(request: Request, tab: str = "attention", kind: str = "all", q: str = "", payer: str = "",
           sort: str = "", dir: str = "", msg: str = ""):
    svc = service()
    agency = agency_of(request)
    tab = tab if tab in TABS else "attention"
    sort = sort if sort in SORTS else ""
    desc = dir == "desc"
    rows = svc.list_rows(tab, agency, kind, q, payer, sort, desc)
    ctx = dict(tab=tab, kind=kind, q=q, payer=payer, sort=sort, desc=desc, rows=rows,
               counts=svc.counts(agency), payers=[p.name for p in PAYERS.values()],
               msg=msg, greeting=greeting(), SORTS=SORTS)
    template = "_claim_list.html" if request.headers.get("HX-Target") == "claim-list" else "claims.html"
    resp = render(request, template, **ctx)
    resp.set_cookie("list_sort", f"{sort}:{'desc' if desc else 'asc'}", samesite="lax")
    resp.set_cookie("last_list", request.url.query, samesite="lax")
    return resp


@app.post("/claims/approve-ready")
def approve_ready(request: Request):
    n = service().approve_ready(agency_of(request), current_user(request))
    return go(request, "/claims?" + urlencode({"tab": "done", "msg": f"{n} claims approved for submission."}))


@app.post("/set-user")
def set_user(name: str = Form(""), next: str = Form("/claims")):
    resp = RedirectResponse(safe_next(next), status_code=303)
    if name in TEAM_NAMES:
        resp.set_cookie("user", name, samesite="lax")
    return resp


@app.post("/set-agency")
def set_agency(agency: str = Form(""), next: str = Form("/claims")):
    resp = RedirectResponse(safe_next(next), status_code=303)
    resp.set_cookie("agency", agency if agency in service().agencies() else "", samesite="lax")
    return resp


# --------------------------------------------------------------------------- #
# One claim
# --------------------------------------------------------------------------- #
@app.get("/claims/{cid}", response_class=HTMLResponse)
def claim(request: Request, cid: str, msg: str = ""):
    svc = service()
    if cid not in svc.claims.index:
        return go(request, "/claims")
    view = svc.claim_view(cid, agency_of(request), *sort_of(request))
    # Back returns to the list exactly as it was left (tab, filters, sort).
    last = request.cookies.get("last_list", "")
    same_tab = parse_qs(last).get("tab", ["attention"])[0] == view["row"]["bucket"]
    back = f"/claims?{last}" if last and same_tab else f"/claims?tab={view['row']['bucket']}"
    return render(request, "claim.html", v=view, msg=msg, form=None, preview=None, back=back,
                  chat_turns=chat_history.get((current_user(request), cid), []),
                  chat_ready=chat.available(), suggested_questions=SUGGESTED_QUESTIONS)


@app.get("/claims/{cid}/edit", response_class=HTMLResponse)
def edit_form(request: Request, cid: str, units: str = "", modifier: str = "", auth_id: str = "",
              submitted_date: str = "", suggested: int = 0):
    """Edit card with given values and a live re-check (used by inputs and 'Apply fix')."""
    need_claim(cid)
    svc = service()
    view = svc.claim_view(cid, agency_of(request))
    changes = parse_changes(units, modifier, auth_id, submitted_date)
    preview = svc.preview(cid, changes)
    form = {"units": changes.get("units", int(view["claim"]["units"])),
            "modifier": changes["modifier"] or "", "auth_id": auth_id.strip().upper(),
            "submitted_date": submitted_date}
    return render(request, "_edit_card.html", v=view, form=form, preview=preview,
                  suggested=bool(suggested))


@app.post("/claims/{cid}/save")
def save(request: Request, cid: str, units: str = Form(""), modifier: str = Form(""),
         auth_id: str = Form(""), submitted_date: str = Form("")):
    need_claim(cid)
    svc = service()
    changed = svc.save_edit(cid, parse_changes(units, modifier, auth_id, submitted_date), current_user(request))
    v = svc.verdicts[cid]
    if not changed:
        msg = "No changes to save."
    elif v.status == "paid":
        msg = "Saved. The claim now passes every rule and is ready to submit."
    else:
        msg = f"Saved. Still expected to be denied: {v.primary.title.lower()}."
    return go(request, f"/claims/{cid}?" + urlencode({"msg": msg}))


@app.post("/claims/{cid}/revert")
def revert(request: Request, cid: str):
    need_claim(cid)
    service().revert(cid, current_user(request))
    return go(request, f"/claims/{cid}?" + urlencode({"msg": "Reverted to the original claim."}))


@app.post("/claims/{cid}/decide")
def decide(request: Request, cid: str, status: str = Form(...), note: str = Form("")):
    need_claim(cid)
    if status not in STATUSES:
        raise HTTPException(status_code=400, detail="Unknown status")
    svc = service()
    agency = agency_of(request)
    if status == "approved" and svc.verdicts[cid].status == "denied" and not note.strip():
        return go(request, f"/claims/{cid}?" + urlencode(
            {"msg": "Add a note explaining why this claim should be approved despite the predicted denial."}))
    old_queue = svc.queue(agency, *sort_of(request))
    svc.decide(cid, status, current_user(request), note.strip())
    msg = f"{cid}: {STATUSES[status].lower()}."
    nxt = svc.next_after(cid, agency, old_queue)
    if nxt:
        return go(request, f"/claims/{nxt}?" + urlencode({"msg": msg + " Here is the next claim."}))
    return go(request, "/claims?" + urlencode({"msg": msg}))


@app.post("/claims/{cid}/reopen")
def reopen(request: Request, cid: str):
    need_claim(cid)
    service().store.reopen(cid, current_user(request))
    return go(request, f"/claims/{cid}?" + urlencode({"msg": "Reopened."}))


@app.post("/claims/{cid}/chat")
def ask(request: Request, cid: str, question: str = Form(...)):
    """Stream the assistant's answer as plain text; the page renders it as it arrives."""
    need_claim(cid)
    svc = service()
    question = question.strip()[:1000]
    key = (current_user(request), cid)
    history = chat_history.setdefault(key, [])
    context = claim_context(svc.claim_view(cid, agency_of(request)))

    def stream():
        parts = []
        for chunk in chat.ask(context, list(history), question):
            parts.append(chunk)
            yield chunk
        history.extend([{"role": "user", "content": question},
                        {"role": "assistant", "content": "".join(parts)}])

    return StreamingResponse(stream(), media_type="text/plain; charset=utf-8",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/claims/{cid}/chat/clear")
def clear_chat(request: Request, cid: str):
    chat_history.pop((current_user(request), cid), None)
    return go(request, f"/claims/{cid}")


# --------------------------------------------------------------------------- #
# Activity and About
# --------------------------------------------------------------------------- #
@app.get("/activity", response_class=HTMLResponse)
def activity(request: Request, person: str = ""):
    events = list(reversed(service().store.events))
    counts = {name: sum(e["user"] == name for e in events) for name in TEAM_NAMES}
    if person in TEAM_NAMES:
        events = [e for e in events if e["user"] == person]
    return render(request, "activity.html", events=events, person=person, person_counts=counts)


@app.get("/updates", response_class=HTMLResponse)
def updates(request: Request, msg: str = ""):
    svc = service()
    approved = [r for r in reversed(svc.store.rule_updates)]
    return render(request, "updates.html", impacts=svc.rule_change_impact(), approved=approved,
                  examples=EXAMPLE_BULLETINS, msg=msg, payer_names={k: p.name for k, p in PAYERS.items()},
                  kind_names=UPDATE_KINDS)


@app.post("/updates/draft", response_class=HTMLResponse)
def draft_update(request: Request, text: str = Form(...), source: str = Form("")):
    """Claude reads the bulletin; the page shows each proposal with its impact."""
    svc = service()
    started = datetime.now()
    try:
        reading = read_bulletin(text.strip()[:20000], source.strip() or "Pasted bulletin")
    except DraftError as e:
        return render(request, "_draft.html", error=str(e))
    previews = []
    for update in reading["updates"]:
        svc.proposals[update.id] = update
        previews.append(svc.preview_update(update))
    usage = reading["usage"]
    cost = usage.input_tokens * 2 / 1e6 + usage.output_tokens * 10 / 1e6  # Sonnet 5.5 list prices
    return render(request, "_draft.html", error=None, reading=reading, previews=previews,
                  seconds=(datetime.now() - started).total_seconds(), cost=cost,
                  payer_names={k: p.name for k, p in PAYERS.items()})


@app.post("/updates/approve")
def approve_update(request: Request, update_id: str = Form(...)):
    update = service().approve_update(update_id, current_user(request))
    msg = f"Approved: {update.summary}" if update else "That proposal has expired. Read the bulletin again."
    return go(request, "/updates?" + urlencode({"msg": msg}))


@app.post("/updates/reject")
def reject_update(request: Request, update_id: str = Form(...)):
    update = service().reject_update(update_id, current_user(request))
    return go(request, "/updates?" + urlencode({"msg": "Proposal rejected; the rules are unchanged." if update
                                                 else "That proposal has already been handled."}))


@app.post("/updates/{update_id}/revoke")
def revoke_update(request: Request, update_id: str):
    service().revoke_update(update_id, current_user(request))
    return go(request, "/updates?" + urlencode({"msg": "Rule update undone; claims re-checked."}))


@app.post("/reset")
def reset(request: Request):
    service().reset()
    return go(request, "/claims?" + urlencode({"msg": "Demo data reset: all edits, decisions and history cleared."}))


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    svc = service()
    per_code = svc.summary["per_code"].to_dict("records")
    return render(request, "about.html", s=svc.summary, per_code=per_code, h=svc.holdout)
