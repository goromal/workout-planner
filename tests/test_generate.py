"""End-to-end `generate` tests against an in-memory Google Tasks service."""

import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import yaml

# Stand-ins let the tests run where easy_google_auth isn't installed.
_ega = types.ModuleType("easy_google_auth")
_ega_auth = types.ModuleType("easy_google_auth.auth")
_ega_auth.getRateLimitedGoogleService = mock.MagicMock()
_ega.auth = _ega_auth
sys.modules.setdefault("easy_google_auth", _ega)
sys.modules.setdefault("easy_google_auth.auth", _ega_auth)

from click.testing import CliRunner  # noqa: E402

from workout_planner import cli  # noqa: E402

MONDAY = datetime(2026, 11, 23, 5, 30)
TUESDAY = MONDAY + timedelta(days=1)
SUNDAY = MONDAY - timedelta(days=1)


class FakeTasks:
    """The subset of the Google Tasks API the planner uses."""

    def __init__(self):
        self.items = []
        self.writes = 0
        self.error = None

    def tasks(self):
        return self

    def _result(self, value):
        request = mock.MagicMock()
        request.execute.side_effect = self.error
        request.execute.return_value = value
        return request

    def list(self, showCompleted, dueMin=None, completedMin=None, pageToken=None, **_):
        items = [
            i for i in self.items
            if (showCompleted or i["status"] != "completed")
            and (dueMin is None or i["due"] >= dueMin)
            and (completedMin is None or i.get("completed", "") >= completedMin)
        ]
        # One item per page, to exercise paging
        page = int(pageToken or 0)
        result = {"items": [dict(i) for i in items[page:page + 1]]}
        if page + 1 < len(items):
            result["nextPageToken"] = str(page + 1)
        return self._result(result)

    def insert(self, tasklist, body):
        self.writes += 1
        self.items.append({**body, "id": f"task{len(self.items)}"})
        return self._result(self.items[-1])

    def patch(self, tasklist, task, body):
        self.writes += 1
        item = next(i for i in self.items if i["id"] == task)
        item.update(body)
        return self._result(item)

    def add(self, day, notes="", title="P0: Workout: Test"):
        self.insert(None, {"title": title, "notes": notes, "status": "needsAction",
                           "due": f"{day.date()}T00:00:00.000Z"})
        self.writes = 0
        return self.items[-1]

    def complete(self, item, local_time):
        done = local_time.astimezone(timezone.utc)
        item.update(status="completed", completed=done.strftime("%Y-%m-%dT%H:%M:%S.000Z"))


