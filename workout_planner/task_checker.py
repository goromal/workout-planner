import logging
import sys
from datetime import datetime, time, timedelta, timezone

from easy_google_auth.auth import getRateLimitedGoogleService
from workout_planner.defaults import WorkoutPlannerDefaults as WPD
from workout_planner.volume import TITLE_PREFIX


class TaskChecker:
    """
    Reads and writes workout tasks in Google Tasks.

    API errors propagate: treating a failed read as "no tasks" would publish
    duplicate workouts or lose completed sets.
    """

    def __init__(self, **kwargs):
        self.task_list_id = WPD.getKwargsOrDefault("task_list_id", **kwargs)
        if WPD.getKwargsOrDefault("enable_logging", **kwargs):
            logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))
            logging.getLogger().setLevel(logging.INFO)
        self.service = getRateLimitedGoogleService(
            "tasks",
            "v1",
            WPD.getKwargsOrDefault("task_secrets_file", **kwargs),
            WPD.getKwargsOrDefault("task_refresh_token", **kwargs),
            headless=True,
            max_rate_per_sec=1.0,
        )

    def _list_workouts(self, **kwargs):
        items, page_token = [], None
        while True:
            if page_token:
                kwargs["pageToken"] = page_token
            results = (
                self.service.tasks()
                .list(tasklist=self.task_list_id, maxResults=100, **kwargs)
                .execute()
            )
            items += results.get("items", [])
            page_token = results.get("nextPageToken")
            if not page_token:
                break
        return [i for i in items if i.get("title", "").startswith(TITLE_PREFIX)]

    def open_workouts(self, today):
        """Incomplete workout tasks, earliest due first, including postponed ones."""
        items = self._list_workouts(
            showCompleted=False,
            dueMin=f"{today - timedelta(days=30)}T00:00:00.000Z",
        )
        return sorted(items, key=lambda item: item["due"])

    def completed_workouts(self, since):
        """Workout tasks checked off since a local date, as (local date, task)."""
        start = datetime.combine(since, time()).astimezone(timezone.utc)
        items = self._list_workouts(
            showCompleted=True,
            showHidden=True,
            completedMin=start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        )
        return [
            (
                datetime.fromisoformat(item["completed"]).astimezone().date(),
                item,
            )
            for item in items
            if item.get("status") == "completed" and item.get("completed")
        ]

    def create_workout_task(self, title, notes, day):
        body = {
            "status": "needsAction",
            "kind": "tasks#task",
            "title": title,
            "notes": notes,
            "due": f"{day}T00:00:00.000Z",
        }
        return (
            self.service.tasks()
            .insert(tasklist=self.task_list_id, body=body)
            .execute()
        )

    def update_workout_task(self, task_id, day, **fields):
        """Move a task to a day, optionally replacing its title and notes."""
        return (
            self.service.tasks()
            .patch(
                tasklist=self.task_list_id,
                task=task_id,
                body={**fields, "due": f"{day}T00:00:00.000Z"},
            )
            .execute()
        )
