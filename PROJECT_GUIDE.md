# Robot simulation with generated controllers: setup, behavior, and experiments

## 1. What is this project?

This project extends the beginner ROS 2 C++ / Gazebo Harmonic robot from
`ms_robotics_simple_e2e` with an experimental **candidate-generation loop**:

1. A locally running open-source model (through Ollama) writes a new
   obstacle-avoidance decision header and additional C++ tests for a goal you give it.
2. `improve.py` rejects unusable replies (empty or missing code), unchanged
   headers, and code that cannot compile, then builds and tests the rest in an
   isolated Docker container.
3. Rejections and build/test failures are fed back to the model for another
   attempt (up to `--attempts`).
4. A passing candidate is saved for **human review**. It is never installed,
   launched, or deployed automatically.

After a candidate passes, you decide what happens to it, step by step:

| Step | Command | What it does |
| --- | --- | --- |
| Review | `./robot.sh review` | Shows the code diff, the generated tests, and automatic safety checks |
| Build | `./robot.sh build` | Builds and tests it in a separate workspace, `~/candidate_ws`; the approved robot is not touched |
| Simulate | `./robot.sh trial baseline`, `./robot.sh trial candidate` | Runs each controller in Gazebo for 60 s and records turn changes, forward time, and collisions |
| Compare | `./robot.sh compare` | Shows whether the candidate behaved better than the baseline |
| Adopt or undo | `./robot.sh adopt`, `./robot.sh rollback` | Makes the candidate the approved controller, with a backup to undo it |

`robot.sh` wraps all of these and prints the next command after each step; see
`AUTOMATION.md`. For a proof of concept on a small VM where the model cannot
produce a passing change, `./robot.sh generate --fallback --attempts 0` supplies a
built-in candidate instead. It is clearly marked as **not model-generated** and
passes the same checks (section 5).

The world is unchanged from the reference project:

- A blue robot with two driven wheels and a rear spherical support.
- A simulated 360-degree laser scanner (lidar).
- Three static orange box obstacles and a ground plane.

The robot uses **reactive obstacle avoidance**, not navigation to a destination.
It has no map, goal, route planner, or memory. The project is currently
simulation only and is not a safety controller for a physical robot.

### What "self-improving" means here

| Claim | In this project |
| --- | --- |
| Writes its own code | Yes: the local model writes the decision header and C++ tests |
| Self-healing | Only at build/test time: failures are returned to the model for a retry |
| Self-improving | Proposes candidates toward a goal you give it; improvement is **not** proven |
| Learns while driving | No: no reinforcement learning, telemetry, or online adaptation |
| Changes the running robot | No: a person reviews, builds, and launches every candidate |

Generated tests can be weak or wrong. Passing them does not prove that the robot
avoids obstacles in Gazebo.

### What is a candidate, and why?

A **candidate** is a proposed new version of the robot's decision logic: a
possible replacement for the current controller that is not approved yet.

Each candidate is a folder, `runs/<run-id>/attempt-N/` (or `attempt-fallback`),
containing:

- **A new header**, `obstacle_avoidance.hpp`, with a changed `choose_motion()`:
  the function that looks at the lidar scan and decides `forward`, `turn_left`,
  `turn_right`, or `stop`.
- **New tests**, `test_generated.cpp`, which check the new behavior.
- **A copy of the rest of the project**, so the candidate can be built on its own.
- **A `test.log`** with the result of its Docker build and tests.

Only the decision logic changes. The ROS node, speeds, world, and launch file stay
the same.

**Why candidates exist:** the model's code is not trusted, so it never replaces the
robot's controller directly. Each proposal has to pass a series of gates first:

| Gate | Question answered | Who decides |
| --- | --- | --- |
| Quick checks + Docker tests | Does it compile, change anything, and pass the baseline and new tests? | `improve.py`, automatically |
| `review` | Does the change make sense and still stop on missing readings? | You |
| `build` | Does it build as a real ROS package, separate from the approved robot? | `robot.sh`, in `~/candidate_ws` |
| `trial` + `compare` | Does the robot actually behave better in Gazebo than the baseline? | Measurements, then you |
| `adopt` | Should it become the new approved controller? | You (`rollback` undoes it) |

**Approved controller vs. candidate:**

- **Approved controller (baseline):** the code in `src/` that the robot runs today.
- **Candidate:** a challenger kept in `runs/` and `~/candidate_ws`. It replaces the
  approved code only if you run `adopt`.

## 2. Project setup on your remote server

The workflow uses one Ubuntu 24.04 server:

| Task | Where it runs |
| --- | --- |
| Copy files, SSH, SSH tunnel | Local Windows PowerShell |
| Install, build, test, `improve.py`, Ollama, Docker | Remote SSH terminal |
| Gazebo GUI and launch | Terminal inside the remote desktop |

Use your existing SSH connection, `azureuser@130.131.248.86`, for these instructions. Enter
passwords only at SSH or sudo prompts. Never put credentials in commands,
files, or chat. Verify the server's host-key fingerprint on first connection.

### A. ROS 2 Jazzy and Gazebo Harmonic

