import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import trial_metrics


def trial(changes_per_min, forward_m=2.0, stopped_s=0.0, collision=False, seconds=60):
    return {"seconds": seconds, "samples": 600, "direction_changes_per_min": changes_per_min,
            "commanded_forward_m": forward_m, "stopped_s": stopped_s, "collision": collision}


class MetricsTests(unittest.TestCase):
    def test_counts_turn_direction_changes_and_motion(self):
        # 1 s forward, then left, right, left turns of 0.5 s each, then 0.5 s stopped (10 Hz)
        rows = ([(0.2, 0.0)] * 10 + [(0.0, 0.65)] * 5 + [(0.0, -0.65)] * 5
                + [(0.0, 0.65)] * 5 + [(0.0, 0.0)] * 5)
        result = trial_metrics.compute_metrics(rows, seconds=3)
        self.assertEqual(result["direction_changes"], 2)
        self.assertEqual(result["forward_s"], 1.0)
        self.assertEqual(result["turning_s"], 1.5)
        self.assertEqual(result["longest_turn_s"], 1.5)
        self.assertEqual(result["stopped_s"], 0.5)
        self.assertEqual(result["commanded_forward_m"], 0.2)
        self.assertEqual(result["warnings"], [])

    def test_warns_when_no_or_too_few_commands(self):
        self.assertIn("No /cmd_vel", trial_metrics.compute_metrics([], 60)["warnings"][0])
        few = trial_metrics.compute_metrics([(0.2, 0.0)] * 10, 60)
        self.assertIn("Only 10 commands", few["warnings"][0])

    def test_reads_csv_and_skips_partial_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cmd_vel.csv"
            path.write_text("0.2,0.0,0.0,0.0,0.0,0.0\nnot,a,number,0,0,0\n0.0,0.0,0.0,0.0,0.0,-0.6\n0.2,0.0\n")
            self.assertEqual(trial_metrics.read_twists(path), [(0.2, 0.0), (0.0, -0.6)])


class VerdictTests(unittest.TestCase):
    def test_fewer_changes_without_losing_motion_is_promising(self):
        code, message = trial_metrics.verdict([trial(6)], [trial(2)])
        self.assertEqual(code, 0)
        self.assertIn("PROMISING", message)

    def test_any_candidate_collision_rejects(self):
        self.assertEqual(trial_metrics.verdict([trial(6)], [trial(1, collision=True)])[0], 1)

    def test_less_oscillation_by_getting_stuck_is_not_better(self):
        code, message = trial_metrics.verdict([trial(6, forward_m=2.0)], [trial(0, forward_m=0.5)])
        self.assertEqual(code, 1)
        self.assertIn("stuck", message)

    def test_baseline_without_oscillation_is_inconclusive(self):
        code, message = trial_metrics.verdict([trial(0)], [trial(0)])
        self.assertEqual(code, 1)
        self.assertIn("INCONCLUSIVE", message)

    def test_missing_trials_or_different_durations_need_more_data(self):
        self.assertEqual(trial_metrics.verdict([], [trial(1)])[0], 2)
        self.assertEqual(trial_metrics.verdict([trial(6, seconds=60)], [trial(2, seconds=30)])[0], 2)


class CompareCommandTests(unittest.TestCase):
    def test_compares_only_trials_of_the_current_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            observations = Path(directory)
            for name, sha, changes in (("baseline-1", "base", 6), ("baseline-2", "old", 0),
                                       ("candidate-1", "cand", 2)):
                (observations / name).mkdir()
                metrics = dict(trial(changes), header_sha=sha, forward_s=50, turning_s=10,
                               longest_turn_s=3, label=name.split("-")[0])
                (observations / name / "metrics.json").write_text(json.dumps(metrics))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = trial_metrics.main(["compare", directory, "--baseline-sha", "base",
                                           "--candidate-sha", "cand"])
        self.assertEqual(code, 0)
        self.assertIn("1 baseline trial(s) vs 1 candidate trial(s)", output.getvalue())


if __name__ == "__main__":
    unittest.main()
