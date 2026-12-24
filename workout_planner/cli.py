import asyncio
import os
import sys
import traceback
from datetime import datetime, timedelta

import click
import yaml

from workout_planner import volume
from workout_planner.defaults import WorkoutPlannerDefaults as WPD
from workout_planner.ledger import Ledger
from workout_planner.schedule import (
    is_rest_day,
    next_training_day,
    parse_rest_days,
    training_days_remaining,
)
from workout_planner.task_checker import TaskChecker

# How far back checked-off tasks are re-read, so late runs and edits are caught
SYNC_DAYS = 14


def report_to_tactical(port, date, survey_name, levels):
    """Submit {question: credit level} for a date. Failure only prints a warning."""

    async def submit():
        from grpc import aio
        from aapis.tactical.v1 import tactical_pb2, tactical_pb2_grpc

        types = tactical_pb2.SurveyQuestionResultType
        results = [
            types.SURVEY_QUESTION_RESULT_TYPE_NO_CREDIT,
            types.SURVEY_QUESTION_RESULT_TYPE_PARTIAL_CREDIT,
            types.SURVEY_QUESTION_RESULT_TYPE_FULL_CREDIT,
        ]
        async with aio.insecure_channel(f"localhost:{port}") as channel:
            await tactical_pb2_grpc.TacticalServiceStub(channel).SubmitSurveyResult(
                tactical_pb2.SubmitSurveyResultRequest(
                    result=tactical_pb2.SurveyResult(
                        year=date.year,
                        month=date.month,
                        day=date.day,
                        survey_name=survey_name,
                        results=[
                            tactical_pb2.SurveyQuestionResult(
                                question_name=question, result=results[level]
                            )
                            for question, level in levels.items()
                        ],
                    )
                ),
                timeout=30,
            )

    try:
        asyncio.run(submit())
    except Exception as e:
        print(f"WARNING: couldn't report {survey_name} to tactical: {e}", file=sys.stderr)


def load_config(path):
    if not os.path.exists(path):
        raise Exception(
            f"Config file not found: {path}\nCopy workout-config.yaml.template there."
        )
    with open(path) as f:
        return yaml.safe_load(f) or {}


def sync_sessions(task_checker, ledger, settings, today, save):
    """Log newly checked-off (or since edited) workout tasks to the ledger."""
    for day, task in task_checker.completed_workouts(today - timedelta(days=SYNC_DAYS)):
        entries, warnings = volume.parse_notes(task.get("notes"), settings)
        if ledger.record_session(task["id"], day, entries, save=save):
            total = sum(entry["sets"] for entry in entries)
            print(f"Logged {day}: {task['title']} ({total} sets)")
            for warning in warnings:
                print(f"  WARNING: {warning}")


def planned_workout_level(config, sessions, settings, day, rest_days):
    """Credit for the "Planned workout" question on a day."""
    monday = day - timedelta(days=day.weekday())
    # Days trained, so two tasks on one day count once
    done = {s["date"] for s in sessions if monday.isoformat() <= s["date"] <= day.isoformat()}
    frequency = (config.get("preferences") or {}).get("frequency_per_week", 4)
    targets = volume.current_targets(sessions, settings, day)
    totals = volume.rolling_volume(sessions, targets, day)
    if (
        day.isoformat() in done
        or len(done) >= frequency
        or all(totals[group] >= targets[group] for group in targets)
    ):
        return 2
    tomorrow = day + timedelta(days=1)
    # On Sunday the week is over, so nothing remains
    remaining = 0 if day.weekday() == 6 else training_days_remaining(tomorrow, rest_days)
    return 1 if len(done) + remaining >= frequency else 0


def volume_levels(sessions, settings, day):
    targets = volume.current_targets(sessions, settings, day)
    totals = volume.rolling_volume(sessions, targets, day)
    return {
        f"{group.capitalize()} sets": volume.credit_level(totals[group], targets[group])
        for group in targets
    }


