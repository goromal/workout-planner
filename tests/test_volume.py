import unittest
from datetime import date, timedelta

from workout_planner import volume
from workout_planner.volume import load_settings

DAY = date(2026, 12, 24)
SETTINGS = load_settings({})


def exercise(name, settings=SETTINGS):
    return next(e for e in settings["exercises"] if e["name"] == name)


def entry(name, sets, reps=None, load=None):
    return {
        "exercise": name,
        "sets": sets,
        "reps": reps,
        "load": load,
        "credits": exercise(name)["credits"],
    }


def session(day, *entries):
    return {"date": day.isoformat(), "task_id": day.isoformat(), "sets": list(entries)}


def direct_groups(plan):
    return {g for e, _, _ in plan for g, c in e["credits"].items() if c >= 1}


class TestSettings(unittest.TestCase):
    def test_agreed_starting_targets(self):
        self.assertEqual(
            SETTINGS["targets"],
            {"back": 8, "core": 8, "chest": 6, "shoulders": 6, "arms": 6, "legs": 6},
        )

    def test_overrides_keep_other_defaults(self):
        settings = load_settings({"volume": {"targets": {"legs": 10}, "session_sets": 9}})
        self.assertEqual(settings["targets"]["legs"], 10)
        self.assertEqual(settings["targets"]["back"], 8)
        self.assertEqual(settings["session_sets"], 9)

    def test_bad_config_is_rejected(self):
        good = {"name": "A", "credits": {"back": 1}, "reps": [8, 12]}
        for config in (
            {"volume": {"target": 3}},
            {"exercises": [{**good, "credits": {"bak": 1}}]},
            {"exercises": [{**good, "credits": {"back": 0.5}}]},
            {"exercises": [{**good, "reps": 10}]},
            {"exercises": [{**good, "harder": "B"}]},
            {"exercises": [good, good]},
        ):
            with self.subTest(config), self.assertRaises(ValueError):
                load_settings(config)


class TestVolume(unittest.TestCase):
    def test_partial_credit_and_window_edges(self):
        sessions = [
            session(DAY - timedelta(days=7), entry("Goblet squat", 4)),
            session(DAY - timedelta(days=6), entry("Single-arm row", 4)),
        ]
        totals = volume.rolling_volume(sessions, SETTINGS["targets"], DAY)
        self.assertEqual((totals["legs"], totals["back"], totals["arms"]), (0, 4, 2))

    def test_credit_levels(self):
        levels = [volume.credit_level(v, 8) for v in (0, 3.5, 4, 7.5, 8, 9)]
        self.assertEqual(levels, [0, 0, 1, 1, 2, 2])


class TestTargets(unittest.TestCase):
    MONDAY = date(2026, 11, 2)

    def weeks(self, *leg_sets):
        return [
            session(self.MONDAY + timedelta(weeks=i), entry("Goblet squat", sets))
            for i, sets in enumerate(leg_sets)
        ]

    def legs(self, sessions, weeks):
        day = self.MONDAY + timedelta(weeks=weeks)
        return volume.current_targets(sessions, SETTINGS, day)["legs"]

    def test_rises_after_two_consecutive_weeks(self):
        sessions = self.weeks(6, 6)
        self.assertEqual(self.legs(sessions, 1), 6)
        self.assertEqual(self.legs(sessions, 2), 8)

    def test_missed_week_resets_the_streak(self):
        self.assertEqual(self.legs(self.weeks(6, 5, 6), 3), 6)

    def test_stops_at_the_maximum(self):
        self.assertEqual(self.legs(self.weeks(*[20] * 12), 12), 12)

    def test_unfinished_week_does_not_count(self):
        day = self.MONDAY + timedelta(weeks=1, days=6)
        self.assertEqual(
            volume.current_targets(self.weeks(6, 6), SETTINGS, day)["legs"], 6
        )


class TestProgression(unittest.TestCase):
    def load_after(self, reps, load, name="Single-arm row"):
        return volume.next_load(exercise(name), [session(DAY, entry(name, 4, reps, load))])

    def test_load(self):
        self.assertEqual(volume.next_load(exercise("Single-arm row"), []), 45)
        self.assertEqual(self.load_after(None, 45), 45)
        self.assertEqual(self.load_after(14, 45), 45)
        self.assertEqual(self.load_after(15, 45), 50)
        self.assertEqual(self.load_after(15, 55), 55)
        self.assertEqual(self.load_after(12, 40), 40)

    def test_harder_variation_unlocks_at_top_reps(self):
        def names(reps):
            sessions = [session(DAY, entry("Handle pushup", 4, reps))]
            return {e["name"] for e in volume.available_exercises(SETTINGS, sessions)}

        self.assertIn("Handle pushup", names(19))
        self.assertNotIn("Feet-elevated handle pushup", names(19))
        self.assertNotIn("Handle pushup", names(20))
        self.assertIn("Feet-elevated handle pushup", names(20))


