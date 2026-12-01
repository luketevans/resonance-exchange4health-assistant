"""Reviewer work: claim edits, workflow status and an audit log.

The source CSVs are never modified. Edits are stored here and applied on top
of the export each time the rules are run, like a claims database would hold
the corrected claim while keeping the original for audit. Every change is
logged with who made it, when, and the before/after values.

Stored as one JSON file so the prototype needs no database.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .payers import RuleUpdate

EDITABLE = ("units", "modifier", "auth_id", "submitted_date")

STATUSES = {
    "approved": "Approved for submission",
    "on_hold": "On hold",
    "returned": "Returned to preparer",
    "withdrawn": "Withdrawn",
}


def _to_json(value):
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if hasattr(value, "item"):  # numpy scalar
        return value.item()
    return value


class Store:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self.edits: dict[str, dict] = {}
        self.status: dict[str, dict] = {}
        self.events: list[dict] = []
        self.rule_updates: list[dict] = []  # approved / revoked rule updates
        if self.path and self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.edits = raw.get("edits", {})
            self.status = raw.get("status", {})
            self.events = raw.get("events", [])
            self.rule_updates = raw.get("rule_updates", [])

    # -- persistence ------------------------------------------------------- #
    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"edits": self.edits, "status": self.status, "events": self.events,
                   "rule_updates": self.rule_updates}
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _log(self, claim_id: str | None, kind: str, user: str, detail: str, **extra) -> None:
        self.events.append({"time": datetime.now().isoformat(timespec="seconds"),
                            "claim_id": claim_id, "kind": kind, "user": user,
                            "detail": detail, **extra})

    # -- edits ------------------------------------------------------------- #
    def edit(self, claim_id: str, original: dict, changes: dict, user: str) -> bool:
        """Record changed fields relative to the *original* export values.

        Returns False if nothing actually changed.
        """
        current = {**{k: _to_json(original[k]) for k in EDITABLE}, **self.edits.get(claim_id, {})}
        diff = {k: _to_json(v) for k, v in changes.items()
                if k in EDITABLE and _to_json(v) != current.get(k)}
        if not diff:
            return False
        merged = {**self.edits.get(claim_id, {}), **diff}
        # drop fields that are back to the original value
        merged = {k: v for k, v in merged.items() if v != _to_json(original[k])}
        if merged:
            self.edits[claim_id] = merged
        else:
            self.edits.pop(claim_id, None)
        detail = ", ".join(f"{k.replace('_', ' ')} {current.get(k) or 'none'} → {v or 'none'}"
                           for k, v in diff.items())
        self._log(claim_id, "edit", user, detail, changes=diff)
        self._save()
        return True

    def revert(self, claim_id: str, user: str) -> None:
        if self.edits.pop(claim_id, None) is not None:
            self._log(claim_id, "revert", user, "Edits reverted to the original claim")
            self._save()

    # -- workflow status --------------------------------------------------- #
    def set_status(self, claim_id: str, status: str, user: str, note: str = "",
                   override: bool = False, predicted: str | None = None) -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status: {status}")
        self.status[claim_id] = {"status": status, "note": note, "override": override,
                                 "user": user, "time": datetime.now().isoformat(timespec="seconds")}
        label = STATUSES[status] + (" despite predicted denial" if override else "")
        self._log(claim_id, status, user, label + (f": {note}" if note else ""),
                  predicted=predicted)
        self._save()

    def reopen(self, claim_id: str, user: str) -> None:
        if self.status.pop(claim_id, None) is not None:
            self._log(claim_id, "reopen", user, "Reopened")
            self._save()

    def reset(self) -> None:
        """Clear all edits, decisions, rule updates and history (demo reset)."""
        self.edits, self.status, self.events, self.rule_updates = {}, {}, [], []
        self._save()

    # -- rule updates ------------------------------------------------------ #
    def approve_rule(self, update: RuleUpdate, user: str, impact: str = "") -> None:
        record = {**asdict(update), "effective_from": update.effective_from.isoformat(),
                  "status": "approved", "user": user, "time": datetime.now().isoformat(timespec="seconds")}
        self.rule_updates.append(record)
        self._log(None, "rule_approved", user, f"Approved rule update: {update.summary}"
                  + (f" ({impact})" if impact else ""), update_id=update.id)
        self._save()

    def reject_rule(self, update: RuleUpdate, user: str) -> None:
        self._log(None, "rule_rejected", user, f"Rejected proposed rule update: {update.summary}",
                  update_id=update.id)
        self._save()

    def revoke_rule(self, update_id: str, user: str) -> None:
        for r in self.rule_updates:
            if r["id"] == update_id and r["status"] == "approved":
                r["status"] = "revoked"
                self._log(None, "rule_revoked", user, f"Undid rule update: {r['summary']}", update_id=update_id)
                self._save()
                return

    def approved_updates(self) -> list[RuleUpdate]:
        fields = {"id", "payer_id", "kind", "value", "summary", "source", "quote"}
        return [RuleUpdate(effective_from=date.fromisoformat(r["effective_from"]),
                           **{k: r[k] for k in fields})
                for r in self.rule_updates if r["status"] == "approved"]

    def status_of(self, claim_id: str) -> str | None:
        entry = self.status.get(claim_id)
        return entry["status"] if entry else None

    def events_for(self, claim_id: str) -> list[dict]:
        return [e for e in self.events if e["claim_id"] == claim_id]


def apply_edits(claims: pd.DataFrame, edits: dict[str, dict]) -> pd.DataFrame:
    """Claims with reviewer edits applied (input frame is not modified)."""
    if not edits:
        return claims
    out = claims.copy()
    idx = {cid: i for i, cid in zip(out.index, out["claim_id"])}
    for cid, fields in edits.items():
        if cid not in idx:
            continue
        for k, v in fields.items():
            if k == "submitted_date":
                v = pd.Timestamp(v)
            elif k == "units":
                v = float(v)
            elif v is None:
                v = pd.NA if k == "auth_id" else None
            out.at[idx[cid], k] = v
    return out