def trained_day_levels(sessions, day):
    """
    Daily Log questions a workout answers, as {survey: {question: level}}.

    Only full credit is reported, and tactical keeps the higher result, so days
    without a workout are still scored by the form.
    """
    trained = [s for s in sessions if s["date"] == day.isoformat()]
    if not trained:
        return {}
    levels = {"Heart Care": {"Strength training": 2}}
    if any(
        entry["sets"] and entry["credits"].get(group, 0) >= 1
        for session in trained
        for entry in session["sets"]
        for group in ("back", "core")
    ):
        levels["Back Care"] = {"Back exercises": 2}
    return levels


def print_progress(sessions, settings, day):
    targets = volume.current_targets(sessions, settings, day)
    totals = volume.rolling_volume(sessions, targets, day)
    print(f"Sets in the last 7 days: {volume.format_progress(totals, targets)}")


def fail(ctx, error):
    print(f"\nError: {error}", file=sys.stderr)
    if ctx.obj["enable_logging"]:
        traceback.print_exc()
    sys.exit(1)


@click.group()
@click.pass_context
@click.option(
    "--config-file",
    "config_file",
    type=click.Path(),
    default=WPD.CONFIG_FILE,
    show_default=True,
    help="Path to workout configuration YAML file.",
)
@click.option(
    "--ledger-file",
    "ledger_file",
    type=click.Path(),
    default=WPD.LEDGER_FILE,
    show_default=True,
    help="Path to the set ledger JSONL file.",
)
@click.option(
    "--task-secrets-file",
    "task_secrets_file",
    type=click.Path(),
    default=WPD.TASK_SECRETS_FILE,
    show_default=True,
    help="Google Tasks client secrets file.",
)
@click.option(
    "--task-refresh-token",
    "task_refresh_token",
    type=click.Path(),
    default=WPD.TASK_REFRESH_TOKEN,
    show_default=True,
    help="Google Tasks refresh token file.",
)
@click.option(
    "--task-list-id",
    "task_list_id",
    type=str,
    default=WPD.TASK_LIST_ID,
    show_default=True,
    help="UUID of the Google Task List.",
)
@click.option(
    "--enable-logging",
    "enable_logging",
    is_flag=True,
    default=WPD.ENABLE_LOGGING,
    help="Enable verbose logging.",
)
def cli(ctx: click.Context, **options):
    """Weekly set-volume workout planner with Google Tasks integration."""
    ctx.obj = options


