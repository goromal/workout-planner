"""Append-only JSONL log of published plans and completed sessions."""

import json
from pathlib import Path


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self._sessions = {}
        self._plans = set()
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self._apply(json.loads(line))

    def _apply(self, event):
        if event["type"] == "session":
            # A later event for the same task is a correction
            self._sessions[event["task_id"]] = event
        elif event["type"] == "plan":
            self._plans.add(event["notes"].strip())

    def _record(self, event, save):
        self._apply(event)
        if save:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as f:
                f.write(json.dumps(event) + "\n")

    @property
    def sessions(self):
        return sorted(self._sessions.values(), key=lambda session: session["date"])

    def record_session(self, task_id, date, sets, save=True):
        """Record a completed task. Returns False if it's already logged unchanged."""

        def logged(entries):
            return [(e["exercise"], e["sets"], e["reps"], e["load"]) for e in entries]

        known = self._sessions.get(task_id)
        if known and logged(known["sets"]) == logged(sets):
            return False
        self._record(
            {
                "type": "session",
                "task_id": task_id,
                "date": known["date"] if known else date.isoformat(),
                "sets": sets,
            },
            save,
        )
        return True

    def record_plan(self, date, title, notes):
        self._record(
            {"type": "plan", "date": date.isoformat(), "title": title, "notes": notes},
            save=True,
        )

    def is_unedited_plan(self, notes):
        """True if these notes are exactly what a past plan published."""
        return (notes or "").strip() in self._plans
