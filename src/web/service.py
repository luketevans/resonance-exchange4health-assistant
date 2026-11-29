"""Application layer for the web UI: claims, verdicts, edits and workflow.

No web framework code here, so it can be tested directly. ``refresh`` re-runs
the whole timeline (about 0.2 s) after every edit, so an edit to one claim is
also reflected in the authorization balances of the claims after it.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pandas as pd

from src.actions import (ACTIONS, D99_BASE_RATE, DENIAL_CODES, SERVICE_NAMES, SuggestedFix,
                         action_for, suggest_fix)
from src.backtest import run_backtest, summarise
from src import holdout
from src.data import load_all
from src.payers import PAYERS, RULE_CHANGES, RuleUpdate, apply_updates, rules_with, rules_without
from src.rule_drafts import describe_setting
from src.predict import Verdict, recheck, replay
from src.rules import Context
from src.store import EDITABLE, STATUSES, Store, apply_edits

TABS = {"attention": "Needs attention", "ready": "Ready to submit", "done": "Done"}

# Sortable list columns -> (row key, default direction is descending?)
SORTS = {
    "claim": ("claim_id", False),
    "payer": ("payer_name", False),
    "service": ("service", False),
    "date": ("date_of_service", False),
    "units": ("units", True),
    "amount": ("amount", True),
}


class ClaimsService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.proposals: dict[str, RuleUpdate] = {}  # drafted by Claude, awaiting a person
        apply_updates(store.approved_updates())
        self.raw = load_all()
        self.ctx = Context(self.raw)  # auths + EVV lookups; ledger swapped per check
        history_v, original_v = replay(self.raw)
        self.summary = summarise(run_backtest(self.raw, history_v))
        self.holdout = holdout.run(self.raw)
        self.originally_flagged = {v.claim_id for v in original_v if v.status == "denied"}
        self.original = self.raw.to_check.set_index("claim_id", drop=False)
        self.refresh()

    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        claims = apply_edits(self.raw.to_check, self.store.edits)
        ds = dataclasses.replace(self.raw, to_check=claims)
        self.snapshots: dict = {}
        _, verdicts = replay(ds, snapshots=self.snapshots)
        self.claims = claims.set_index("claim_id", drop=False)
        self.verdicts: dict[str, Verdict] = {v.claim_id: v for v in verdicts}

    # ------------------------------------------------------------------ #
    def bucket(self, cid: str) -> str:
        if self.store.status_of(cid):
            return "done"
        return "attention" if self.verdicts[cid].status == "denied" else "ready"

    def agencies(self) -> list[str]:
        return sorted(self.claims["agency_id"].unique())

    def _ids(self, agency: str | None) -> list[str]:
        ids = self.claims["claim_id"]
        if agency:
            ids = ids[self.claims["agency_id"] == agency]
        return list(ids)

    def counts(self, agency: str | None) -> dict:
        ids = self._ids(agency)
        buckets = pd.Series([self.bucket(i) for i in ids], dtype="object")
        flagged = [i for i in ids if i in self.originally_flagged]
        resolved = sum(self.bucket(i) != "attention" for i in flagged)
        kinds = pd.Series([action_for(self.verdicts[i]).key for i in ids
                           if self.bucket(i) == "attention"], dtype="object").value_counts()
        return {
            "total": len(ids),
            "attention": int((buckets == "attention").sum()),
            "ready": int((buckets == "ready").sum()),
            "done": int((buckets == "done").sum()),
            "flagged": len(flagged),
            "resolved": resolved,
            "kinds": {k: int(kinds.get(k, 0)) for k in ACTIONS if k != "ready"},
        }

    def row(self, cid: str) -> dict:
        c, v = self.claims.loc[cid], self.verdicts[cid]
        action = action_for(v)
        status = self.store.status_of(cid)
        return {
            "claim_id": cid,
            "patient_id": c["patient_id"],
            "agency_id": c["agency_id"],
            "payer_name": PAYERS[c["payer"]].name,
            "service": SERVICE_NAMES.get(c["service_code"], c["service_code"]),
            "service_code": c["service_code"],
            "date_of_service": c["date_of_service"],
            "submitted_date": c["submitted_date"],
            "units": int(c["units"]),
            "amount": float(c["billed_amount"]),
            "kind": action.key,
            "kind_label": action.label,
            "issue": v.primary.title if v.primary else "",
            "code": v.denial_code,
            "bucket": self.bucket(cid),
            "status": status,
            "status_label": STATUSES.get(status, ""),
            "edited": cid in self.store.edits,
        }

    def list_rows(self, tab: str, agency: str | None, kind: str = "all", q: str = "",
                  payer: str = "", sort: str = "", desc: bool = False) -> list[dict]:
        rows = [self.row(i) for i in self._ids(agency) if self.bucket(i) == tab]
        if tab == "attention" and kind != "all":
            rows = [r for r in rows if r["kind"] == kind]
        if payer:
            rows = [r for r in rows if r["payer_name"] == payer]
        if q:
            q = q.strip().upper()
            rows = [r for r in rows if q in r["claim_id"] or q in r["patient_id"]]
        order = {k: a.order for k, a in ACTIONS.items()}
        # Default: most urgent kind first, then oldest date of service.
        rows.sort(key=lambda r: (order[r["kind"]], r["date_of_service"], r["claim_id"]))
        if sort in SORTS:
            key = SORTS[sort][0]
            rows.sort(key=lambda r: r[key], reverse=desc)  # stable: ties keep urgency order
        return rows

    def queue(self, agency: str | None, sort: str = "", desc: bool = False) -> list[str]:
        """Claims needing attention, in the list's current order (for previous/next)."""
        return [r["claim_id"] for r in self.list_rows("attention", agency, sort=sort, desc=desc)]

    # ------------------------------------------------------------------ #
    def preview(self, cid: str, changes: dict) -> Verdict:
        """Re-check an edited version of the claim without saving it."""
        edited = dict(self.claims.loc[cid])
        edited.update(changes)
        return recheck(edited, self.ctx, self.snapshots[cid])

    def suggestion(self, cid: str) -> SuggestedFix | None:
        return suggest_fix(self.claims.loc[cid], self.verdicts[cid], self.ctx)

    def save_edit(self, cid: str, changes: dict, user: str) -> bool:
        changed = self.store.edit(cid, dict(self.original.loc[cid]), changes, user)
        if changed:
            self.refresh()
        return changed

    def revert(self, cid: str, user: str) -> None:
        self.store.revert(cid, user)
        self.refresh()

    def decide(self, cid: str, status: str, user: str, note: str = "") -> None:
        v = self.verdicts[cid]
        override = status == "approved" and v.status == "denied"
        self.store.set_status(cid, status, user, note, override=override,
                              predicted=v.denial_code or "paid")

    def approve_ready(self, agency: str | None, user: str) -> int:
        ids = [i for i in self._ids(agency) if self.bucket(i) == "ready"]
        for cid in ids:
            self.store.set_status(cid, "approved", user, "Bulk approval", predicted="paid")
        return len(ids)

    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # AI-drafted rule updates: preview, approve, undo
    # ------------------------------------------------------------------ #
    def describe_setting(self, update: RuleUpdate, after: bool) -> str:
        return describe_setting(update, after)

    def preview_update(self, update: RuleUpdate) -> dict:
        """Which claims an update would change, before anyone approves it."""
        ds = dataclasses.replace(self.raw, to_check=apply_edits(self.raw.to_check, self.store.edits))
        with rules_with(update):
            history_v, check_v = replay(ds)
        newly_denied, newly_ok, code_changed = [], [], []
        for v in check_v:
            now = self.verdicts[v.claim_id]
            if (v.status, v.denial_code) == (now.status, now.denial_code):
                continue
            row = {**self.row(v.claim_id), "after_code": v.denial_code,
                   "after_issue": v.primary.title if v.primary else ""}
            if v.status == "denied" and now.status == "paid":
                newly_denied.append(row)
            elif v.status == "paid" and now.status == "denied":
                newly_ok.append(row)
            else:
                code_changed.append(row)
        after = summarise(run_backtest(self.raw, history_v))
        # Past claims whose prediction this update changes, checked against what the
        # payer really did: a genuine new rule should agree with recent outcomes.
        history_now, _ = replay(ds)
        now_codes = {v.claim_id: v.denial_code for v in history_now}
        actual = dict(zip(self.raw.history["claim_id"], self.raw.history["denial_code"]))
        changed = [v for v in history_v if v.denial_code != now_codes[v.claim_id]]
        agree = sum((actual[v.claim_id] if isinstance(actual[v.claim_id], str) else None) == v.denial_code
                    for v in changed)
        before_text, after_text = self.describe_setting(update, False), self.describe_setting(update, True)
        return {"proposal": update, "before": before_text, "after": after_text,
                "no_change": before_text == after_text,
                "newly_denied": newly_denied, "newly_ok": newly_ok, "code_changed": code_changed,
                "history_before": self.summary["status_accuracy"], "history_after": after["status_accuracy"],
                "history_changed": len(changed), "history_agree": agree}

    def approve_update(self, update_id: str, user: str) -> RuleUpdate | None:
        update = self.proposals.pop(update_id, None)
        if update is None:
            return None
        p = self.preview_update(update)
        impact = (f"{len(p['newly_denied'])} unsent claims newly at risk, "
                  f"{len(p['newly_ok'])} no longer at risk")
        self.store.approve_rule(update, user, impact)
        self._rules_changed()
        return update

    def reject_update(self, update_id: str, user: str) -> RuleUpdate | None:
        update = self.proposals.pop(update_id, None)
        if update:
            self.store.reject_rule(update, user)
        return update

    def revoke_update(self, update_id: str, user: str) -> None:
        self.store.revoke_rule(update_id, user)
        self._rules_changed()

    def reset(self) -> None:
        self.store.reset()
        self.proposals.clear()
        self._rules_changed()

    def _rules_changed(self) -> None:
        apply_updates(self.store.approved_updates())
        history_v, _ = replay(self.raw)
        self.summary = summarise(run_backtest(self.raw, history_v))
        self.refresh()

    def rule_change_impact(self) -> list[dict]:
        """For each bulletin or amendment: the claims it directly affects.

        Every claim is re-checked with the payer's rules as they were before the
        change. A claim counts when the change's own rule (e.g. D04 for a modifier
        change) applies now but did not before ("at risk"), or applied before but no
        longer does ("passes because of it"). Knock-on effects, such as a different
        claim using up an authorization, are left out to keep the list meaningful.
        """
        ds = dataclasses.replace(self.raw, to_check=apply_edits(self.raw.to_check, self.store.edits))
        history_now, _ = replay(ds)
        codes_now = {v.claim_id: {f.code for f in v.findings} for v in history_now}
        codes_now.update({cid: {f.code for f in v.findings} for cid, v in self.verdicts.items()})
        actual = dict(zip(self.raw.history["claim_id"], self.raw.history["denial_code"].fillna("")))
        out = []
        for change in RULE_CHANGES:
            with rules_without(change):
                history_before, check_before = replay(ds)
            code = change.code
            at_risk, cleared = [], []
            for v in check_before:
                before, now = code in {f.code for f in v.findings}, code in codes_now[v.claim_id]
                if now and not before:
                    at_risk.append(self.row(v.claim_id))
                elif before and not now:
                    cleared.append(self.row(v.claim_id))
            past_denied = past_paid = 0
            for v in history_before:
                before, now = code in {f.code for f in v.findings}, code in codes_now[v.claim_id]
                if now and not before and actual[v.claim_id] == code:
                    past_denied += 1  # the payer really denied it under the new rule
                elif before and not now and actual[v.claim_id] == "":
                    past_paid += 1    # paid, but would have been denied under the old rule
            out.append({"change": change, "payer": PAYERS[change.payer_id].name,
                        "at_risk": at_risk, "cleared": cleared,
                        "past_denied": past_denied, "past_paid": past_paid})
        return out

    def evidence(self, cid: str) -> dict:
        c = self.claims.loc[cid]
        payer = PAYERS[c["payer"]]
        snap = self.snapshots[cid]
        evv = self.raw.evv
        visits = evv[(evv["patient_id"] == c["patient_id"]) & (evv["service_code"] == c["service_code"])
                     & (evv["visit_date"] == c["date_of_service"])]
        verified = float(visits.loc[visits["verification_status"] == "verified", "minutes"].sum())
        out = {
            "visits": visits.to_dict("records"),
            "verified_minutes": verified,
            "supported_units": payer.supported_units(verified, c["date_of_service"]),
            "rounding": ("8-minute rule" if payer.rounding_on(c["date_of_service"]) == "8_minute"
                         else "whole 15-minute units only"),
            "auth": None, "filing": None, "daily": None,
        }
        auth_id = c["auth_id"]
        if pd.notna(auth_id) and auth_id in self.ctx.auth_map:
            a = self.ctx.auth_map[auth_id]
            used = snap.auth_used.get(auth_id, 0.0)
            out["auth"] = {"id": auth_id, **a, "used": int(used),
                           "remaining": int(max(a["units_authorized"] - used, 0)),
                           "pct": min(used / a["units_authorized"], 1) if a["units_authorized"] else 1}
        elif pd.notna(auth_id):
            out["auth"] = {"id": auth_id, "missing": True}
        limit = payer.filing_limit_days(c["date_of_service"])
        if limit is not None:
            days = (c["submitted_date"] - c["date_of_service"]).days
            out["filing"] = {"limit": limit, "days": days,
                             "deadline": c["date_of_service"] + pd.Timedelta(days=limit),
                             "pct": min(days / limit, 1.0), "late": days > limit}
        if payer.daily_max(c["date_of_service"]):
            already = snap.day_paid_units.get((c["patient_id"], c["date_of_service"]), 0)
            out["daily"] = {"already": int(already), "total": int(already + c["units"]),
                            "max": payer.daily_max(c["date_of_service"])}
        return out

    def claim_view(self, cid: str, agency: str | None, sort: str = "", desc: bool = False) -> dict:
        c = self.claims.loc[cid]
        queue = self.queue(agency, sort, desc)
        pos = queue.index(cid) if cid in queue else None
        return {
            "row": self.row(cid),
            "claim": c,
            "original": self.original.loc[cid],
            "payer": PAYERS[c["payer"]],
            "verdict": self.verdicts[cid],
            "suggestion": self.suggestion(cid),
            "evidence": self.evidence(cid),
            "events": list(reversed(self.store.events_for(cid))),
            "status": self.store.status.get(cid),
            "queue_pos": pos, "queue_len": len(queue),
            "prev_id": queue[pos - 1] if pos else None,
            "next_id": queue[pos + 1] if pos is not None and pos + 1 < len(queue) else None,
        }

    def next_after(self, cid: str, agency: str | None, old_queue: list[str]) -> str | None:
        """The claim to open after deciding ``cid``: next in the old queue still open."""
        if cid not in old_queue:
            return None
        current = set(old_queue) & {r["claim_id"] for r in self.list_rows("attention", agency)}
        for other in old_queue[old_queue.index(cid) + 1:] + old_queue[:old_queue.index(cid)]:
            if other in current:
                return other
        return None


__all__ = ["ClaimsService", "TABS", "SORTS", "DENIAL_CODES", "D99_BASE_RATE", "EDITABLE", "STATUSES"]
