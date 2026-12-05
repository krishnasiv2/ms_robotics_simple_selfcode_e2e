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

Follow [PROJECT_GUIDE.md](PROJECT_GUIDE.md) for the full ROS 2 Jazzy / Gazebo
Harmonic, Docker, Ollama, copy, and build steps, and
[REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md) to view Gazebo.
Copy this project to a **new** server directory, without overwriting the
reference project or remote edits. Install Docker Engine and Ollama separately,
and install a coding model supported by your hardware. Start Ollama and confirm
the selected model appears in `ollama list`. The server also needs Python 3.
Do not expose the Ollama API or Docker daemon to the public network.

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

Replace `YOUR_LOCAL_CODING_MODEL` with the exact installed Ollama model name:

```bash
python3 improve.py --model YOUR_LOCAL_CODING_MODEL \
  --goal "Reduce oscillation when choosing a turn while preserving stop behavior"
```

The generated files and build log are saved under `runs/<run-id>/attempt-N/`.
The original controller is not modified. A nonzero exit means no candidate
passed or the model/container failed. Check `test.log` for each failed build;
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#6-why-might-generation-fail) lists common
error messages. Use `--attempts 1` through `--attempts 5` to change the retry
limit, and `--ollama-url` for a model on another private-network computer.
Each model request may take up to 10 minutes and each container test up to
5 minutes.

Run the workflow's own Python tests without Ollama or Docker:

```bash
python3 -m unittest discover -s tests -v
```

## Review and simulate

Review the candidate header, generated test, and `test.log` against the original.
Test cases can be incomplete or manipulate their own results. In particular,
verify behavior for missing scans, invalid ranges, blocked paths, and no-return
readings. Build the reviewed candidate in a separate workspace, leaving the
baseline intact, as shown in
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#7-review-and-simulate-a-candidate):

```bash
mkdir -p ~/candidate_ws
rm -rf ~/candidate_ws/src ~/candidate_ws/build ~/candidate_ws/install
cp -R ~/simple_robot_selfcode_ws/runs/<run-id>/attempt-N/src ~/candidate_ws/
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
colcon build --packages-select simple_robot
source install/setup.bash
colcon test --packages-select simple_robot --event-handlers console_direct+
colcon test-result --verbose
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
| Python workflow tests (`tests/test_improve.py`, 8 tests: model response parsing, private/public model URLs, staging without changing the baseline, retry with feedback, Docker start failure) | Passed on Windows with mocked Ollama and Docker |
| Public model address rejected (`--ollama-url http://8.8.8.8:11434`) | Verified: exits with an error before any request |
| Baseline ROS 2 C++ build and tests in this copy | Not yet run here; the code is copied unchanged from the reference project |
| Docker candidate build/test (`Dockerfile.test`) | Not yet run; Docker was unavailable during development |
| Generation with a real Ollama model | Not yet run |
| Gazebo simulation of baseline or candidates | Not yet run |
| Robot or edge hardware (amd64/arm64) | Not tested |

Run the setup and checks in [PROJECT_GUIDE.md](PROJECT_GUIDE.md) on the Ubuntu
server to complete validation before relying on the workflow.