@cli.command()
@click.pass_context
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    help="Read real tasks but don't change tasks, the ledger, or tactical.",
)
@click.option(
    "--tactical-port",
    "tactical_port",
    type=int,
    default=60060,
    show_default=True,
    help="Tactical server port to report results to.",
)
def generate(ctx: click.Context, dry_run, tactical_port):
    """
    Log finished workouts and publish today's.

    This command:
    1. Logs the sets of workout tasks checked off since the last run
    2. Reports yesterday's progress to the tactical server
    3. Picks exercises for the muscle groups furthest below target
    4. Creates today's task, or refreshes the open one

    An open task that was edited or postponed keeps its contents. Nothing is
    published on rest days, after a workout today, or when no group needs work.
    On a rest day, open workouts move to the next training day.
    """
    try:
        config = load_config(ctx.obj["config_file"])
        rest_days = parse_rest_days(config)
        settings = volume.load_settings(config)
        ledger = Ledger(ctx.obj["ledger_file"])
        task_checker = TaskChecker(**ctx.obj)
        today = datetime.now().date()
        yesterday = today - timedelta(days=1)

        sync_sessions(task_checker, ledger, settings, today, save=not dry_run)
        sessions = ledger.sessions
        print_progress(sessions, settings, today)

        reports = trained_day_levels(sessions, yesterday)
        if not is_rest_day(yesterday, rest_days):
            level = planned_workout_level(config, sessions, settings, yesterday, rest_days)
            reports.setdefault("Heart Care", {})["Planned workout"] = level
        # Volume rows start once the first set is logged
        if any(s["sets"] and s["date"] <= yesterday.isoformat() for s in sessions):
            reports["Muscle Volume"] = volume_levels(sessions, settings, yesterday)
        for survey_name, levels in reports.items():
            if dry_run:
                print(f"[DRY RUN] Would report for {yesterday}: {survey_name} {levels}")
            else:
                report_to_tactical(tactical_port, yesterday, survey_name, levels)

        if is_rest_day(today, rest_days):
            print(f"Today is a rest day ({today.strftime('%A')}). No workout published.")
            # Otherwise ats-task-migrator would move open workouts onto today
            resume = next_training_day(today, rest_days)
            for task in task_checker.open_workouts(today) if resume else []:
                if task["due"][:10] <= today.isoformat():
                    print(f"Open workout moves to {resume}: {task['title']}")
                    if not dry_run:
                        task_checker.update_workout_task(task["id"], resume)
            return
        if any(session["date"] == today.isoformat() for session in sessions):
            print("Already trained today. No workout published.")
            return

        open_tasks = task_checker.open_workouts(today)
        current = open_tasks[0] if open_tasks else None
        if len(open_tasks) > 1:
            print(f"NOTE: {len(open_tasks)} open workout tasks; using the earliest.")
        if current and current["due"][:10] > today.isoformat():
            print(f"Workout postponed to {current['due'][:10]}: {current['title']}")
            return

        plan = volume.build_plan(settings, sessions, today)
        keep = current and not ledger.is_unedited_plan(current.get("notes"))
        if keep or (current and not plan):
            print(f"Keeping the open workout as it is: {current['title']}")
            if not dry_run:
                task_checker.update_workout_task(current["id"], today)
            return
        if not plan:
            print("No muscle group needs work today. No workout published.")
            return

        title, notes = volume.format_task(plan, settings, sessions, today)
        print(f"\n{title}\n\n{notes}\n")
        if dry_run:
            action = "refresh the open task" if current else "create this task"
            print(f"[DRY RUN] Would {action}. Nothing was changed.")
            return

        # Logged first: if publishing then fails, the next run simply retries
        ledger.record_plan(today, title, notes)
        if current:
            task_checker.update_workout_task(current["id"], today, title=title, notes=notes)
            print("✓ Open workout task refreshed")
        else:
            task_checker.create_workout_task(title, notes, today)
            print("✓ Workout task created")
    except Exception as e:
        fail(ctx, e)


@cli.command()
@click.pass_context
@click.option(
    "--days",
    "days",
    type=int,
    default=7,
    show_default=True,
    help="Number of days of history to display.",
)
def history(ctx: click.Context, days):
    """Display logged sets and progress toward each group's target."""
    try:
        settings = volume.load_settings(load_config(ctx.obj["config_file"]))
        sessions = Ledger(ctx.obj["ledger_file"]).sessions
        today = datetime.now().date()
        start = (today - timedelta(days=days - 1)).isoformat()
        for session in sessions:
            if session["date"] >= start:
                print(session["date"])
                for entry in session["sets"]:
                    load = f" @ {entry['load']:g} lb" if entry["load"] else ""
                    reps = f", last set {entry['reps']} reps" if entry["reps"] else ""
                    print(f"  {entry['exercise']}: {entry['sets']} sets{load}{reps}")
        print_progress(sessions, settings, today)
    except Exception as e:
        fail(ctx, e)


@cli.command()
@click.pass_context
def check_yesterday(ctx: click.Context):
    """Check if yesterday's workout was completed."""
    try:
        yesterday = datetime.now().date() - timedelta(days=1)
        completed = TaskChecker(**ctx.obj).completed_workouts(yesterday)
        if any(day == yesterday for day, _ in completed):
            print("✓ A workout was completed yesterday")
        else:
            print("✗ No workout was completed yesterday")
    except Exception as e:
        fail(ctx, e)


def main():
    cli()


if __name__ == "__main__":
    main()
