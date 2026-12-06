# ROS 2 simulation with generated controller candidates

This project copies the robot simulation from `ms_robotics_simple_e2e` and adds
an experimental local-model improvement loop. It is currently **simulation only**:
do not connect a generated controller to a physical robot until it passes the
real-robot steps below. No test here is a safety certification.

The original C++ node follows lidar readings and stops on stale scans. Gazebo
Harmonic simulates the robot; ROS 2 Jazzy bridges `/scan` and `/cmd_vel`. The
baseline is reactive and can become stuck. The copied controller is unchanged.

## What is autonomous?

`improve.py` asks a locally running Ollama model for a complete replacement
decision header and additional C++ Google Tests. It stages each attempt in a
separate directory, builds the ROS package, runs the original and generated
tests in a restricted Docker container, and gives build/test output back to the
model for up to three attempts by default. This is **test-feedback-based
iteration**, not online reinforcement learning, automatic fault recovery of a
running robot, or proof of improvement. It does not collect Gazebo telemetry.

Candidates are never installed or run in the normal simulation automatically.
Generated tests can be weak or misleading; passing them does not establish
correct navigation, collision avoidance, or Gazebo integration. A human must
inspect the candidate and test it in simulation before manually adopting it.

## Do I need a local open-source model?

For the implemented generation loop, yes: it expects a locally installed Ollama
model. The original simulation does not need any model. In general, a cloud
model or a deterministic parameter search could be used instead, but neither
is implemented here. A coding-capable model may need substantial RAM and can
still generate incorrect or unsafe code. Ollama and any selected model are
separate downloads; check the model's license and hardware requirements.
Prompts include your source and test logs. By default they are sent only to
`127.0.0.1:11434`; `--ollama-url` can select a model on a private robot or edge
network (see below).

## Prepare the Ubuntu 24.04 server

Use the existing Ubuntu server via `ssh azureuser@130.131.248.86`. Follow
[PROJECT_GUIDE.md](PROJECT_GUIDE.md) for the full ROS 2 Jazzy / Gazebo
Harmonic, Docker, Ollama, copy, and build steps, and
[REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md) to view Gazebo.
Copy this project to a **new** server directory, without overwriting the
reference project or remote edits. Install Docker Engine and Ollama separately,
and install a coding model supported by your hardware. Start Ollama and confirm
the selected model appears in `ollama list`. The server also needs Python 3.
Do not expose the Ollama API or Docker daemon to the public network.

### 3. Copy the application from Windows

Open a **local PowerShell** terminal at this project's root directory. Create a
new workspace on the existing Ubuntu server, then copy the application files:

```powershell
ssh azureuser@130.131.248.86 'mkdir -p ~/simple_robot_selfcode_ws'
scp -r .\src .\tests .\.github .\.gitignore .\.dockerignore .\improve.py .\Dockerfile.test .\README.md .\PROJECT_GUIDE.md .\REMOTE_DESKTOP_SETUP.md azureuser@130.131.248.86:~/simple_robot_selfcode_ws/
```

Enter your SSH password when prompted. This copies the current local source and
workflow files, including uncommitted changes. It does not copy `runs/` or
overwrite the reference project's `~/simple_robot_ws` workspace.

Build the test image once (requires network access to download the base image
and Ubuntu packages):

```bash
cd ~/simple_robot_selfcode_ws
docker build -f Dockerfile.test -t simple-robot-test:jazzy .
```

Docker must be available to your user. Docker daemon access is privileged; use
a dedicated, disposable VM for generated code. The container uses no network,
a read-only root filesystem and input mount, a non-root user, dropped capabilities,
and resource limits. Docker is not a security boundary against all malicious
code or kernel/container escapes. Do not execute untrusted model output on a
shared or sensitive host.

## Generate, build, and test candidates

**Shortcut:** [AUTOMATION.md](AUTOMATION.md) runs the steps below, plus Gazebo
trials, comparison, and adoption, with one command each:
`./robot.sh generate`, `build`, `trial baseline`, `trial candidate`, `compare`,
and `adopt`. The manual commands follow.

In one remote SSH terminal that can run `docker run --rm hello-world`
(otherwise run `newgrp docker` first), with Gazebo stopped:

