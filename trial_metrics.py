#!/usr/bin/env python3
"""Summarize and compare /cmd_vel recordings made by './robot.sh trial'."""

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

MOVING = 0.01  # m/s or rad/s below which a command counts as zero
EXPECTED_RATE_HZ = 10.0  # the controller publishes every 100 ms

# (key, label, True if a higher value is better)
MEASURES = [
    ("direction_changes_per_min", "Left/right turn changes per minute", False),
    ("longest_turn_s", "Longest turn in place (s)", False),
    ("turning_s", "Time turning in place (s)", False),
    ("forward_s", "Time driving forward (s)", True),
    ("commanded_forward_m", "Commanded forward distance (m)", True),
    ("stopped_s", "Time stopped (s)", False),
]


def read_twists(path):
    """Return (linear.x, angular.z) pairs from 'ros2 topic echo --csv /cmd_vel' output."""
    rows = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split(",")
        if len(parts) != 6:
            continue
        try:
            values = [float(part) for part in parts]
        except ValueError:
            continue
        if all(math.isfinite(value) for value in values):
            rows.append((values[0], values[5]))
    return rows


def compute_metrics(rows, seconds):
    samples = len(rows)
    result = {"samples": samples, "seconds": seconds, "warnings": []}
    if samples == 0:
        result["warnings"].append("No /cmd_vel messages were recorded; the controller was not running.")
        return result
    dt = seconds / samples
    forward = turning = stopped = changes = streak = longest = 0
    last_sign = 0
    distance = 0.0
    for linear, angular in rows:
        moving_forward = linear > MOVING
        rotating = abs(angular) > MOVING
        if moving_forward:
            forward += 1
            distance += linear * dt
        if rotating and not moving_forward:
            turning += 1
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 0
        if abs(linear) <= MOVING and not rotating:
            stopped += 1
        if rotating:
            sign = 1 if angular > 0 else -1
            if last_sign and sign != last_sign:
                changes += 1
            last_sign = sign
    result.update({
        "forward_s": round(forward * dt, 1),
        "turning_s": round(turning * dt, 1),
        "stopped_s": round(stopped * dt, 1),
        "direction_changes": changes,
        "direction_changes_per_min": round(changes * 60.0 / seconds, 1),
        "longest_turn_s": round(longest * dt, 1),
        "commanded_forward_m": round(distance, 2),
    })
    if samples < seconds * EXPECTED_RATE_HZ * 0.5:
        result["warnings"].append(
            f"Only {samples} commands in {seconds} s (expected about "
            f"{int(seconds * EXPECTED_RATE_HZ)}); the simulation or controller was slow.")
    return result


def print_trial(metrics):
    print(f"\nTrial summary ({metrics['label']}, {metrics['seconds']} s, "
          f"{metrics['samples']} velocity commands):")
    if metrics["samples"]:
        for key, label, _ in MEASURES:
            print(f"  {label:<38} {metrics[key]}")
    for warning in metrics["warnings"]:
        print(f"  Warning: {warning}")


def summarize(args):
    directory = Path(args.directory)
    metrics = compute_metrics(read_twists(directory / "cmd_vel.csv"), args.seconds)
    metrics.update({
        "label": args.label,
        "header_sha": args.header_sha,
        "source": args.source,
        "recorded": datetime.now().isoformat(timespec="seconds"),
        "collision": None,
    })
    (directory / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print_trial(metrics)
    return 0 if metrics["samples"] else 1


def set_collision(args):
    path = Path(args.directory) / "metrics.json"
    metrics = json.loads(path.read_text(encoding="utf-8"))
    metrics["collision"] = args.answer == "yes"
    path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    return 0


def load_trials(observations, label, header_sha):
    trials = []
    for path in sorted(Path(observations).glob(f"{label}-*/metrics.json")):
        try:
            metrics = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if metrics.get("header_sha") == header_sha and metrics.get("samples"):
            trials.append(metrics)
    return trials


def mean(trials, key):
    return round(sum(trial[key] for trial in trials) / len(trials), 2)


def verdict(baseline, candidate):
    """Return (exit_code, message): 0 promising, 1 not better, 2 not enough data."""
    if not baseline or not candidate:
        missing = "baseline" if not baseline else "candidate"
        return 2, f"No {missing} trial recorded yet. Run: ./robot.sh trial {missing}"
    if any(trial.get("collision") for trial in candidate):
        return 1, "REJECT: the candidate hit an obstacle in at least one trial."
    if {trial["seconds"] for trial in baseline} != {trial["seconds"] for trial in candidate}:
        return 2, "Trials have different durations; record both with the same number of seconds."
    base_changes = mean(baseline, "direction_changes_per_min")
    cand_changes = mean(candidate, "direction_changes_per_min")
    base_distance = mean(baseline, "commanded_forward_m")
    if mean(candidate, "commanded_forward_m") < 0.8 * base_distance:
        return 1, "NOT BETTER: the candidate drives noticeably less; it may be getting stuck."
    if mean(candidate, "stopped_s") > mean(baseline, "stopped_s") + 0.1 * candidate[0]["seconds"]:
        return 1, "NOT BETTER: the candidate spends much more time stopped."
    if base_changes == 0:
        return 1, ("INCONCLUSIVE: the baseline did not oscillate in these trials, so there is "
                   "nothing to reduce. Try a more symmetric obstacle layout (guide section 10C).")
    if cand_changes < base_changes:
        return 0, ("PROMISING: fewer left/right turn changes without losing forward motion. "
                   "Confirm visually, repeat in other layouts, then: ./robot.sh adopt")
    return 1, "NOT BETTER: the candidate does not reduce left/right turn changes."


def compare(args):
    baseline = load_trials(args.observations, "baseline", args.baseline_sha)
    candidate = load_trials(args.observations, "candidate", args.candidate_sha)
    code, message = verdict(baseline, candidate)
    if args.quiet:
        return code
    print(f"\nComparison: {len(baseline)} baseline trial(s) vs {len(candidate)} candidate trial(s)")
    if baseline and candidate:
        print(f"  {'Measure (average per trial)':<38} {'Baseline':>9} {'Candidate':>10}  Better?")
        for key, label, higher_is_better in MEASURES:
            base, cand = mean(baseline, key), mean(candidate, key)
            if base == cand:
                better = "same"
            else:
                better = "yes" if (cand > base) == higher_is_better else "no"
            print(f"  {label:<38} {base:>9} {cand:>10}  {better}")
        for name, trials in (("baseline", baseline), ("candidate", candidate)):
            hits = sum(1 for trial in trials if trial.get("collision"))
            unknown = sum(1 for trial in trials if trial.get("collision") is None)
            note = f", {unknown} not recorded" if unknown else ""
            print(f"  Collisions ({name}): {hits} of {len(trials)} trial(s){note}")
    print(f"\n{message}")
    print("These are commanded velocities, not measured positions; watch Gazebo for collisions.")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    summary = commands.add_parser("summarize")
    summary.add_argument("directory")
    summary.add_argument("--label", required=True)
    summary.add_argument("--seconds", type=int, required=True)
    summary.add_argument("--header-sha", required=True)
    summary.add_argument("--source", default="")
    collision = commands.add_parser("set-collision")
    collision.add_argument("directory")
    collision.add_argument("answer", choices=["yes", "no"])
    comparison = commands.add_parser("compare")
    comparison.add_argument("observations")
    comparison.add_argument("--baseline-sha", required=True)
    comparison.add_argument("--candidate-sha", required=True)
    comparison.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    handler = {"summarize": summarize, "set-collision": set_collision, "compare": compare}
    return handler[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
