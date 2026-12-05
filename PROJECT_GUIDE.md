# Robot simulation with generated controllers: setup, behavior, and experiments

## 1. What is this project?

This project extends the beginner ROS 2 C++ / Gazebo Harmonic robot from
`ms_robotics_simple_e2e` with an experimental **candidate-generation loop**:

1. A locally running open-source model (through Ollama) writes a new
   obstacle-avoidance decision header and additional C++ tests.
2. `improve.py` builds and tests each candidate in an isolated Docker container.
3. Build/test failures are fed back to the model for another attempt.
4. A passing candidate is saved for **human review**. It is never installed,
   launched, or deployed automatically.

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

## 2. Project setup on your remote server

The workflow uses one Ubuntu 24.04 server:

| Task | Where it runs |
| --- | --- |
| Copy files, SSH, SSH tunnel | Local Windows PowerShell |
| Install, build, test, `improve.py`, Ollama, Docker | Remote SSH terminal |
| Gazebo GUI and launch | Terminal inside the remote desktop |

Replace `<user>@<server>` with your SSH username and server address. Enter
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

Install Docker Engine using the
[official Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/).
Then check that your user can run containers:

```bash
docker run --rm hello-world
```

Membership in the `docker` group is equivalent to root access on the server.
Use a dedicated server or VM for running generated code, not a shared or
sensitive host.

### C. Ollama and a local coding model