If the reference project already runs on this server, skip to B. Otherwise
follow the [official ROS 2 Jazzy installation guide](https://docs.ros.org/en/jazzy/Installation/Ubuntu-Install-Debs.html)
(or the reference project's README), then install the simulation and test tools:

```bash
sudo apt update
sudo apt install -y ros-jazzy-ros-base ros-jazzy-ros-gz \
  ros-jazzy-ament-cmake-gtest python3-colcon-common-extensions build-essential cmake
source /opt/ros/jazzy/setup.bash
ros2 pkg prefix ros_gz_sim
gz sim --versions
```

Gazebo should report Sim version 8 (Harmonic).

### B. Docker Engine

If `docker` reports `command not found`, it is not installed. On Ubuntu 24.04,
install the Ubuntu package and start the service:

```bash
sudo apt update
sudo apt install -y docker.io
sudo systemctl enable --now docker
sudo docker run --rm hello-world
```

`improve.py` invokes `docker` directly, so the `azureuser` account must be able
to use Docker without `sudo`. Add your account to the Docker group:

```bash
sudo usermod -aG docker azureuser
```

To apply the new group membership immediately in the current SSH terminal, run:

```bash
newgrp docker
```

`newgrp docker` starts a new shell, so a command pasted on the same line may not
run. Run the check on its own afterwards:

```bash
docker run --rm hello-world
```

Expect `Hello from Docker!`. The group applies only to that shell: every new
terminal needs `newgrp docker` again until you log out of SSH completely and
reconnect, which applies the membership to all new sessions.

If Docker is not active, check `sudo systemctl status docker --no-pager`.
Alternatively, install Docker Engine using the
[official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/).

Membership in the `docker` group is effectively equivalent to root access on
the server. Only grant it on a dedicated server or VM for generated code, not
on a shared or sensitive host.

### C. Ollama and a local coding model

Check whether Ollama is already installed:

```bash
ollama --version
```

If it reports `ollama: command not found`, install it using the
[official Linux installer](https://ollama.com/download/linux):

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

If the installer reports `Install complete` and warns that no NVIDIA/AMD GPU
was detected, Ollama is installed and will use the CPU. This warning is
informational, not an installation failure, but CPU inference is slow: choose
a small model below, and allow time for replies (each model reply waits up to
10 minutes by default; `--model-timeout` allows longer).

Verify the CLI and service:

```bash
ollama --version
sudo systemctl status ollama --no-pager
```

If the service is installed but stopped, start it:

```bash
sudo systemctl enable --now ollama
```

Check the VM's memory and whether it has a GPU (the installer's warning above
means it has none):

```bash
free -h
```

Choose a coding model that fits the VM, then pull it:

| VM | Model | Model timeout for `improve.py` |
| --- | --- | --- |
| CPU only, about 8 GB RAM (for example `vm-robotics-dev`) | `qwen2.5-coder:1.5b` | default (600 s) |
| CPU only, 16 GB or more RAM | `qwen2.5-coder:7b` | `--model-timeout 1800` |
| NVIDIA/AMD GPU | `qwen2.5-coder:7b` or larger | default (600 s) |

On the 8 GB CPU-only VM, the 7B model produced only about 0.8 tokens per second
and timed out after 10 minutes (section 6). The 1.5B model replied in about
5 minutes but writes weaker code.

```bash
ollama pull qwen2.5-coder:1.5b
ollama list
```

Use the exact name shown by `ollama list` in section 5. The models are examples;
check any model's license and hardware needs before use. Confirm the API is
local only:

```bash
curl -s http://127.0.0.1:11434/api/tags
```

Ollama's API has no authentication. Do not expose port 11434 to the internet.

### D. Copy the project from Windows

In **local PowerShell** at this project's root:

```powershell
ssh azureuser@130.131.248.86 'mkdir -p ~/simple_robot_selfcode_ws'
scp -r .\src .\tests .\.github .\.gitignore .\.dockerignore .\improve.py .\Dockerfile.test .\README.md .\PROJECT_GUIDE.md .\REMOTE_DESKTOP_SETUP.md azureuser@130.131.248.86:~/simple_robot_selfcode_ws/
```

This copies the current local source, tests, CI workflow, and setup guides,
including uncommitted changes. Use this new directory, so the reference
project's workspace is not overwritten. Do not copy a local `runs/` folder
over remote results.

### E. Build and test the baseline controller

In the **remote SSH terminal**:

```bash
cd ~/simple_robot_selfcode_ws
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-select simple_robot
```

Only after the build succeeds:

```bash
source install/setup.bash
colcon test --packages-select simple_robot --event-handlers console_direct+
colcon test-result --verbose
python3 -m unittest discover -s tests -v
```

The C++ tests check the baseline controller; the Python tests check `improve.py`
without needing Ollama or Docker.

### F. Build the candidate test image

Use an SSH terminal where `docker run --rm hello-world` works (step B; run
`newgrp docker` first in a new terminal). The build needs network access once
to download the ROS base image and packages; candidate tests later run without
network access.

```bash
cd ~/simple_robot_selfcode_ws
docker build -f Dockerfile.test -t simple-robot-test:jazzy .
```

#### Verify the image was built successfully

A successful legacy-builder run ends with messages similar to:

```text
Successfully built <image-id>
Successfully tagged simple-robot-test:jazzy
```

BuildKit may display different completion messages. Verify that the tagged image
exists:

```bash
docker image inspect simple-robot-test:jazzy --format '{{.Id}}'
```

Then check that its ROS and build tools work:

```bash
docker run --rm simple-robot-test:jazzy bash -c \
  'source /opt/ros/jazzy/setup.bash && ros2 pkg prefix rclcpp && colcon --help >/dev/null && g++ --version'
```

Expect a ROS package path and the compiler version, with no errors. This checks
the test image, not the robot simulation or generated code. The legacy-builder
warning alone does not mean the build failed.

#### Missing Dockerfile or legacy-builder warning

If the build reports `Dockerfile.test: no such file or directory`, the file is
missing from the remote workspace. Copy it from **local Windows PowerShell**:

```powershell
Set-Location 'D:\0.DEV_Local\Release4\ms_robotics_simple_selfcode_e2e'
scp .\Dockerfile.test azureuser@130.131.248.86:~/simple_robot_selfcode_ws/
```

Then verify the file and retry in the **remote SSH terminal**:

```bash
cd ~/simple_robot_selfcode_ws
ls -l Dockerfile.test
docker build -f Dockerfile.test -t simple-robot-test:jazzy .
```

The `DEPRECATED: The legacy builder is deprecated` message is a separate
warning, not the cause of the missing-file failure. Docker recommends installing
Buildx for future builds; see its [Buildx instructions](https://docs.docker.com/go/buildx/).

#### Docker socket permission denied during the build

If `Dockerfile.test` exists but the build reports
`permission denied ... unix:///var/run/docker.sock`, apply your Docker group
membership in the **same remote SSH terminal** and retry:

```bash
newgrp docker
cd ~/simple_robot_selfcode_ws
docker build -f Dockerfile.test -t simple-robot-test:jazzy .
```

`newgrp docker` starts a shell with the Docker group active; it does not update
other terminals that are already open. Alternatively, log out of SSH completely
and reconnect to apply your saved group membership. If access still fails,
check `id -nG` and follow the Docker group setup in section 2B.

The legacy-builder warning is unrelated to this permission error.

#### Why `Dockerfile.test` is needed

[Dockerfile.test](Dockerfile.test) builds the image that `improve.py` uses to
compile and test each model-written candidate in isolation:

1. **Generated code is untrusted.** Building and running the C++ tests executes
   whatever the model wrote, which could be buggy or harmful (deleting files,
   endless loops, network calls). The container limits the damage:
   - no network access, so code cannot download anything or send your source out;
   - a read-only file system and a read-only copy of the candidate;
   - a non-root user with no special permissions;
   - memory, CPU, and process limits, plus a 5-minute timeout.
2. **Tools must be preinstalled.** Because the test container has no network,
   the image adds the C++ compiler, `colcon`, and Google Test to the ROS 2
   Jazzy base at build time, while network access is still available.
3. **The real workspace stays safe.** Candidates build in a throwaway copy
   inside the container, so they cannot overwrite the approved controller or
   the build output in `~/simple_robot_selfcode_ws`.
4. **Results are repeatable.** Every candidate is tested against the same ROS
   version and tools, whether on the Ubuntu server, an amd64 edge computer, or
   an arm64 robot computer.

The image is only for compiling and unit-testing candidates. It does not
include Gazebo or run the simulation; launch the simulation normally on the
server.

You could build candidates directly on the host with `colcon` instead, but
model-written code would then run with your user's full permissions and network
access. If you drop Docker, use another sandbox, such as a disposable VM.
Docker does not fully protect against deliberately malicious code either, so
run this workflow on a dedicated VM.

### G. Launch the baseline simulation

Step E must have succeeded first. Building the Docker image in step F does
**not** build the package in your workspace.

Follow [REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md) to connect. In a
terminal **inside the remote desktop**:

```bash
cd ~/simple_robot_selfcode_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 launch simple_robot simulation.launch.py
```

Section 4 describes what the baseline should do. Watch it before generating
candidates; you need it for comparison later (section 8 explains what to
record). Stop the launch with Ctrl+C before generating, because Gazebo competes
with the model for CPU and memory.

If it reports `Package 'simple_robot' not found ... searching: ['/opt/ros/jazzy']`,
the workspace has not been built, or `install/setup.bash` was not sourced.
Repeat step E in an SSH terminal; `ros2 pkg prefix simple_robot` must then print
a path under `~/simple_robot_selfcode_ws/install`. Then relaunch.

### H. Copy updated files later

When only the workflow or guides change on Windows, copy just those files. This
leaves the VM's `src/`, `runs/`, and build folders untouched, and is safe while
a generator is running (it keeps using the version it started with):

```powershell
Set-Location 'D:\0.DEV_Local\Release4\ms_robotics_simple_selfcode_e2e'
scp -r .\improve.py .\tests .\.dockerignore .\Dockerfile.test .\README.md .\PROJECT_GUIDE.md .\REMOTE_DESKTOP_SETUP.md azureuser@130.131.248.86:~/simple_robot_selfcode_ws/
```

Confirm the VM has the current `improve.py`:

```bash
cd ~/simple_robot_selfcode_ws
python3 improve.py --help | grep model-timeout
```

It should print the `--model-timeout` option. If you change `Dockerfile.test`,
rebuild the image (step F). If you adopted a candidate on the VM (section 9),
do not copy `src` from Windows again until you have copied the adopted files
back to Windows; `scp` would overwrite them.

## 3. How the application works

### Runtime (unchanged from the reference project)

```text
Gazebo lidar
    |
    | Gazebo LaserScan
    v
ros_gz_bridge --> ROS /scan --> C++ obstacle_avoider
                                     |
                                     | ROS /cmd_vel (Twist)
                                     v
Gazebo wheels <-- DiffDrive <-- ros_gz_bridge
```

The lidar publishes at 10 Hz. The controller publishes a command every 100 ms
and stops if scans have not arrived for 0.5 seconds.

### Candidate generation loop

```text
 You: ./robot.sh generate --model ... --goal "..." [--attempts N] [--fallback]
  |
  v
+--------------------------------------------------------------------------+
| 1. improve.py checks Docker and the test image                           |
|    unusable --> STOP at once with the fix (no model call)                |
+--------------------------------------------------------------------------+
  |
  v
+==================== repeat for attempt 1 .. N ===========================+
|                                                                          |
|  2. Ask the model                                                        |
|     improve.py --prompt--> Ollama (local, on the VM)                     |
|       prompt = goal + approved header + baseline test + last feedback    |
|     improve.py <--reply--  two C++ code blocks: [header] [test]          |
|        empty or missing block --> attempt FAILED (feedback: format) ---+ |
|                                                                        | |
|  3. Complete and save                                                  | |
|     add missing include guard/enum around a bare choose_motion, and    | |
|     missing includes to the test; save to runs/<run-id>/attempt-N/src  | |
|                                                                        | |
|  4. Quick checks (no build)                                            | |
|     header changed? Motion + choose_motion defined? no tests in the    | |
|     header? test file has TEST and includes the header? no ``` fences? | |
|        any fail --> "Rejected before build" --> attempt FAILED --------+ |
|                                                                        | |
|  5. Docker build + test (isolated: no network, read-only, non-root)    | |
|     colcon build, then baseline tests + generated tests                | |
|        fail --> test.log --> attempt FAILED ---------------------------+ |
|        pass --> "Build and tests passed"  ==> go to 7                  | |
|                                                                        | |
|  attempt FAILED: the reason becomes feedback for the next attempt <----+ |
+==========================================================================+
  |
  | all N attempts failed
  v
+--------------------------------------------------------------------------+
| 6. With --fallback: build + test the built-in candidate in Docker        |
|    (runs/<run-id>/attempt-fallback, marked FALLBACK, not model-written)  |
|    Without --fallback, or if it fails: "No candidate passed" (src/ is    |
|    unchanged)                                                            |
+--------------------------------------------------------------------------+
  |
  v  (a candidate passed)
+--------------------------------------------------------------------------+
| 7. Human steps; nothing is installed automatically                       |
|    review --> build (~/candidate_ws) --> trial baseline + trial          |
|    candidate (Gazebo) --> compare --> adopt (or rollback)                |
+--------------------------------------------------------------------------+
```

Every attempt starts from the approved header in `src/`; a failed candidate is
shown to the model only as feedback. With `--attempts 0 --fallback`, steps 2-5 are
skipped and the fallback is tested straight away.

The model may change only the decision logic header. It does not change the ROS
node, speeds, stale-scan timeout, world, or launch file, so generated code cannot
directly raise velocities.

### What runs in Docker during generation?

During `./robot.sh generate`, only the **build and tests of each candidate** run in
Docker. The model does not: Ollama runs directly on the VM.

| Step | Where it runs |
| --- | --- |
| `improve.py` itself | On the VM, in the background |
| Check that the test image exists (`docker image inspect`) | A Docker command; no container is started |
| The model writing the code | Ollama on the VM, not Docker |
| Reading the reply, filling in boilerplate, quick checks (`Rejected before build`) | Python on the VM; a rejected reply never reaches Docker |
| Build and test the candidate | **Docker**: one temporary container per attempt |

Inside the container (image `simple-robot-test:jazzy`: ROS 2 Jazzy, compilers,
colcon, gtest):

1. Copy the staged candidate (`runs/<run-id>/attempt-N/src`) from a read-only
   mount into `/tmp/work`.
2. `colcon build --packages-select simple_robot`: compile the node with the
   candidate header, plus both test programs.
3. `colcon test`: run the baseline tests (`test_obstacle_avoidance`) and the
   model's tests (`test_generated`).
4. `colcon test-result --verbose`: fail if any test failed.
5. Fail if the model's test file ran no tests (`Generated suite ran no tests`).

All output goes to `attempt-N/test.log`; if everything passes, the log shows
`Build and tests passed`.

Why Docker: the code comes from a model, so it is compiled and run isolated before
anyone trusts it.

- No network (`--network none`).
- Read-only system files (`--read-only`); the only writable place is a 1 GB
  in-memory `/tmp`.
- Non-root user `65534`, no Linux capabilities (`--cap-drop ALL`), no privilege
  escalation.
- Limits: 2 GB memory, 2 CPUs, 256 processes, and a 5-minute timeout.
- The candidate folder is mounted read-only, and the container is deleted
  afterwards (`--rm`).

Not in Docker: Ollama and the model, `./robot.sh build` (it builds the passing
candidate on the VM in `~/candidate_ws`), and Gazebo and the trials.

To watch the container while an attempt is being built and tested, run this in
another SSH terminal: `sg docker -c 'docker ps'`. It shows a container named
`robot-candidate-<id>`.

### Which files do what?

| File | Purpose |
| --- | --- |
| [improve.py](improve.py) | Prompt the local model, stage, test, and retry candidates |
| [Dockerfile.test](Dockerfile.test) | ROS 2 Jazzy image used to build and test candidates |
| [ros2-ci.yml](.github/workflows/ros2-ci.yml) | GitHub CI: C++ build/tests, workflow tests, and candidate container check |
| [test_improve.py](tests/test_improve.py) | Tests of the candidate workflow itself |
| [robot_world.sdf](src/simple_robot/worlds/robot_world.sdf) | Robot, sensor, obstacles, physics |
| [obstacle_avoidance.hpp](src/simple_robot/include/simple_robot/obstacle_avoidance.hpp) | Baseline decision logic; the file candidates replace |
| [obstacle_avoider.cpp](src/simple_robot/src/obstacle_avoider.cpp) | ROS node: scans in, velocities out, stop on stale data |
| [simulation.launch.py](src/simple_robot/launch/simulation.launch.py) | Start Gazebo, the bridge, and the controller |
| [test_obstacle_avoidance.cpp](src/simple_robot/test/test_obstacle_avoidance.cpp) | Baseline tests every candidate must also pass |

## 4. What should the baseline robot do?

The controller examines the forward sector from **-0.55 to +0.55 radians**
(about 63 degrees) and takes the minimum usable distance on each half:

| Situation | Command |
| --- | --- |
| Both halves have readings, both minima at least 0.65 m | Forward: `linear.x = 0.20` m/s |
| A minimum is below 0.65 m, left minimum is at least the right | Turn left in place: `angular.z = 0.65` rad/s |
| A minimum is below 0.65 m, right minimum is greater | Turn right in place: `angular.z = -0.65` rad/s |
| Either half has no usable readings, or scans are missing/stale | Stop |

NaN readings and readings below `range_min` are ignored. Positive infinity is
treated as a clear "no return" reading.

The robot starts near `(0, 0)` facing world +X. Obstacles are at `(2.0, 0.0)`,
`(0.7, 1.8)`, and `(0.7, -1.8)`, so it should drive forward and then turn as it
approaches `obstacle_a`. It can oscillate or get stuck: it compares only a
narrow forward sector and has no committed turn direction or memory.

## 5. Generate candidates

Do the steps in this section in order. Commands run in remote SSH terminals.

### Step 1: Prepare the generator terminal

Use **one** SSH terminal for the generator and keep it open until it finishes.
In that terminal, confirm Docker access:

```bash
docker run --rm hello-world
```

If it reports `permission denied`, run `newgrp docker`, then run the check again
on its own (section 2B). Expect `Hello from Docker!`. Then:

- Stop any Gazebo simulation; it competes with the model for CPU and memory.
- Make sure no earlier generator is still running; `pgrep` must print nothing:

  ```bash
  pgrep -af 'python3 .*improve.py'
  ```

  If it lists a process, wait for that run (step 3) instead of starting another.
- Confirm the model from section 2C is installed: `ollama list`.
- Confirm the VM has the current `improve.py`:

  ```bash
  cd ~/simple_robot_selfcode_ws
  python3 improve.py --help | grep model-timeout
  ```

  It should print the `--model-timeout` option. If not, copy the updated files
  (section 2H).

### Step 2: Run the generator

In the same terminal:

```bash
cd ~/simple_robot_selfcode_ws
set -o pipefail
MODEL=qwen2.5-coder:1.5b
GENERATION_LOG="generation-$(date +%Y%m%d-%H%M%S).log"
python3 -u improve.py --model "$MODEL" --attempts 3 \
  --goal "Reduce left/right oscillation when obstacles are nearly symmetric, while keeping stop behavior on missing readings" \
  2>&1 | tee "$GENERATION_LOG"
GENERATION_STATUS=$?
printf 'Generation exit status: %s\nConsole log: %s\n' "$GENERATION_STATUS" "$GENERATION_LOG"
```

For the 7B model on a 16 GB CPU-only VM, set `MODEL=qwen2.5-coder:7b` and add
`--model-timeout 1800` to the `python3` line (see the table in section 2C).

What each part does:

- `MODEL=...` selects the model from section 2C.
- `--attempts 3` lets failed builds and rejected replies be sent back to the
  model for up to two more tries.
- `-u` flushes output promptly; `tee` saves it to a new
  `generation-<date>-<time>.log` without overwriting older logs; `pipefail` keeps
  the real exit status. This log has progress and error messages, not the model's
  reasoning. Each attempt also has its own `test.log`.
- `improve.py` checks Docker and the test image before calling the model. If
  either is unusable, it stops at once with the fix (section 6).

The first line printed is `Generating attempt 1/3 in .../runs/<run-id>`. Do not
press Ctrl+C in this terminal; that stops generation. If you started a run
without `tee`, its messages appear only in that terminal; do not start a second
run just to get a log.

Options:

| Option | Meaning |
| --- | --- |
| `--model` | Installed Ollama model name (required) |
| `--goal` | The specific behavior change you want (required) |
| `--attempts` | Retries, 1-5 (default 3) |
| `--model-timeout` | Seconds to wait for each model reply, 60-3600 (default 600); raise it on CPU-only machines |
| `--fallback` | Proof of concept: if no model attempt passes, build and test a built-in candidate (not model-generated); with `--attempts 0` the model is skipped |
| `--ollama-url` | Ollama base URL on another machine, e.g. `http://192.168.1.20:11434`; `localhost` or a private/link-local **IP address** only (default `http://127.0.0.1:11434`) |

Write specific, testable goals. "Make it better" gives the model nothing to test.

If the small model still can't come up with a change, give it a concrete goal. A tiny
model does much better with an exact instruction than with "reduce oscillation":

```bash
./robot.sh generate --model qwen2.5-coder:1.5b --model-timeout 600 --attempts 3 \
  --goal "Reduce left/right oscillation: when an obstacle is closer than stop_distance and left and right distances differ by less than 0.15 m, always return Motion::turn_left. Keep returning Motion::stop on missing readings"
```

**Proof-of-concept fallback.** On a small CPU-only VM the 1.5B model may keep
returning the header unchanged. To move on to build, Gazebo trials, compare, and
adopt anyway, add `--fallback`. If no model attempt passes, `improve.py` builds and
tests a built-in candidate that implements the concrete goal above (when left and
right distances differ by less than 0.15 m, always turn left). Add
`--attempts 0` to skip the model and get it in about a minute:

```bash
./robot.sh generate --fallback --attempts 0
```

The fallback is **not model-generated**. It is saved in
`runs/<run-id>/attempt-fallback` with a `FALLBACK` marker file, `review` shows
`[warn] Built-in fallback candidate ...`, and it must pass the same automatic
checks and Docker build and tests as a model candidate. It applies only while the
approved controller is unchanged; after adopting it, generation reports that the
fallback no longer applies.

### Step 3: Watch progress from a second terminal

After the generator prints `Generating attempt 1/3`, open a **second** SSH
terminal and run this loop. It finds the newest run by itself, prints progress
every minute, and shows the result when the generator ends:

```bash
cd ~/simple_robot_selfcode_ws
RUN=$(ls -td runs/*/ | head -n 1)
echo "Watching: $RUN"
while pgrep -f 'python3 .*improve.py' >/dev/null; do
  date +%H:%M:%S; ls "$RUN"; tail -n 1 "$(ls -t generation-*.log | head -n 1)"; sleep 60
done
echo "===== Generator finished"
tail -n 5 "$(ls -t generation-*.log | head -n 1)"
for LOG in "$RUN"attempt-*/test.log; do
  [ -f "$LOG" ] && { echo "===== $LOG"; head -n 15 "$LOG"; }
done
```

How to read the progress:

| What you see | Meaning |
| --- | --- |
| Run folder empty | The model is still writing attempt 1 |
| `attempt-1` with no `test.log` | Code saved; Docker is building and testing it |
| `Attempt N failed` right after `Generating attempt N`, with no `Building and testing` line | Reply rejected before build; `test.log` starts with `Rejected before build:` |
| `attempt-1/test.log` and `attempt-2` | Attempt 1 failed; reasons sent back for attempt 2 |
| `Build and tests passed: .../attempt-N` | A candidate passed; go to step 4 |
| `No candidate passed; approved source was not changed.` | All attempts failed; go to step 4 |
| `Improvement failed: ...` | The run stopped early; see section 6 |

On the 8 GB CPU-only VM with the 1.5B model, one model reply took about
5 minutes, and each Docker build and test adds a few minutes, so three attempts
can take 15-30 minutes. Pressing Ctrl+C in this second terminal stops only the
loop, not generation.

### Step 4: Read the result

Results are saved under `runs/<run-id>/attempt-N/`:

| Path | Contents |
| --- | --- |
| `src/simple_robot/include/simple_robot/obstacle_avoidance.hpp` | Candidate decision logic |
| `src/simple_robot/test/test_generated.cpp` | Model-written tests |
| `src/simple_robot/CMakeLists.txt` | Adds the generated test target |
| `test.log` | Rejection reasons, or full build and test output |

`<run-id>` and `attempt-N` are placeholders. Never type them: bash reads `<` as
"read from a file" and reports `run-id: No such file or directory`. The
commands below find the real folders. Always start in
`~/simple_robot_selfcode_ws`, or the `src/...` paths are not found.

Find the passing attempt, if any, from the newest console log:

```bash
cd ~/simple_robot_selfcode_ws
LATEST_LOG=$(ls -t generation-*.log | head -n 1)
ATTEMPT=$(grep -h 'Build and tests passed:' "$LATEST_LOG" | sed 's/.*passed: //')
if [ -n "$ATTEMPT" ]; then
  echo "Passing candidate: $ATTEMPT"
else
  echo "No attempt passed in $LATEST_LOG"
fi
```

**If a candidate passed,** see what it changed:

```bash
diff -u src/simple_robot/include/simple_robot/obstacle_avoidance.hpp \
  "$ATTEMPT/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp"
cat "$ATTEMPT/src/simple_robot/test/test_generated.cpp"
```

In the diff, `+` marks added lines and `-` marks removed lines (apart from the
file-name headers). No diff output means the headers are identical; `diff`
exits with status 1 when it finds differences, which is not an error. Then
continue with section 7. Keep this terminal open: section 7 uses `$ATTEMPT`.

**If no candidate passed,** see why each attempt failed:

```bash
cd ~/simple_robot_selfcode_ws
RUN=$(ls -td runs/*/ | head -n 1)
for LOG in "$RUN"attempt-*/test.log; do
  echo "===== $LOG"; head -n 20 "$LOG"
done
```

| `test.log` starts with | Meaning |
| --- | --- |
| `Rejected before build:` | The reply could not compile; the listed reasons explain why |
| Compiler errors (`error: ...`, `Failed <<< simple_robot`) | The candidate compiled badly, for example tests copied into the header |
| Test failures (`[  FAILED  ]`) | It compiled but broke a baseline or generated test |

To read a failed attempt's code anyway, set the folder explicitly, for example
`ATTEMPT="${RUN}attempt-1"`, and run the `diff` above. Do not simulate a failed
candidate. Section 6 lists the problems seen so far and their fixes.

To review an older run, list runs with `ls -lt runs/` and logs with
`ls -lt generation-*.log`; each run has a new ID.

### What changes and what does not

Running `improve.py` does **not** update the controller in `src/`, rebuild your
host workspace, or change a running Gazebo robot. It only creates proposals in
`runs/`. Launching the original workspace afterward still runs the original
controller.

For the oscillation goal, the model might propose hysteresis or a persistent
turn direction. These are possibilities, not guaranteed changes: read the
actual candidate. An unchanged decision logic means no fix was proposed. A
changed header proves only that the code differs, not that the robot behaves
better; section 8 explains how to measure that.

## 6. Why might generation fail?

| Symptom | Likely cause / action |
| --- | --- |
| `Improvement failed: ... Connection refused` | Ollama not running, or wrong `--ollama-url` |
| `Improvement failed: HTTP Error 404` | Model name not installed; use an exact name from `ollama list` |
| `Model must return both 'header' and 'test'` or `Reply must contain two C++ code blocks` | Model ignored the format; counted as a failed attempt and retried (`test.log` starts with `Rejected before build:`). If every attempt fails this way, use a stronger coding model |
| `Docker failed to start the test container` | Docker stopped or lost permission during the run; see "Problems seen" below |
| `test.log` contains only `permission denied ... docker.sock` | Run with an older `improve.py`; copy the current version (section 2H) and fix Docker access (2B) |
| `Docker check failed: permission denied ...` | This terminal cannot use Docker; run `newgrp docker` here or reconnect SSH |
| `Docker check failed: ...` + `Docker is not running` | Start it: `sudo systemctl start docker` |
| `Docker check failed: ... No such image` | Build the test image (step 2F) |
| `test.log` starts with `Rejected before build:` | Model returned code that cannot compile (no `choose_motion`, tests in the header, fences) or an unchanged header; the reasons are sent back for the next attempt |
| Compile errors in every `test.log` | Model too small for C++/ROS; try a larger coding model or a narrower goal |
| `Generated suite ran no tests` | Model wrote no runnable tests; retry |
| `Container test timed out` | Build/test exceeded 300 s, or generated code loops forever |
| `The test did not generate a result file` + `[Errno 13] Permission denied: '/tmp/work/build/...'` in every attempt | Older `improve.py` mounted the container's `/tmp` without `exec`, so no test binary could run; copy the current version (`.\sync_to_vm.ps1`) |
| Very slow responses | Model too large for the hardware; use a smaller model or GPU |
| `Improvement failed: timed out` | Model took longer than `--model-timeout` (default 10 minutes) for one reply; raise it, or use a smaller model or faster hardware |
| `error: Ollama must be on localhost or a private network` | `--ollama-url` is a public or VPN `100.x` address; use a private IP or an SSH tunnel |
| `error: Use localhost or a private/loopback IP address for Ollama` | `--ollama-url` uses a hostname such as `robot.local`; use its IP address |
| `error: Ollama URL must not include a path` | Pass only the base URL, without `/api/generate` |
| `Ollama response must contain a text 'response' field` | Not an Ollama server at that URL, or an incompatible Ollama version |
| `Generated header and test must be nonempty strings` | Model returned empty code; counted as a failed attempt and retried with feedback. If every attempt fails this way, use a stronger model |
| `Model response exceeds the 1 MB limit` | Model produced an excessively long reply; narrow the goal |

### Problems seen on a real CPU-only VM

These came from an actual run on an Azure VM with 7.7 GiB RAM, no swap, and no
GPU (`vm-robotics-dev`).

#### 1. The 7B model timed out

**Symptom:** the console showed `Generating attempt 1/3` for 10 minutes, then
`Improvement failed: timed out`. `ollama ps` showed `100% CPU` and then
`Stopping...`. No `attempt-1` folder was created.

**Diagnosis:** check the Ollama log and memory:

```bash
sudo journalctl -u ollama --since "15 minutes ago" --no-pager -n 80
free -h
```

The log showed about `0.81 t/s` (tokens per second), only 487 tokens in
10 minutes, then `500 | 10m0s | POST "/api/generate"` and `cancel task`.
`free -h` showed only 479 MiB available and no swap. At that speed the model
cannot finish a full header and test file within the 10-minute limit.

**Solution:**

- Stop the large model and use a smaller one:

  ```bash
  ollama stop qwen2.5-coder:7b
  ollama pull qwen2.5-coder:1.5b
  ```

- Do not run Gazebo while generating; it competes for CPU and memory.
- Or keep the larger model and give it more time per reply:
  `--model-timeout 1800` (30 minutes; allowed 60-3600 seconds, default 600). At
  0.8 tokens per second a full reply can need 20 minutes or more, so a run of
  three attempts can take over an hour.
- For better code, use a VM with more RAM (16 GB or more) and ideally a GPU,
  then return to the 7B or a larger coding model.

#### 2. Smaller model output: Docker permission denied in `test.log`

**Symptom:** the console showed `Attempt 1 failed`, and `test.log` contained
only:

```text
permission denied while trying to connect to the docker API at unix:///var/run/docker.sock
```

**Cause:** the Docker group was active in a different terminal, but not in the
terminal running `improve.py`. The candidate was never built or tested.

**Solution:** in the **same terminal** that will run `improve.py`:

```bash
newgrp docker
docker run --rm hello-world
```

`newgrp docker` starts a new shell, so commands pasted on the same line may not
run; run `docker run --rm hello-world` again after it. Expect
`Hello from Docker!` before starting generation. Logging out of SSH and
reconnecting makes this permanent for new sessions.

**Now handled by `improve.py`:** before calling the model, it checks that this
terminal can use Docker and that the test image exists. If not, it stops
immediately, without creating a run folder or wasting a model reply:

```text
Improvement failed: Docker check failed: permission denied while trying to connect to the docker API ...
This terminal cannot use Docker. Run 'newgrp docker' in this terminal, or log out of SSH and reconnect, then retry.
```

If Docker loses access during a run, it also stops instead of sending the
permission error to the model as if the code were wrong.

The same error during `docker build` can also print
`Can't add file .../.github to tar: io: read/write on closed pipe`. That line
is only a side effect of the permission error; fix access and rebuild. The
project's `.dockerignore` now sends an empty build context, because
`Dockerfile.test` copies no project files; this keeps `build/`, `install/`,
`runs/`, and `.github` out of the image build.

#### 3. The model wrapped code in Markdown fences

**Symptom:** the candidate header and test began with ` ```cpp ` and ended with
` ``` `. These lines are not C++, so the build fails.

**Other problems in that candidate:**

- The decision logic was identical to the baseline; no oscillation fix.
- The header guard (`#ifndef SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_`) was removed.
- The generated test file was incomplete and stopped at `#include`.

**Solution at the time:** the goal also asked for raw C++ without fences and
retries were allowed, so compiler errors went back to the model. This helped,
but a small model may still ignore the instruction.

**Now handled by `improve.py`:** the prompt itself asks for raw C++ and the header
guard, so the goal no longer needs to; use the command in section 5, step 2. A
fence wrapped around a whole file is removed automatically before
building. Fences anywhere else cause the attempt to be rejected before the
Docker build, with the reason sent back to the model. Neither check makes the
model implement the goal; an unchanged decision logic still has to be rejected
by you.

#### 4. The model put the test file in place of the controller

**Symptom:** the `diff` of `obstacle_avoidance.hpp` removed the whole
controller and added a copy of the baseline tests, including `TEST(...)` blocks
and `#include "simple_robot/obstacle_avoidance.hpp"`.

**Effect:** the header now includes itself and no longer defines `Motion` or
`choose_motion`, so it cannot compile. The compiler reported
`redefinition of ... ObstacleAvoidance_StopsWhenEitherSideHasNoUsableReadings_Test`,
and both the robot node and the tests failed with `Failed <<< simple_robot`.
It adds no oscillation fix, and the generated test file was the same copied
tests.

**Solution:** nothing to do by hand. If all attempts fail this way, the model is
too small for the task; use a larger model on a larger VM.

**Now handled by `improve.py`:**

- Before the Docker build, it rejects a candidate whose header has no
  `enum class Motion` or `choose_motion`, contains `TEST(...)`, or includes
  itself, and a test file with no `TEST` or without the header include. Its
  `test.log` then starts with `Rejected before build:` and lists the reasons.
  This saves a Docker build for a candidate that cannot compile.
- Previously, a failed header became the "current header" for the next attempt,
  so the model was told the controller *was* the copied test code. Now every
  attempt starts from the approved controller, and the rejected code is shown
  only as feedback.

**Quick checks on any candidate header** are in section 7, step 1.

#### 5. Commands run too early, or with placeholders

| Mistake | What happened | Do this instead |
| --- | --- | --- |
| Typed `runs/<run-id>/attempt-N` literally | `bash: run-id: No such file or directory` (bash reads `<` as input from a file) | Use the commands in section 5, step 4; they find the real folders |
| Ran the commands from `~` instead of the project folder | `diff: src/...: No such file or directory` | `cd ~/simple_robot_selfcode_ws` first |
| Typed `generation-YYYYMMDD-HHMMSS.log` literally | `cannot open ... No such file` | `ls -t generation-*.log \| head -n 1` gives the newest log |
| Set `ATTEMPT` to an older run | Files not found | Each run has a new ID; use the latest one |
| Read results while the run was still going | Empty run folder, `head: cannot open '.../attempt-*/test.log'` | Wait with the loop in section 5, step 3 |
| Pressed Ctrl+C in `tail -f` or the progress loop | Only the viewer stopped | Correct; generation keeps running in its own terminal |
| Pressed Ctrl+C in the generator terminal | Generation stops | Do not; watch from a second terminal |

#### 6. Waiting for a run to finish

Checking results before the run ends finds an empty run folder and no
`test.log`. Use the progress loop in section 5, step 3; it waits for the
generator and then prints the result.

#### Summary

| Issue | Cause | Solution |
| --- | --- | --- |
| `Improvement failed: timed out` | 7B model on CPU with little free RAM | 1.5B model, `--model-timeout 1800`, or more RAM/GPU |
| `permission denied ... docker.sock` | Docker group not active in that terminal | `newgrp docker` in that terminal, or reconnect SSH; `improve.py` now stops early with this hint |
| ` ```cpp ` in generated files | Model added Markdown | Now removed automatically or rejected before build |
| Tests copied into the controller header | Small model confused the two outputs | Now rejected before build; use a larger model if it keeps happening |
| Logic unchanged after generation | Model did not implement the goal | Reject the candidate; never install it |
| `Package 'simple_robot' not found` at launch | Workspace not built or not sourced | Section 2E, then 2G |
| `No such file or directory` | Placeholder path, wrong folder, or run not finished | Section 5, steps 3-4 |

In every case, the approved controller in `src/` is unchanged. Only a candidate
that passes, and that you have reviewed, should be built and simulated.

## 7. Review and simulate a candidate

Only review an attempt that printed `Build and tests passed:`. Use the terminal
from section 5, step 4, where `$ATTEMPT` is set. In a new terminal, set it again
with the "Find the passing attempt" commands from that step.

### Step 1: Review the code

1. Compare the candidate header with the baseline:

   ```bash
   cd ~/simple_robot_selfcode_ws
   diff -u src/simple_robot/include/simple_robot/obstacle_avoidance.hpp \
     "$ATTEMPT/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp"
   ```

   Reject it if the decision logic is unchanged.
2. Read `"$ATTEMPT/src/simple_robot/test/test_generated.cpp"`. Reject tests
   that check nothing, merely restate the implementation, or copy the baseline
   tests.
3. Confirm it still stops for empty, all-NaN, and one-sided scans, and that it
   contains no file, network, process, threading, or static-initialization code.
4. Run the quick checks:

   ```bash
   H="$ATTEMPT/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp"
   grep -n '```' "$H"                                         # should print nothing
   grep -n 'TEST(' "$H"                                        # should print nothing
   grep -n 'inline Motion choose_motion' "$H"                  # should print one line
   grep -n '#ifndef SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_' "$H"  # should print one line
   ```

### Step 2: Build it in a separate workspace

This leaves the baseline in `~/simple_robot_selfcode_ws` intact. In the SSH
terminal where `$ATTEMPT` is set:

```bash
mkdir -p ~/candidate_ws
rm -rf ~/candidate_ws/src ~/candidate_ws/build ~/candidate_ws/install ~/candidate_ws/log
cp -R "$ATTEMPT/src" ~/candidate_ws/
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
colcon build --packages-select simple_robot
```

Only after the build succeeds:

```bash
source install/setup.bash
colcon test --packages-select simple_robot --event-handlers console_direct+
colcon test-result --verbose
```

### Step 3: Run it in Gazebo

Stop any running simulation (Ctrl+C in its terminal). Then open a **new**
terminal inside the remote desktop, so the baseline workspace is not also
sourced:

```bash
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 pkg prefix simple_robot
ros2 launch simple_robot simulation.launch.py
```

`ros2 pkg prefix simple_robot` must print a path under `~/candidate_ws/install`.
If it shows `~/simple_robot_selfcode_ws`, you are running the baseline; open a
fresh terminal and repeat. Then compare it against the baseline (section 8),
and adopt it only if it is better (section 9).

## 8. Compare baseline and candidate

Passing tests does not show that the robot behaves better. Compare the two
controllers in Gazebo:

1. Run the baseline (section 2G) and the candidate (section 7, step 3) one at a
   time, never together.
2. Use the same starting pose, the same obstacle layout, and the same
   observation duration (for example 60 seconds). Restart the simulation
   between trials, and repeat in several layouts (section 10C).
3. Record the run ID, attempt, model, goal, and test outcome, and keep them
   separate from your simulation observations.

While a simulation runs, check it from an SSH terminal. Source the workspace you
launched:

```bash
cd ~/candidate_ws   # or ~/simple_robot_selfcode_ws for the baseline
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 node list
ros2 topic hz /scan --qos-reliability best_effort
```

Press Ctrl+C to stop the rate display. To save the velocity commands of a trial,
set `LABEL=baseline` or `LABEL=candidate`:

```bash
mkdir -p ~/simple_robot_selfcode_ws/observations
LABEL=baseline
source /opt/ros/jazzy/setup.bash
ros2 topic echo /cmd_vel | tee "$HOME/simple_robot_selfcode_ws/observations/${LABEL}-$(date +%Y%m%d-%H%M%S)-cmd_vel.log"
```

Press Ctrl+C after the same trial duration each time. These are raw command
logs, not automatic metrics or measured robot positions; watch Gazebo for
physical movement and collisions.

For the oscillation goal, fill in a table such as:

| Measure over the same trial duration | Baseline | Candidate |
| --- | --- | --- |
| Turn-direction changes (`angular.z` changes from positive to negative or vice versa, ignoring zero) | Record count | Record count |
| Time spent turning without returning to forward motion | Record duration | Record duration |
| Forward travel / ability to escape the obstacle | Record observation | Record observation |
| Observed collisions | Record count | Record count |
| Stops when scans become unavailable (stop the bridge to test) | Record pass/fail | Record pass/fail |
| `/scan` rate (near 10 Hz; slow rendering changes behavior) | Record rate | Record rate |

Also note whether it resumes forward motion once the path is clear, and whether
it spins in place for a long time.

Fewer turn-direction changes alone are not enough: a robot that never moves
also has few changes. Reject a candidate that reduces oscillation by becoming
stuck, colliding, or weakening stop behavior. A candidate that passes tests but
fails any safety observation must be rejected. There is currently no automatic
impact dashboard, scoring, or telemetry-driven learning in this project.

## 9. Adopt a candidate (optional)

Only after section 8 shows it behaves better in several obstacle layouts. In an
SSH terminal where `$ATTEMPT` is set (in a new terminal, set it again with the
"Find the passing attempt" commands in section 5, step 4):

```bash
cd ~/simple_robot_selfcode_ws
STAMP=$(date +%Y%m%d%H%M%S)
cp src/simple_robot/include/simple_robot/obstacle_avoidance.hpp "obstacle_avoidance.hpp.backup-$STAMP"
cp "$ATTEMPT/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp" \
  src/simple_robot/include/simple_robot/obstacle_avoidance.hpp
cp "$ATTEMPT/src/simple_robot/test/test_generated.cpp" \
  "src/simple_robot/test/test_adopted_$STAMP.cpp"
python3 - "$STAMP" <<'EOF'
import sys
from pathlib import Path
stamp = sys.argv[1]
cmake = Path("src/simple_robot/CMakeLists.txt")
text = cmake.read_text()
marker = "\nendif()\n\nament_package()"
assert text.count(marker) == 1, "CMakeLists.txt layout changed; add the target by hand"
target = (f"\n  ament_add_gtest(test_adopted_{stamp} test/test_adopted_{stamp}.cpp)"
          f"\n  target_include_directories(test_adopted_{stamp} PRIVATE include)"
          f"\n  ament_target_dependencies(test_adopted_{stamp} sensor_msgs)")
cmake.write_text(text.replace(marker, target + marker))
print(f"Added test target test_adopted_{stamp}")
EOF
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-select simple_robot
source install/setup.bash
colcon test --packages-select simple_robot --event-handlers console_direct+
colcon test-result --verbose
```

The adopted test gets its own name (`test_adopted_<stamp>`) on purpose:
`improve.py` adds a target called `test_generated` to every candidate, so
reusing that name would make every later candidate fail with a duplicate CMake
target. The `endif()`, blank line, `ament_package()` ending of `CMakeLists.txt`
must stay as it is, because `improve.py` inserts its test target there.

Later runs of `improve.py` start from the adopted header. Copy the adopted
header, test file, and `CMakeLists.txt` back to the Windows project too;
otherwise copying `src` from Windows (section 2D) overwrites them.

**To roll back,** restore the backup header, delete the
`test_adopted_<stamp>.cpp` file and its three `CMakeLists.txt` lines, then
rebuild and retest as above.

## 10. Experiments to try

Change one thing at a time. Run each candidate in the same world as the baseline.

### A. Goals for the generator

- "Commit to a turn direction until the forward sector is clear, to avoid oscillation."
- "Use separate enter/exit distances (hysteresis) for turning."
- "Choose the turn direction using the widest open gap within +/-1.2 radians."
- "Treat a single isolated very-short reading as noise only if its neighbors are far."

The header has no state between calls by default. Goals needing memory (such as
committed turns) require the model to add state; check that this is safe and
reset correctly.

### B. Compare model sizes

Run the same goal with a smaller and a larger coding model. Record attempts
needed, build errors, test quality, and simulated behavior.

### C. Change the world

Edit obstacle poses in [robot_world.sdf](src/simple_robot/worlds/robot_world.sdf)
in a backed-up copy (format `x y z roll pitch yaw`, meters/radians), for example
moving `obstacle_a` to `<pose>4 0 0.4 0 0 0</pose>`, or making an asymmetric
scene. A candidate tuned for one layout may be worse in another.

### D. Isolate wheel motion with manual commands

If `/cmd_vel` requests forward motion but the robot spins, the issue is not the
generated logic. Stop the full launch, then in the remote desktop run only the world:

```bash
gz sim -r "$(ros2 pkg prefix --share simple_robot)/worlds/robot_world.sdf"
```

In a second terminal, start only the velocity bridge:

```bash
source /opt/ros/jazzy/setup.bash
ros2 run ros_gz_bridge parameter_bridge '/cmd_vel@geometry_msgs/msg/Twist]gz.msgs.Twist'
```

In a third, send a short forward command and then always send a stop:

```bash
source /opt/ros/jazzy/setup.bash
ros2 topic pub --rate 10 --times 20 /cmd_vel geometry_msgs/msg/Twist '{linear: {x: 0.1}}'
ros2 topic pub --rate 10 --times 5 /cmd_vel geometry_msgs/msg/Twist '{}'
```

There is no obstacle protection in this experiment.

## 11. Real robots later

The model can later run on a robot's computer or an edge computer on a private
network (`--ollama-url`), but generated controllers are not approved for
physical robots. Never generate or test on a robot that can move, and never
deploy candidates automatically. See "Preparing for real robots later" in
[README.md](README.md) for the recommended SSH tunnel to a remote model,
amd64/arm64 hardware notes, the required safety layer, calibration, and staged
testing. Its "Validation status" section lists what has and has not been tested.