class TestPlan(unittest.TestCase):
    def test_first_plan_leads_with_focus_groups_within_budget(self):
        plan = volume.build_plan(SETTINGS, [], DAY)
        self.assertEqual(
            [next(iter(e["credits"])) for e, _, _ in plan][:2], ["back", "core"]
        )
        self.assertLessEqual(sum(sets for _, sets, _ in plan), 15)

    def test_groups_trained_yesterday_rest_but_return_the_day_after(self):
        sessions = [session(DAY, entry("Single-arm row", 4))]
        # Limits loose enough that only recovery can leave back or arms out
        settings = load_settings(
            {"volume": {"session_sets": 40, "session_groups": 6, "targets": {"arms": 20}}}
        )
        tomorrow = volume.build_plan(settings, sessions, DAY + timedelta(days=1))
        self.assertNotIn("back", direct_groups(tomorrow))
        # Half credit from rows doesn't make arms rest
        self.assertIn("arms", direct_groups(tomorrow))
        later = volume.build_plan(settings, sessions, DAY + timedelta(days=2))
        self.assertIn("back", direct_groups(later))

    def test_nothing_planned_when_all_on_target(self):
        names = ("Single-arm row", "Dead bug (each side)", "Handle pushup",
                 "Lateral raise", "Bicep curl", "Goblet squat")
        sessions = [session(DAY - timedelta(days=3), *(entry(n, 8) for n in names))]
        self.assertEqual(volume.build_plan(SETTINGS, sessions, DAY), [])

    def test_exercises_rotate(self):
        sessions = [session(DAY - timedelta(days=3), entry("Goblet squat", 2))]
        settings = load_settings({"volume": {"session_sets": 40, "session_groups": 6}})
        plan = [e["name"] for e, _, _ in volume.build_plan(settings, sessions, DAY)]
        self.assertIn("Single-leg Romanian deadlift", plan)
        self.assertNotIn("Goblet squat", plan)

    def test_four_checked_off_sessions_a_week_reach_the_maximum(self):
        """Simulate training Mon/Tue/Thu/Fri and doing what the task says."""
        sessions, monday = [], date(2026, 11, 2)
        for offset in range(7 * 12):
            day = monday + timedelta(days=offset)
            if day.weekday() in (0, 1, 3, 4):
                plan = volume.build_plan(SETTINGS, sessions, day)
                if plan:
                    self.assertLessEqual(sum(s for _, s, _ in plan), 15)
                    _, notes = volume.format_task(plan, SETTINGS, sessions, day)
                    entries, warnings = volume.parse_notes(notes, SETTINGS)
                    self.assertEqual(warnings, [])
                    sessions.append(session(day, *entries))
        targets = volume.current_targets(sessions, SETTINGS, monday + timedelta(weeks=12))
        for group, target in targets.items():
            self.assertGreater(target, SETTINGS["targets"][group], targets)
        # The focus groups must not stall while others climb
        self.assertEqual((targets["back"], targets["core"]), (12, 12))

    def test_session_group_limit(self):
        plan = volume.build_plan(SETTINGS, [], DAY)
        self.assertEqual(direct_groups(plan), {"back", "core", "chest"})


class TestTaskText(unittest.TestCase):
    def test_round_trip(self):
        plan = volume.build_plan(SETTINGS, [], DAY)
        title, notes = volume.format_task(plan, SETTINGS, [], DAY)
        self.assertTrue(title.startswith("P0: Workout: Back + Core"))
        self.assertIn("back 0/8", title)
        entries, warnings = volume.parse_notes(notes, SETTINGS)
        self.assertEqual(warnings, [])
        self.assertEqual(
            [(e["exercise"], e["sets"], e["load"], e["reps"]) for e in entries],
            [(e["name"], sets, load, None) for e, sets, load in plan],
        )

    def test_hinges_keep_reps_in_reserve(self):
        plan = [(exercise("Single-leg Romanian deadlift"), 3, 35)]
        _, notes = volume.format_task(plan, SETTINGS, [], DAY)
        self.assertIn("| leave 3 reps |", notes)

    def test_edits(self):
        entries, warnings = volume.parse_notes(
            "- single-arm row | 50 lbs | 10-15 reps | Sets: 2 | last-set reps: 12\n"
            "- Handle pushup | 10-20 reps | sets: | last-set reps:\n"
            "- Swimming | sets: 3\n"
            "just a comment",
            SETTINGS,
        )
        self.assertEqual(
            [(e["exercise"], e["sets"], e["load"], e["reps"]) for e in entries],
            [("Single-arm row", 2, 50, 12), ("Handle pushup", 0, None, None),
             ("Swimming", 3, None, None)],
        )
        self.assertEqual(entries[2]["credits"], {})
        self.assertEqual(len(warnings), 2)


if __name__ == "__main__":
    unittest.main()
