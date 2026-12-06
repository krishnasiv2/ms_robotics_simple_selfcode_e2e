import os
import shutil
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
HEADER = "src/simple_robot/include/simple_robot/obstacle_avoidance.hpp"
GENERATED_TEST = "src/simple_robot/test/test_generated.cpp"


@unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "robot.sh needs Linux bash")
class RobotScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "ws"
        self.root.mkdir()
        for name in ("robot.sh", "trial_metrics.py"):
            shutil.copy(PROJECT / name, self.root / name)
        shutil.copytree(PROJECT / "src", self.root / "src")
        # A fake ROS path keeps tests fast and offline even on a VM with ROS installed.
        self.env = {**os.environ, "HOME": self.temp.name,
                    "ROBOT_ROS_SETUP": str(Path(self.temp.name) / "no-ros/setup.bash"),
                    "ROBOT_GENERATOR_PATTERN": f"robot-test-fake-generator-{os.getpid()}"}
        self.env.pop("DISPLAY", None)

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, *args):
        return subprocess.run(["bash", str(self.root / "robot.sh"), *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=60)

    def make_run(self, header=None, test="TEST(Generated, Stops) {}\n", passed=True, test_log=None):
        attempt = self.root / "runs" / "abc123" / "attempt-1"
        shutil.copytree(self.root / "src", attempt / "src")
        if header is not None:
            (attempt / HEADER).write_text(header)
        (attempt / GENERATED_TEST).write_text('#include "simple_robot/obstacle_avoidance.hpp"\n' + test)
        lines = [f"Generating attempt 1/1 in {attempt.parent}"]
        if passed:
            lines.append(f"Build and tests passed: {attempt}")
        else:
            (attempt / "test.log").write_text(test_log or "")
            lines += [f"Attempt 1 failed; see {attempt}/test.log",
                      "No candidate passed; approved source was not changed."]
        (self.root / "generation-20261205-000000.log").write_text("\n".join(lines) + "\n")
        return attempt

    def changed_header(self):
        original = (self.root / HEADER).read_text()
        return original.replace("constexpr double stop_distance = 0.65;",
                                "constexpr double stop_distance = 0.70;")

    def test_passing_changed_candidate_is_reviewed_and_remembered(self):
        attempt = self.make_run(self.changed_header())
        result = self.run_script("result")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("+  constexpr double stop_distance = 0.70;", result.stdout)
        self.assertIn("Automatic checks passed", result.stdout)
        self.assertIn("Next: ./robot.sh build", result.stdout)
        self.assertEqual((self.root / ".robot/last_candidate").read_text().strip(), str(attempt))
        history = self.run_script("history")
        self.assertIn("generate  passed", history.stdout)

    def test_unchanged_logic_is_rejected_and_not_built(self):
        self.make_run()
        result = self.run_script("result")
        self.assertIn("Decision logic unchanged", result.stdout)
        self.assertIn("REJECT", result.stdout)
        build = self.run_script("build")
        self.assertEqual(build.returncode, 1)
        self.assertIn("failed the automatic checks", build.stderr)

    def test_failed_run_explains_rejection(self):
        self.make_run(passed=False, test_log="Rejected before build:\n- The header must not contain tests.\n")
        result = self.run_script("result")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The header must not contain tests", result.stdout)
        self.assertIn("Next: ./robot.sh generate", result.stdout)

    def test_next_step_guides_a_new_user(self):
        result = self.run_script()
        self.assertIn("./robot.sh doctor, then ./robot.sh generate", result.stdout)

    def test_usage_errors_and_trial_without_display(self):
        self.assertEqual(self.run_script("unknown").returncode, 2)
        self.assertEqual(self.run_script("trial", "sideways").returncode, 2)
        self.assertEqual(self.run_script("trial", "baseline", "5").returncode, 2)
        trial = self.run_script("trial", "baseline")
        self.assertEqual(trial.returncode, 1)
        self.assertIn("INSIDE the remote desktop", trial.stderr)

    def start_fake_simulation(self):
        # A unique name so the test never matches, or stops, a real simulation.
        marker = f"robot-test-fake-sim-{os.getpid()}"
        self.env["ROBOT_SIM_PATTERN"] = marker
        process = subprocess.Popen(["bash", "-c", f'exec -a "{marker}" sleep 120'])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_stop_sim_stops_leftover_simulation(self):
        process = self.start_fake_simulation()
        result = self.run_script("stop-sim")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Simulation stopped.", result.stdout)
        self.assertIsNotNone(process.wait(timeout=5))
        self.assertIn("No simulation is running.", self.run_script("stop-sim").stdout)

    def test_trial_refuses_while_a_simulation_runs(self):
        self.start_fake_simulation()
        (self.root / "install").mkdir()
        (self.root / "install/setup.bash").write_text("")
        self.env["DISPLAY"] = ":99"
        trial = self.run_script("trial", "baseline")
        self.assertEqual(trial.returncode, 1)
        self.assertIn("./robot.sh stop-sim", trial.stderr)

    def test_commands_needing_a_candidate_mention_a_running_generation(self):
        marker = self.env["ROBOT_GENERATOR_PATTERN"]
        process = subprocess.Popen(["bash", "-c", f'exec -a "{marker}" sleep 120'])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for command in (["review"], ["build"], ["compare"]):
            result = self.run_script(*command)
            self.assertEqual(result.returncode, 1)
            self.assertIn("A generation is still running", result.stderr)
            self.assertIn("./robot.sh status", result.stderr)
        self.assertIn("./robot.sh status", self.run_script().stdout)

    def hold_lock(self, name):
        state = self.root / ".robot"
        state.mkdir(exist_ok=True)
        holder = subprocess.Popen(["flock", str(state / f"{name}.lock"), "sleep", "60"])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        # robot.sh records who holds each lock; do the same for the simulated command.
        (state / f"{name}.lock.info").write_text(
            f"{holder.pid}|PID {holder.pid}: ./robot.sh build, since 11:00:00\n")
        for _ in range(50):  # wait until flock holds the lock
            probe = subprocess.run(["flock", "-n", str(state / f"{name}.lock"), "true"])
            if probe.returncode != 0:
                return
            subprocess.run(["sleep", "0.1"])
        self.fail("lock holder did not start")

    def test_conflicting_command_waits_for_its_lock(self):
        self.make_run(self.changed_header())
        self.run_script("result")
        self.hold_lock("candidate")
        build = self.run_script("build")
        self.assertEqual(build.returncode, 1)
        self.assertIn("is using the candidate workspace", build.stderr)
        self.assertIn("held by PID", build.stderr)

    def test_running_trial_does_not_block_unrelated_commands(self):
        self.make_run(self.changed_header())
        self.run_script("result")
        self.hold_lock("simulation")
        build = self.run_script("build")
        self.assertNotIn("is using", build.stderr)

    def leftover_holding_lock(self, name, process_name, ignore_term=False):
        # A process left behind by an earlier command keeps the lock after robot.sh exits.
        lock = self.root / ".robot" / f"{name}.lock"
        lock.parent.mkdir(exist_ok=True)
        trap = 'trap "" TERM; ' if ignore_term else ""
        process = subprocess.Popen(
            ["bash", "-c", f'{trap}exec 6>"{lock}"; flock -s 6; exec -a "{process_name}" sleep 60'])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(50):
            if subprocess.run(["flock", "-n", str(lock), "true"]).returncode != 0:
                return process
            subprocess.run(["sleep", "0.1"])
        self.fail("leftover process did not take the lock")

    def start_trial_setup(self):
        (self.root / "install").mkdir()
        (self.root / "install/setup.bash").write_text("")
        self.env["DISPLAY"] = ":99"
        self.env["ROBOT_SIM_PATTERN"] = f"robot-test-no-sim-{os.getpid()}"

    def test_leftovers_holding_a_lock_are_stopped(self):
        # As seen on the VM: stuck 'ros2 topic echo' processes from an earlier trial,
        # one of which ignores the normal stop signal.
        self.start_trial_setup()
        timeout = self.leftover_holding_lock("simulation", "timeout 5 ros2 topic echo /scan")
        stuck = self.leftover_holding_lock("simulation", "python3 ros2 topic echo /scan",
                                           ignore_term=True)
        trial = self.run_script("trial", "baseline")
        self.assertIn("Stopping processes left behind", trial.stdout)
        self.assertIn("timeout 5 ros2 topic echo /scan", trial.stdout)
        self.assertIn("python3 ros2 topic echo /scan", trial.stdout)
        self.assertIn("ROS 2 Jazzy not found", trial.stderr)  # got past the lock
        self.assertIsNotNone(timeout.wait(timeout=5))
        self.assertIsNotNone(stuck.wait(timeout=5))


    def fake_ros(self):
        """A fake 'ros2' so a whole trial runs without ROS or Gazebo."""
        self.start_trial_setup()
        fake_setup = Path(self.temp.name) / "fake-ros/setup.bash"
        fake_setup.parent.mkdir()
        fake_setup.write_text("")
        self.env["ROBOT_ROS_SETUP"] = str(fake_setup)
        self.launch_marker = f"robot-test-fake-launch-{os.getpid()}"
        bin_dir = Path(self.temp.name) / "bin"
        bin_dir.mkdir()
        ros2 = bin_dir / "ros2"
        ros2.write_text(f"""#!/bin/bash
# Like the real ROS tools, handle Ctrl+C even when started in the background.
WAIT_FOR_CTRL_C='import signal, sys, time; signal.signal(signal.SIGINT, lambda *a: sys.exit(0)); time.sleep(300)'
case "$1 $2" in
  "pkg prefix") echo "{self.root}/install/simple_robot" ;;
  "launch simple_robot") exec -a "{self.launch_marker}" python3 -c "$WAIT_FOR_CTRL_C" ;;
  "bag record") mkdir -p "$4"; exec python3 -c "$WAIT_FOR_CTRL_C" ;;
  "topic echo")
    if [[ " $* " == *" --once "* ]]; then exit 0; fi
    while true; do echo "0.2,0.0,0.0,0.0,0.0,0.0"; sleep 0.1; done ;;
esac
""")
        ros2.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"

    def launch_running(self):
        return subprocess.run(["pgrep", "-f", self.launch_marker]).returncode == 0

    def test_trial_records_summarizes_and_stops_gazebo(self):
        self.fake_ros()
        trial = self.run_script("trial", "baseline", "10")
        self.assertEqual(trial.returncode, 0, trial.stderr)
        self.assertIn("Trial summary (baseline, 10 s", trial.stdout)
        metrics = list((self.root / "observations").glob("baseline-*/metrics.json"))
        self.assertEqual(len(metrics), 1)
        self.assertIn('"forward_s"', metrics[0].read_text())
        self.assertFalse(self.launch_running())

    def test_ctrl_c_cancels_a_trial_promptly(self):
        self.fake_ros()
        trial = subprocess.Popen(["bash", str(self.root / "robot.sh"), "trial", "baseline", "60"],
                                 cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
        self.addCleanup(trial.kill)
        output = []
        for line in trial.stdout:
            output.append(line)
            if "Recording for" in line:
                break
        trial.send_signal(signal.SIGINT)  # what Ctrl+C sends
        trial.wait(timeout=15)  # previously ignored until the 60 s recording ended
        output.append(trial.stdout.read())
        self.assertEqual(trial.returncode, 130)
        self.assertIn("Cancelling the trial", "".join(output))
        self.assertFalse(self.launch_running())
        self.assertEqual(list((self.root / "observations").glob("*/metrics.json")), [])

if __name__ == "__main__":
    unittest.main()