```bash
cd ~/simple_robot_selfcode_ws
set -o pipefail
MODEL=qwen2.5-coder:1.5b
python3 -u improve.py --model "$MODEL" --attempts 3 \
  --goal "Reduce left/right oscillation when obstacles are nearly symmetric, while keeping stop behavior on missing readings" \
  2>&1 | tee "generation-$(date +%Y%m%d-%H%M%S).log"
```

`qwen2.5-coder:1.5b` suits an 8 GB CPU-only VM. On a 16 GB or larger CPU-only
VM, use `MODEL=qwen2.5-coder:7b` and add `--model-timeout 1800`; with a GPU, the
7B model works with the default timeout. See
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#c-ollama-and-a-local-coding-model) section 2C
for model choice, and [section 5](PROJECT_GUIDE.md#5-generate-candidates) for the
run steps and monitoring.

The generated files and build log are saved under `runs/<run-id>/attempt-N/`.
The original controller is not modified. A nonzero exit means no candidate
passed or the model/container failed. Check `test.log` for each failed build;
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#6-why-might-generation-fail) lists common
error messages. Use `--attempts 1` through `--attempts 5` to change the retry
limit, `--model-timeout` (60-3600 seconds, default 600) to wait longer for a
slow CPU-only model, and `--ollama-url` for a model on another private-network
computer. Before calling the model, `improve.py` checks that Docker and the
test image are usable. It removes a Markdown fence wrapped around a whole file,
and rejects a reply that cannot compile (for example, tests in the header)
before building it.
Each model request may take up to `--model-timeout` and each container test up to
5 minutes.

Run the workflow's own Python tests without Ollama or Docker:

```bash
python3 -m unittest discover -s tests -v
```

## GitHub CI

[ros2-ci.yml](.github/workflows/ros2-ci.yml) runs on every push, pull request,
or manual **Run workflow** in the repository's **Actions** tab. Its three jobs:

| Job | What it checks |
| --- | --- |
| Jazzy build and tests | Builds `simple_robot` and runs its C++ unit tests with ROS 2 Jazzy |
| Candidate workflow tests | Runs the `improve.py` Python tests (no model or Docker) |
| Candidate test container | Builds `Dockerfile.test` and passes the baseline controller plus a known-good generated test through the same restricted container that `improve.py` uses |

CI does not run a model, generate candidates, launch Gazebo, connect to your
server, or deploy anything. Passing CI does not prove the robot moves correctly.
To require passing checks before merging, add a GitHub branch rule or ruleset.

## Review and simulate

Review the candidate header, generated test, and `test.log` against the original.
Test cases can be incomplete or manipulate their own results. In particular,
verify behavior for missing scans, invalid ranges, blocked paths, and no-return
readings. Build the reviewed candidate in a separate workspace, leaving the
baseline intact, as shown in
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#7-review-and-simulate-a-candidate):

```bash
cd ~/simple_robot_selfcode_ws
ATTEMPT=$(grep -h 'Build and tests passed:' "$(ls -t generation-*.log | head -n 1)" | sed 's/.*passed: //')
echo "Passing candidate: ${ATTEMPT:-none}"
mkdir -p ~/candidate_ws
rm -rf ~/candidate_ws/src ~/candidate_ws/build ~/candidate_ws/install ~/candidate_ws/log
cp -R "$ATTEMPT/src" ~/candidate_ws/
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
colcon build --packages-select simple_robot
source install/setup.bash
colcon test --packages-select simple_robot --event-handlers console_direct+
colcon test-result --verbose
```

Continue only if a passing candidate was found and the build and tests succeed.
Then launch it from a fresh terminal inside the remote desktop (section 7,
step 3 of the guide):

```bash
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 launch simple_robot simulation.launch.py
```

Run Gazebo from a working graphical remote desktop
([REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md)). Observe `/scan`, `/cmd_vel`, and the robot in multiple obstacle layouts.
The image tests only C++ decision logic: **there is no automated Gazebo
integration, collision, progress, or generated simulation test yet**.
The GPU lidar needs rendering even for headless Gazebo. A failed manual simulation
must not be treated as a successful candidate.

## Preparing for real robots later

The workflow is portable to a robot's onboard computer or a nearby edge computer,
but the generated controller is **not approved for physical robots**.

- **Model location:** Run Ollama on the same machine (default), or on a private
  robot/edge network and pass its base URL, for example
  `--ollama-url http://192.168.1.20:11434`. Only `localhost` and loopback,
  private (`10.x`, `172.16-31.x`, `192.168.x`, IPv6 `fd00::/8`), and link-local
  IP addresses are accepted, so source is not sent to public hosts. Hostnames
  such as `robot.local` and carrier-grade NAT/VPN addresses such as Tailscale's
  `100.x` are rejected; use the IP address or an SSH tunnel instead.
- **Prefer an SSH tunnel to a remote model.** Ollama's API has no authentication
  or encryption, and prompts contain your source code. Instead of opening port
  11434 on the robot/edge computer, keep Ollama bound to its localhost and
  forward it:

  ```bash
  ssh -N -L 127.0.0.1:11434:127.0.0.1:11434 <user>@<edge-or-robot-computer>
  ```

  Keep that terminal open and run `improve.py` without `--ollama-url`. If you
  must expose Ollama on a network instead, restrict it with a host firewall or
  VPN and never expose it to the internet.
- **Hardware:** Ollama and the `ros:jazzy-ros-base-noble` test image support
  Linux amd64 and arm64. Choose a model that fits the computer's RAM/GPU. Build
  the test image on the target architecture.
- **Never generate or test on a robot while it can move.** Model inference, C++
  builds, and Docker consume CPU, memory, and power and can delay real-time
  control. Use a separate edge computer, or run generation on the robot only in a
  maintenance state with motors disabled and the robot physically secured.
- **No over-the-air self-deployment.** `improve.py` never installs a candidate.
  Keep it that way: deploy only reviewed, versioned builds through your normal
  release process, with a tested rollback to the previous controller.

Before a candidate drives physical hardware, it needs separate engineering
and safety review. At minimum, that should include:

1. An independent hardware emergency stop and safety layer that generated code
   cannot bypass, including velocity limits and a command-timeout stop.
2. Robot-specific geometry, sensor placement, braking distance, and thresholds;
   the simulation values in this project are not calibrated for a real robot.
3. Simulation, hardware-in-the-loop, and controlled field tests with the wheels
   raised first, then at low speed in a clear, restricted area.
4. Real sensor failure cases: missing, stale, noisy, reflective, transparent,
   and blocked lidar readings.
5. Applicable robot safety standards and site regulations for the deployment.

## Validation status

| Check | Status |
| --- | --- |
| Python workflow tests (`tests/test_improve.py`, 16 tests: model response parsing, private/public model URLs, staging without changing the baseline, retry from the approved header with failure feedback, Docker preflight and permission errors, fence removal, rejecting mixed-up candidates, model timeout) | Passed on Windows with mocked Ollama and Docker |
| Public model address rejected (`--ollama-url http://8.8.8.8:11434`) | Verified: exits with an error before any request |
| Baseline ROS 2 C++ build and tests in this copy | Not yet run here; the code is copied unchanged from the reference project |
| Docker candidate build/test (`Dockerfile.test`) | Not yet run; Docker was unavailable during development. The CI "Candidate test container" job runs it on GitHub |
| Generation with a real Ollama model | Not yet run |
| Gazebo simulation of baseline or candidates | Not yet run |
| Robot or edge hardware (amd64/arm64) | Not tested |
| `trial_metrics.py` tests (`tests/test_trial_metrics.py`, 9 tests: metrics, CSV parsing, verdicts, comparison) | Passed on Windows and on Ubuntu 20.04 (WSL) |
| `robot.sh` lint and tests (`tests/test_robot_sh.py`, 11 tests: result, review, rejection, next step, usage errors, `stop-sim`, trial refusal during a running simulation, per-resource locks, messages while a generation runs, automatic clean-up of leftover processes holding a lock) | ShellCheck clean; tests passed with bash 5.0 on Ubuntu 20.04 (WSL) using simulated runs |
| `robot.sh` with ROS 2, Docker, Ollama, and Gazebo (`generate`, `build`, `trial`, `adopt`) | Not yet run on the Ubuntu 24.04 VM |
| `sync_to_vm.ps1` and `tools/sync_apply.sh` | Packing tested on Windows; applying tested in WSL Ubuntu (first sync, repeat sync keeping results and `robot.conf`, refusal for an adopted controller, `-Force`, refusal during a generation); not yet run against the VM over SSH |

Run the setup and checks in [PROJECT_GUIDE.md](PROJECT_GUIDE.md) on the Ubuntu
server to complete validation before relying on the workflow.
