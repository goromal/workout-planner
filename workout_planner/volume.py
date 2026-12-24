"""
Weekly set volume: settings, targets, workout selection, and the task text format.

Everything here is a pure function of the config, the logged sessions, and a date.
A session is {"date": "YYYY-MM-DD", "task_id": str, "sets": [set, ...]} and a set
entry is {"exercise", "sets", "reps", "load", "credits"}. Credits are stored with
each entry so later config edits don't rewrite past volume.
"""

import math
import re
from datetime import date, timedelta
from pathlib import Path

import yaml

TITLE_PREFIX = "P0: Workout"
WINDOW_DAYS = 7
MIN_EXERCISE_SETS = 2
LOAD_STEP = 5
LOAD_MAX = 55
DEFAULTS_FILE = Path(__file__).with_name("default_volume.yaml")


def load_settings(config):
    """Merge the user's config over the defaults and check it."""
    defaults = yaml.safe_load(DEFAULTS_FILE.read_text())
    config = config or {}
    overrides = config.get("volume") or {}
    unknown = set(overrides) - set(defaults["volume"])
    if unknown:
        raise ValueError(f"Unknown volume settings: {', '.join(sorted(unknown))}")

    settings = {**defaults["volume"], **overrides}
    settings["targets"] = {
        **defaults["volume"]["targets"],
        **(overrides.get("targets") or {}),
    }
    settings["exercises"] = config.get("exercises") or defaults["exercises"]

    exercises = {}
    for exercise in settings["exercises"]:
        name = exercise.get("name")
        if not name or "|" in name:
            raise ValueError(f"Exercise needs a name without '|': {exercise!r}")
        if name.lower() in exercises:
            raise ValueError(f"Duplicate exercise: {name}")
        exercises[name.lower()] = exercise
        credits = exercise.get("credits") or {}
        bad_groups = set(credits) - set(settings["targets"])
        if bad_groups:
            raise ValueError(f"{name}: unknown groups {', '.join(sorted(bad_groups))}")
        if not any(credit >= 1 for credit in credits.values()):
            raise ValueError(f"{name}: at least one group needs a credit of 1")
        reps = exercise.get("reps")
        if not isinstance(reps, list) or len(reps) != 2 or reps[0] > reps[1]:
            raise ValueError(f"{name}: reps must be [bottom, top]")
    for exercise in settings["exercises"]:
        harder = exercise.get("harder")
        if harder and harder.lower() not in exercises:
            raise ValueError(f"{exercise['name']}: unknown harder exercise {harder!r}")
    return settings


def _session_date(session):
    return date.fromisoformat(session["date"])


def group_volume(sessions, groups, start, end):
    """Credited sets per group from start through end, inclusive."""
    totals = dict.fromkeys(groups, 0)
    for session in sessions:
        if start <= _session_date(session) <= end:
            for entry in session["sets"]:
                for group, credit in entry["credits"].items():
                    if group in totals:
                        totals[group] += entry["sets"] * credit
    return totals


def rolling_volume(sessions, groups, day):
    return group_volume(sessions, groups, day - timedelta(days=WINDOW_DAYS - 1), day)


def current_targets(sessions, settings, day):
    """Replay finished Monday-Sunday weeks, raising targets that were met twice running."""
    targets = dict(settings["targets"])
    days = [_session_date(s) for s in sessions if s["sets"]]
    if not days:
        return targets
    streaks = dict.fromkeys(targets, 0)
    monday = min(days) - timedelta(days=min(days).weekday())
    while monday + timedelta(days=6) < day:
        volume = group_volume(sessions, targets, monday, monday + timedelta(days=6))
        for group in targets:
            streaks[group] = streaks[group] + 1 if volume[group] >= targets[group] else 0
            if streaks[group] == 2:
                raised = targets[group] + settings["target_step"]
                # A starting target above target_max stays where the user put it
                targets[group] = max(targets[group], min(raised, settings["target_max"]))
                streaks[group] = 0
        monday += timedelta(days=7)
    return targets


def credit_level(volume, target):
    """0 = none, 1 = partial (half of target or more), 2 = full."""
    if volume >= target:
        return 2
    return 1 if volume * 2 >= target else 0


def _direct_groups(credits):
    return [group for group, credit in credits.items() if credit >= 1]


def _entries(sessions, name):
    """This exercise's logged entries, oldest first."""
    return [
        entry
        for session in sorted(sessions, key=lambda s: s["date"])
        for entry in session["sets"]
        if entry["exercise"].lower() == name.lower() and entry["sets"] > 0
    ]


def _is_topped_out(exercise, sessions):
    """True once the top reps were logged at a load that can't go up."""
    return any(
        entry["reps"] is not None
        and entry["reps"] >= exercise["reps"][1]
        and (
            exercise.get("load") is None
            or (entry["load"] or 0) >= exercise.get("load_max", LOAD_MAX)
        )
        for entry in _entries(sessions, exercise["name"])
    )


def next_load(exercise, sessions):
    """Load to prescribe: the last one used, plus a step if its top reps were logged."""
    if exercise.get("load") is None:
        return None
    entries = _entries(sessions, exercise["name"])
    if not entries:
        return exercise["load"]
    last = entries[-1]
    load = last["load"] if last["load"] is not None else exercise["load"]
    if last["reps"] is not None and last["reps"] >= exercise["reps"][1]:
        raised = load + exercise.get("load_step", LOAD_STEP)
        return max(load, min(raised, exercise.get("load_max", LOAD_MAX)))
    return load


