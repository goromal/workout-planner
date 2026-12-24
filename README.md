# Workout Planner

Tracks challenging sets per muscle group per week, and publishes workouts for
the groups furthest behind as Google Tasks. No LLM or API key is involved.

## How it works

`workout-planner generate` runs daily and:

1. Logs the sets of workout tasks checked off since the last run to
   `~/data/workout/sets.jsonl`.
2. Reports yesterday to the tactical server: "Planned workout" under Heart Care,
   and one row per muscle group under Muscle Volume. A group gets full credit at
   its 7-day target and partial credit from half of it. A logged workout also gives
   full credit for Strength training, and for Back exercises if it had back or
   core sets.
3. Picks exercises for up to three groups that are furthest below target,
   skipping groups trained yesterday or today.
4. Creates today's task, or refreshes the open one if you skipped it. On
   a rest day, an open workout moves to the next training day instead.

## Logging a workout

Check the task off to credit every set in it. Before checking it off, edit a line
if you did fewer sets or used another weight, and fill in `last-set reps` if you
want the exercise to progress:

```
- Single-arm row | 45 lb | 10-15 reps | sets: 4 | last-set reps: 15
```

- Logging the top of the rep range adds 5 lb next time, up to 55 lb. Exercises
  that can't get heavier switch to their `harder` variation, if they have one.
- Edits to a checked-off task are still picked up for 14 days.
- Deleting a task credits nothing.
- An open task you have edited is never rewritten. Move its due date ahead to
  postpone it; nothing else is published until then.

A group's target rises by 2 after two consecutive Monday-Sunday weeks on target,
up to 12.

## Configuration

Copy `workout-config.yaml.template` to `~/configs/workout-config.yaml`. Targets
and exercises have defaults in `workout_planner/default_volume.yaml`.

## Usage

```bash
workout-planner generate --dry-run  # read real tasks, change nothing
workout-planner generate
workout-planner history --days 14
```

Google credentials are shared with task-tools: `~/secrets/google/client_secrets.json`
and `~/secrets/google/refresh.json`.

## Tests

```bash
python -m unittest discover -s tests
```
