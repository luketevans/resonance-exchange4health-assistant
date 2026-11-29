"""Claims Assistant web app (FastAPI + Jinja templates + HTMX).

Run from the repo root:

    uvicorn src.web.app:app --reload --port 8000
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode

import pandas as pd
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from src.actions import ACTIONS, D99_BASE_RATE, DENIAL_CODES
from src.payers import PAYERS
from src.store import STATUSES, Store
from src.web.service import SORTS, TABS, ClaimsService

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent.parent

# Demo persona. In production this comes from the logged-in account.
USER_NAME = os.environ.get("E4H_USER_NAME", "Alex Morgan")
STORE_PATH = Path(os.environ.get("E4H_STORE", REPO / "var" / "store.json"))

app = FastAPI(title="Claims Assistant")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")

KIND_COLOURS = {"fix": "amber", "deadline": "sky", "hold": "violet", "duplicate": "rose",
                "ready": "emerald"}
STATUS_COLOURS = {"approved": "emerald", "on_hold": "violet", "returned": "sky", "withdrawn": "zinc"}

templates.env.globals.update(
    ACTIONS=ACTIONS, KIND_COLOURS=KIND_COLOURS, STATUS_COLOURS=STATUS_COLOURS,
    STATUSES=STATUSES, DENIAL_CODES=DENIAL_CODES, TABS=TABS, USER_NAME=USER_NAME,
    D99_BASE_RATE=D99_BASE_RATE, PAYERS=PAYERS, SORTS=SORTS,
)
templates.env.filters["money"] = lambda v: f"${v:,.2f}"
templates.env.filters["d"] = lambda v, fmt="%d %b %Y": (v.strftime(fmt) if pd.notna(v) else "")
templates.env.filters["blank"] = lambda v: "" if v is None or (not isinstance(v, str) and pd.isna(v)) else v

_service: ClaimsService | None = None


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


def initials(name: str) -> str:
    return "".join(p[0] for p in name.split()[:2]).upper()


def greeting() -> str:
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"


def render(request: Request, template: str, **ctx) -> HTMLResponse:
    svc = service()
    agency = agency_of(request)
    base = {"agency": agency, "agencies": svc.agencies(), "initials": initials(USER_NAME),
            "path": request.url.path, "full_path": str(request.url.path) + (
                f"?{request.url.query}" if request.url.query else "")}
    return templates.TemplateResponse(request, template, {**base, **ctx})


def go(request: Request, url: str) -> Response:
    """Redirect that keeps HTMX navigation smooth (no full page reload)."""
    if request.headers.get("HX-Request"):
        return Response(status_code=200, headers={"HX-Location": json.dumps({"path": url, "target": "body"})})
    return RedirectResponse(url, status_code=303)


def parse_changes(units: str, modifier: str, auth_id: str, submitted_date: str) -> dict:
    changes: dict = {}
    if units.strip().isdigit():
        changes["units"] = int(units)
    changes["modifier"] = modifier or None
    changes["auth_id"] = auth_id.strip().upper() or pd.NA
    if submitted_date:
        changes["submitted_date"] = pd.Timestamp(submitted_date)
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
    n = service().approve_ready(agency_of(request), USER_NAME)
    return go(request, "/claims?" + urlencode({"tab": "done", "msg": f"{n} claims approved for submission."}))


@app.get("/set-agency")
def set_agency(agency: str = "", next: str = "/claims"):
    resp = RedirectResponse(next if next.startswith("/") else "/claims", status_code=303)
    resp.set_cookie("agency", agency, samesite="lax")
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
    return render(request, "claim.html", v=view, msg=msg, form=None, preview=None, back=back)


@app.get("/claims/{cid}/edit", response_class=HTMLResponse)
def edit_form(request: Request, cid: str, units: str = "", modifier: str = "", auth_id: str = "",
              submitted_date: str = "", suggested: int = 0):
    """Edit card with given values and a live re-check (used by inputs and 'Apply fix')."""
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
    svc = service()
    changed = svc.save_edit(cid, parse_changes(units, modifier, auth_id, submitted_date), USER_NAME)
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
    service().revert(cid, USER_NAME)
    return go(request, f"/claims/{cid}?" + urlencode({"msg": "Reverted to the original claim."}))


@app.post("/claims/{cid}/decide")
def decide(request: Request, cid: str, status: str = Form(...), note: str = Form("")):
    svc = service()
    agency = agency_of(request)
    if status == "approved" and svc.verdicts[cid].status == "denied" and not note.strip():
        return go(request, f"/claims/{cid}?" + urlencode(
            {"msg": "Add a note explaining why this claim should be approved despite the predicted denial."}))
    old_queue = svc.queue(agency, *sort_of(request))
    svc.decide(cid, status, USER_NAME, note.strip())
    msg = f"{cid}: {STATUSES[status].lower()}."
    nxt = svc.next_after(cid, agency, old_queue)
    if nxt:
        return go(request, f"/claims/{nxt}?" + urlencode({"msg": msg + " Here is the next claim."}))
    return go(request, "/claims?" + urlencode({"msg": msg}))


@app.post("/claims/{cid}/reopen")
def reopen(request: Request, cid: str):
    service().store.reopen(cid, USER_NAME)
    return go(request, f"/claims/{cid}?" + urlencode({"msg": "Reopened."}))


# --------------------------------------------------------------------------- #
# Activity and About
# --------------------------------------------------------------------------- #
@app.get("/activity", response_class=HTMLResponse)
def activity(request: Request):
    events = list(reversed(service().store.events))
    return render(request, "activity.html", events=events)


@app.post("/reset")
def reset(request: Request):
    svc = service()
    svc.store.reset()
    svc.refresh()
    return go(request, "/claims?" + urlencode({"msg": "Demo data reset: all edits, decisions and history cleared."}))


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    svc = service()
    per_code = svc.summary["per_code"].to_dict("records")
    return render(request, "about.html", s=svc.summary, per_code=per_code)