def available_exercises(settings, sessions):
    """Drop exercises that were outgrown, and harder ones not reached yet."""
    retired, locked = set(), set()
    for exercise in settings["exercises"]:
        if exercise.get("harder"):
            if _is_topped_out(exercise, sessions):
                retired.add(exercise["name"].lower())
            else:
                locked.add(exercise["harder"].lower())
    return [
        exercise
        for exercise in settings["exercises"]
        if exercise["name"].lower() not in retired | locked
    ]


def build_plan(settings, sessions, day):
    """
    Pick exercises for the groups furthest below target.

    Returns a list of (exercise, sets, load), empty if nothing needs training.
    """
    targets = current_targets(sessions, settings, day)
    volume = rolling_volume(sessions, targets, day)
    need = {group: targets[group] - volume[group] for group in targets}

    # Groups trained directly yesterday or today are still recovering
    recovering = {
        group
        for session in sessions
        if 0 <= (day - _session_date(session)).days < 2
        for entry in session["sets"]
        if entry["sets"] > 0
        for group in _direct_groups(entry["credits"])
    }
    last_used = {}
    for session in sessions:
        for entry in session["sets"]:
            key = entry["exercise"].lower()
            last_used[key] = max(last_used.get(key, ""), session["date"])

    candidates = [
        exercise
        for exercise in available_exercises(settings, sessions)
        if not recovering & set(_direct_groups(exercise["credits"]))
    ]
    session_sets = dict.fromkeys(targets, 0)
    budget = settings["session_sets"]
    plan = []
    while budget >= MIN_EXERCISE_SETS:
        started = {group for group, sets in session_sets.items() if sets}
        options = []
        for order, exercise in enumerate(candidates):
            direct = _direct_groups(exercise["credits"])
            if len(started | set(direct)) > settings["session_groups"]:
                continue
            for group in direct:
                room = settings["group_session_sets"] - session_sets[group]
                if need[group] >= 1 and room >= MIN_EXERCISE_SETS:
                    # Largest share of target missing, then most sets missing, then
                    # the exercise that has waited longest, then config order
                    rank = (
                        -need[group] / targets[group],
                        -need[group],
                        last_used.get(exercise["name"].lower(), ""),
                        order,
                    )
                    options.append((rank, group, room, exercise))
        if not options:
            break
        _, group, room, exercise = min(options, key=lambda option: option[0])
        sets = max(
            MIN_EXERCISE_SETS,
            min(settings["exercise_sets"], math.ceil(need[group]), room, budget),
        )
        plan.append((exercise, sets, next_load(exercise, sessions)))
        candidates.remove(exercise)
        budget -= sets
        for credited, credit in exercise["credits"].items():
            need[credited] -= sets * credit
            if credit >= 1:
                session_sets[credited] += sets
    return plan


def format_progress(volume, targets):
    return ", ".join(f"{group} {volume[group]:g}/{targets[group]:g}" for group in targets)


def format_task(plan, settings, sessions, day):
    """Render a plan as (title, notes)."""
    targets = current_targets(sessions, settings, day)
    volume = rolling_volume(sessions, targets, day)
    groups = []
    for exercise, _, _ in plan:
        groups += [g for g in _direct_groups(exercise["credits"]) if g not in groups]
    trained = {group: targets[group] for group in groups}
    title = (
        f"{TITLE_PREFIX}: {' + '.join(group.capitalize() for group in groups)}"
        f" ({format_progress(volume, trained)})"
    )

    lines = [
        "Warm up first with an easy set of each exercise.",
        "Stop each set with 1-3 good reps left. Rest 1-2 minutes.",
        "",
    ]
    for exercise, sets, load in plan:
        fields = [f"- {exercise['name']}"]
        if load is not None:
            fields.append(f"{load:g} lb")
        fields.append(f"{exercise['reps'][0]}-{exercise['reps'][1]} reps")
        if exercise.get("reserve"):
            fields.append(f"leave {exercise['reserve']} reps")
        fields += [f"sets: {sets}", "last-set reps:"]
        lines.append(" | ".join(fields))
    lines += [
        "",
        "Checking this off credits every set above. Edit a line first if you did"
        " fewer sets or used another weight. Filling in last-set reps lets the"
        " weight go up.",
        "",
        f"Last 7 days: {format_progress(volume, targets)}",
    ]
    return title, "\n".join(lines)


def parse_notes(notes, settings):
    """
    Read set entries back from task notes.

    Returns (entries, warnings). Lines that aren't exercise lines are ignored.
    """
    exercises = {e["name"].lower(): e for e in settings["exercises"]}
    entries, warnings = [], []
    for line in (notes or "").splitlines():
        fields = [field.strip() for field in line.split("|")]
        if len(fields) < 2 or not re.search(r"\bsets\s*:", line, re.IGNORECASE):
            continue
        name = fields[0].lstrip("-•* ").strip()
        sets = reps = load = None
        for field in fields[1:]:
            if match := re.match(r"sets\s*:\s*(\d+)", field, re.IGNORECASE):
                sets = int(match[1])
            elif match := re.match(r"last-set reps\s*:\s*(\d+)", field, re.IGNORECASE):
                reps = int(match[1])
            elif match := re.match(r"(\d+(?:\.\d+)?)\s*lbs?\b", field, re.IGNORECASE):
                load = float(match[1])
        exercise = exercises.get(name.lower())
        if exercise is None:
            warnings.append(f"'{name}' isn't in the exercise list, so it earns no credit")
        if sets is None:
            warnings.append(f"No set count for '{name}', so it earns no credit")
        entries.append(
            {
                "exercise": exercise["name"] if exercise else name,
                "sets": sets or 0,
                "reps": reps,
                "load": load,
                "credits": dict(exercise["credits"]) if exercise else {},
            }
        )
    return entries, warnings