Install Ollama using the [official Linux instructions](https://ollama.com/download/linux).
Pull a coding model that fits the server's RAM/GPU, for example:

```bash
ollama pull qwen2.5-coder:7b
ollama list
```

The model is only an example; check any model's license and hardware needs
before use. Larger models usually generate better code but need more memory and
are slower. Confirm the API is local only:

```bash
curl -s http://127.0.0.1:11434/api/tags
```

Ollama's API has no authentication. Do not expose port 11434 to the internet.

### D. Copy the project from Windows

In **local PowerShell** at this project's root:

```powershell
ssh <user>@<server> 'mkdir -p ~/simple_robot_selfcode_ws'
scp -r .\src .\tests .\improve.py .\Dockerfile.test .\README.md .\PROJECT_GUIDE.md .\REMOTE_DESKTOP_SETUP.md <user>@<server>:~/simple_robot_selfcode_ws/
```

Use this new directory, so the reference project's workspace is not overwritten.
Do not copy a local `runs/` folder over remote results.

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

```bash
cd ~/simple_robot_selfcode_ws
docker build -f Dockerfile.test -t simple-robot-test:jazzy .
```

This needs network access once to download the ROS base image and packages.
Candidate tests themselves run without network access.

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

Follow [REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md) to connect. In a
terminal **inside the remote desktop**:

```bash
cd ~/simple_robot_selfcode_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 launch simple_robot simulation.launch.py
```

Watch the baseline behavior before generating candidates; you need it for
comparison. Stop the launch with Ctrl+C.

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
You: --model, --goal
        |
        v
improve.py --prompt (header, baseline test, goal, last failure)--> Ollama (local)
        |                                                             |
        |<--------------------- JSON {header, test} ------------------+
        v
runs/<run-id>/attempt-N/src  (copy of src + candidate header + generated test)
        |
        v
Docker: no network, read-only, non-root --> colcon build + all tests
        |
   pass +--> stop: candidate saved for human review
   fail +--> test.log fed back to the model (up to --attempts)
```

The model may change only the decision logic header. It does not change the ROS
node, speeds, stale-scan timeout, world, or launch file, so generated code cannot
directly raise velocities.

### Which files do what?

| File | Purpose |
| --- | --- |
| [improve.py](improve.py) | Prompt the local model, stage, test, and retry candidates |
| [Dockerfile.test](Dockerfile.test) | ROS 2 Jazzy image used to build and test candidates |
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

In the **remote SSH terminal**, replace the model name with one from
`ollama list`:

```bash
cd ~/simple_robot_selfcode_ws
python3 improve.py --model qwen2.5-coder:7b \
  --goal "Reduce left/right oscillation when obstacles are nearly symmetric, while keeping stop behavior on missing readings"
```

Options:

| Option | Meaning |
| --- | --- |
| `--model` | Installed Ollama model name (required) |
| `--goal` | The specific behavior change you want (required) |
| `--attempts` | Retries, 1-5 (default 3) |
| `--ollama-url` | Ollama base URL on another machine, e.g. `http://192.168.1.20:11434`; `localhost` or a private/link-local **IP address** only (default `http://127.0.0.1:11434`) |

Write specific, testable goals. "Make it better" gives the model nothing to test.

Results are saved under `runs/<run-id>/attempt-N/`:

| Path | Contents |
| --- | --- |
| `src/simple_robot/include/simple_robot/obstacle_avoidance.hpp` | Candidate decision logic |
| `src/simple_robot/test/test_generated.cpp` | Model-written tests |
| `src/simple_robot/CMakeLists.txt` | Adds the generated test target |
| `test.log` | Full build and test output |

Exit code `0` means one attempt built and passed all tests, including at least one
generated test. A nonzero exit means no candidate passed, or the model/Docker
step failed; the console message and each `test.log` explain why.

## 6. Why might generation fail?

| Symptom | Likely cause / action |
| --- | --- |
| `Improvement failed: ... Connection refused` | Ollama not running, or wrong `--ollama-url` |
| `Improvement failed: HTTP Error 404` | Model name not installed; use an exact name from `ollama list` |
| `Model must return exactly 'header' and 'test'` | Model ignored the format; retry or use a stronger coding model |
| `Docker failed to start the test container` | Docker not running, no permission, or image not built (step 2F) |
| Compile errors in every `test.log` | Model too small for C++/ROS; try a larger coding model or a narrower goal |
| `Generated suite ran no tests` | Model wrote no runnable tests; retry |
| `Container test timed out` | Build/test exceeded 300 s, or generated code loops forever |
| Very slow responses | Model too large for the hardware; use a smaller model or GPU |
| `Improvement failed: timed out` | Model took over 10 minutes for one reply; use a smaller model or faster hardware |
| `error: Ollama must be on localhost or a private network` | `--ollama-url` is a public or VPN `100.x` address; use a private IP or an SSH tunnel |
| `error: Use localhost or a private/loopback IP address for Ollama` | `--ollama-url` uses a hostname such as `robot.local`; use its IP address |
| `error: Ollama URL must not include a path` | Pass only the base URL, without `/api/generate` |
| `Ollama response must contain a text 'response' field` | Not an Ollama server at that URL, or an incompatible Ollama version |
| `Generated header and test must be nonempty strings` | Model returned empty code; retry or use a stronger model |
| `Improvement failed: Expecting value ...` | Model reply was not valid JSON; retry or use a stronger model |
| `Model response exceeds the 1 MB limit` | Model produced an excessively long reply; narrow the goal |

## 7. Review and simulate a candidate

A passing candidate is only a proposal. Review it before running it:

1. Compare the candidate header with the baseline:

   ```bash
   diff -u src/simple_robot/include/simple_robot/obstacle_avoidance.hpp \
     runs/<run-id>/attempt-N/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp
   ```

2. Read `test_generated.cpp`. Reject tests that check nothing, merely restate
   the implementation, or were weakened to pass.
3. Confirm it still stops for empty, all-NaN, and one-sided scans, and that it
   contains no file, network, process, threading, or static-initialization code.

Build the reviewed candidate in a **separate workspace**, leaving the baseline
intact:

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
```

Then, in a **new terminal inside the remote desktop**:

```bash
cd ~/candidate_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 launch simple_robot simulation.launch.py
```

Use a fresh terminal so the baseline workspace is not also sourced. Compare it
against the baseline using the same world and observations (section 9).

### Adopting a candidate

Only after it behaves better in several obstacle layouts, copy the reviewed
header and generated test into `~/simple_robot_selfcode_ws/src/simple_robot`,
add the `test_generated` target from the candidate's `CMakeLists.txt`, and
rebuild and retest. Keep a backup of the previous header for rollback.
Later runs of `improve.py` start from the adopted header.

## 8. Experiments to try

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

## 9. What to record when comparing controllers

While a simulation runs, in a remote SSH terminal:

```bash
cd ~/candidate_ws   # or ~/simple_robot_selfcode_ws for the baseline
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 node list
ros2 topic echo /cmd_vel
ros2 topic hz /scan --qos-reliability best_effort
```

For both baseline and candidate, record:

- Does it collide with any obstacle?
- Does it oscillate between left and right turns?
- Does it get stuck, spinning in place for a long time?
- Does it resume forward motion once the path is clear?
- Does it stop when the lidar stops (stop the bridge to test)?
- Is the `/scan` rate near 10 Hz? Slow rendering changes behavior.

A candidate that passes tests but fails any safety observation must be rejected.

## 10. Real robots later

The model can later run on a robot's computer or an edge computer on a private
network (`--ollama-url`), but generated controllers are not approved for
physical robots. Never generate or test on a robot that can move, and never
deploy candidates automatically. See "Preparing for real robots later" in
[README.md](README.md) for the recommended SSH tunnel to a remote model,
amd64/arm64 hardware notes, the required safety layer, calibration, and staged
testing. Its "Validation status" section lists what has and has not been tested.