class TestGenerate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config_file = os.path.join(tmp.name, "config.yaml")
        self.ledger_file = os.path.join(tmp.name, "data", "sets.jsonl")
        with open(self.config_file, "w") as f:
            yaml.safe_dump(
                {"preferences": {"frequency_per_week": 4, "rest_days": ["sunday"]}}, f
            )
        self.api = FakeTasks()
        for p in (
            mock.patch(
                "workout_planner.task_checker.getRateLimitedGoogleService",
                return_value=self.api,
            ),
            mock.patch.object(cli, "report_to_tactical"),
        ):
            patched = p.start()
            self.addCleanup(p.stop)
        self.report = patched

    def run_cli(self, now, *args, ok=True):
        fixed = type("FixedDatetime", (datetime,), {"now": classmethod(lambda c: now)})
        self.report.reset_mock()
        with mock.patch.object(cli, "datetime", fixed):
            result = CliRunner().invoke(
                cli.cli,
                ["--config-file", self.config_file, "--ledger-file", self.ledger_file, *args],
            )
        self.assertEqual(result.exit_code == 0, ok, result.output)
        return result.output

    def reports(self):
        return {call.args[2]: call.args[3] for call in self.report.call_args_list}

    def test_publish_complete_and_credit(self):
        self.run_cli(MONDAY, "generate")
        self.assertEqual(len(self.api.items), 1)
        self.assertNotIn("Muscle Volume", self.reports())

        # 9 pm is already the next day in UTC for US time zones
        self.api.complete(self.api.items[0], MONDAY.replace(hour=21))
        self.run_cli(TUESDAY, "generate")
        self.assertEqual(
            self.reports()["Heart Care"], {"Planned workout": 2, "Strength training": 2}
        )
        self.assertEqual(self.reports()["Back Care"], {"Back exercises": 2})
        self.assertEqual(self.reports()["Muscle Volume"]["Back sets"], 1)
        self.assertEqual(self.reports()["Muscle Volume"]["Shoulders sets"], 0)
        self.assertEqual(len(self.api.items), 2)
        self.assertNotIn("Back", self.api.items[1]["title"])
        self.assertIn("Single-arm row: 4 sets @ 45 lb", self.run_cli(TUESDAY, "history"))

    def test_dry_run_changes_nothing(self):
        self.api.complete(
            self.api.add(MONDAY, "- Goblet squat | 45 lb | sets: 4"), MONDAY
        )
        output = self.run_cli(TUESDAY, "generate", "--dry-run")
        self.assertIn("legs 4/6", output)
        self.assertIn("Would create this task", output)
        self.assertEqual(self.api.writes, 0)
        self.assertFalse(os.path.exists(self.ledger_file))
        self.report.assert_not_called()

    def test_skipped_task_is_refreshed_even_after_migration(self):
        self.run_cli(MONDAY, "generate")
        # ats-task-migrator recreates overdue tasks under a new id
        self.api.items[0]["id"] = "migrated"
        self.run_cli(TUESDAY, "generate")
        self.assertEqual(len(self.api.items), 1)
        self.assertEqual(self.api.items[0]["due"][:10], "2026-11-24")
        self.assertEqual(self.reports()["Heart Care"], {"Planned workout": 1})

    def test_refresh_replans_around_other_training(self):
        self.run_cli(MONDAY, "generate")
        extra = self.api.add(MONDAY, "- Single-arm row | 45 lb | sets: 4")
        self.api.complete(extra, MONDAY)
        self.run_cli(TUESDAY, "generate")
        self.assertNotIn("Single-arm row", self.api.items[0]["notes"])

    def test_edited_open_task_keeps_its_text(self):
        self.run_cli(MONDAY, "generate")
        edited = self.api.items[0]["notes"].replace("sets: 4", "sets: 2", 1)
        self.api.items[0]["notes"] = edited
        self.assertIn("Keeping the open workout", self.run_cli(TUESDAY, "generate"))
        self.assertEqual(self.api.items[0]["notes"], edited)
        self.assertEqual(self.api.items[0]["due"][:10], "2026-11-24")

    def test_postponed_task_is_untouched(self):
        self.api.add(MONDAY + timedelta(days=3))
        self.assertIn("postponed to 2026-11-26", self.run_cli(MONDAY, "generate"))
        self.assertEqual(self.api.writes, 0)

    def test_late_edit_corrects_the_ledger_once(self):
        task = self.api.add(MONDAY, "- Goblet squat | 45 lb | sets: 4 | last-set reps:")
        self.api.complete(task, MONDAY)
        self.run_cli(TUESDAY, "generate")
        task["notes"] = "- Goblet squat | 45 lb | sets: 3 | last-set reps: 12"
        self.run_cli(TUESDAY, "generate")
        self.run_cli(TUESDAY, "generate")
        with open(self.ledger_file) as f:
            logged = [e for e in map(json.loads, f) if e["type"] == "session"]
        self.assertEqual([e["sets"][0]["sets"] for e in logged], [4, 3])
        self.assertIn("legs 3/6", self.run_cli(TUESDAY, "history"))

    def test_no_second_workout_on_the_same_day(self):
        self.run_cli(MONDAY, "generate")
        self.api.complete(self.api.items[0], MONDAY.replace(hour=7))
        output = self.run_cli(MONDAY.replace(hour=9), "generate")
        self.assertIn("Already trained today", output)
        self.assertEqual(len(self.api.items), 1)

    def test_rest_day(self):
        self.assertIn("rest day (Sunday)", self.run_cli(SUNDAY, "generate"))
        self.assertIn("Heart Care", self.reports())
        self.run_cli(MONDAY, "generate")
        self.assertEqual(self.reports(), {})

    def test_rest_day_moves_open_workouts_to_the_next_training_day(self):
        saturday = SUNDAY - timedelta(days=1)
        self.run_cli(saturday, "generate")
        notes = self.api.items[0]["notes"]
        self.api.writes = 0
        self.assertIn("moves to 2026-11-23", self.run_cli(SUNDAY, "generate", "--dry-run"))
        self.assertEqual(self.api.writes, 0)
        self.run_cli(SUNDAY, "generate")
        self.assertEqual(self.api.items[0]["due"][:10], "2026-11-23")
        self.assertEqual(self.api.items[0]["notes"], notes)
        self.assertIn("refreshed", self.run_cli(MONDAY, "generate"))
        self.assertEqual(len(self.api.items), 1)

    def test_rest_day_workout_without_back_or_core(self):
        task = self.api.add(SUNDAY, "- Goblet squat | 45 lb | sets: 4")
        self.api.complete(task, SUNDAY.replace(hour=12))
        self.run_cli(MONDAY, "generate")
        self.assertEqual(self.reports()["Heart Care"], {"Strength training": 2})
        self.assertNotIn("Back Care", self.reports())

    def test_several_workouts_in_a_day_count_as_one_session(self):
        for _ in range(4):
            task = self.api.add(MONDAY, "- Goblet squat | 45 lb | sets: 1")
            self.api.complete(task, MONDAY)
        self.run_cli(MONDAY + timedelta(days=2), "generate")
        self.assertEqual(self.reports()["Heart Care"], {"Planned workout": 1})

    def test_api_error_fails_without_publishing(self):
        self.api.error = RuntimeError("503")
        self.assertIn("503", self.run_cli(MONDAY, "generate", ok=False))
        self.assertEqual(self.api.items, [])


if __name__ == "__main__":
    unittest.main()
