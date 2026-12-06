# Automated workflow with robot.sh

`robot.sh` replaces the copy-and-paste steps of
[PROJECT_GUIDE.md](PROJECT_GUIDE.md) sections 5, 7, 8, and 9 with one command
per step. It finds run folders, attempts, and logs itself, so you never type
`<run-id>`, `attempt-N`, or `$ATTEMPT`. Keep using PROJECT_GUIDE.md for first-time
setup (section 2) and for background explanations.

Nothing is installed or adopted without you: `adopt` asks you to type `ADOPT`,
backs up the approved controller first, and undoes itself if the build fails.

## The whole loop: run in this order

**S** = SSH terminal. **D** = terminal inside the remote desktop (needed for
Gazebo; see [REMOTE_DESKTOP_SETUP.md](REMOTE_DESKTOP_SETUP.md)). Start every
S and D command with `cd ~/simple_robot_selfcode_ws`.

| # | Where | Command | Wait for | Details | Replaces guide section |
| --- | --- | --- | --- | --- | --- |
| 1 | Windows PowerShell | `.\sync_to_vm.ps1` | `Done.` | Section 1 below | 2D and 2H (copying files) |
| 2 | S | `./robot.sh doctor` | All `[ok]` | Section 1.2 below | 2 (readiness checks) |
| 3 | D | `./robot.sh stop-sim` | `No simulation is running.` or `Simulation stopped.` | Section 4 below | - |
| 4 | D | `./robot.sh trial baseline` | Trial summary; answer the collision question | Section 4 below | 2G and 8 |
| 5 | S | `./robot.sh generate` | `Build and tests passed: ...` (5-30 min) | Section 2 below | 5 |
| 6 | S | `./robot.sh build` | `Candidate built and its tests passed.` | Section 3 below | 7, steps 1-2 |
| 7 | D | `./robot.sh trial candidate` | Trial summary; answer the collision question | Section 4 below | 7, step 3, and 8 |
| 8 | S or D | `./robot.sh compare` | Verdict: `PROMISING`, `NOT BETTER`, `REJECT`, or `INCONCLUSIVE` | Section 4 below | 8 |
| 9 | S (optional) | `./robot.sh adopt` | Only if step 8 says `PROMISING` in several layouts | Section 5 below | 9 |

### What each step is for

At a glance:

| # | Command | Purpose |
| --- | --- | --- |
| 1 | `.\sync_to_vm.ps1` | Get the latest scripts, source, and guides onto the VM, keeping VM-only results and settings |
| 2 | `./robot.sh doctor` | Confirm the VM is ready (ROS, Docker, test image, Ollama, model, current scripts), so later steps do not fail halfway |
| 3 | `./robot.sh stop-sim` | Start clean: stop leftover Gazebo or controller processes that would spoil a recording and slow the model |
| 4 | `./robot.sh trial baseline` | Measure the current controller in Gazebo (turn changes, forward time, collisions); this is the result to beat |
| 5 | `./robot.sh generate` | Have the local model propose a better controller and tests; checked, built, and tested in Docker, with retries; only a proposal |
| 6 | `./robot.sh build` | Compile the proposal in `~/candidate_ws` and run its tests, without touching the approved controller |
| 7 | `./robot.sh trial candidate` | Measure the proposal under the same conditions as step 4 |
| 8 | `./robot.sh compare` | Decide whether it is really better: less back-and-forth turning without colliding, getting stuck, or stopping more |
| 9 | `./robot.sh adopt` | Make it the approved controller, with a backup, rebuild, retest, and automatic undo on failure |

In detail:

1. **`.\sync_to_vm.ps1`: get the latest project onto the VM.** Copies the
   scripts, source, tests, and guides from Windows, so the VM runs the same
   version you edited. It keeps everything that exists only on the VM (results,
   recordings, backups, builds, your `robot.conf`).
2. **`./robot.sh doctor`: confirm the VM is ready.** Checks ROS 2, the built
   workspace, Docker access, the test image (and that its isolated container can
   run the compiled tests), Ollama, the model, and that the
   scripts are current, so later steps do not fail halfway. Each problem comes
   with its fix.
3. **`./robot.sh stop-sim`: start from a clean state.** Stops any leftover
   Gazebo, bridge, or controller. A leftover controller keeps sending wheel
   commands, which would spoil a trial recording, and a running simulation slows
   the model down.
4. **`./robot.sh trial baseline`: measure the controller you have now.** Runs
   the approved controller in Gazebo for 60 seconds and records how often it
   switches between left and right turns, how long it drives forward, and whether
   it hits anything. This is the reference any new controller must beat.
5. **`./robot.sh generate`: let the local model propose a better controller.**
   The model writes a new decision header and tests for your goal. Each reply is
   checked, then built and tested in an isolated Docker container; failures are
   sent back for another attempt. The result is a **proposal** in `runs/`;
   nothing on the robot changes.
6. **`./robot.sh build`: make the proposal runnable, without touching the
   approved one.** Rejects proposals that fail the automatic checks, then
   compiles the candidate in a separate workspace (`~/candidate_ws`) and runs all
   its tests.
7. **`./robot.sh trial candidate`: measure the proposal the same way.** Runs the
   candidate in Gazebo under the same conditions as step 4 (same world, starting
   pose, and duration), so the two measurements are comparable.
8. **`./robot.sh compare`: decide whether it is actually better.** Puts both
   measurements side by side and gives a verdict. It counts as better only if
   it turns back and forth less **without** colliding, getting stuck, or
   stopping more. Passing tests alone does not prove that.
9. **`./robot.sh adopt`: make the better controller the approved one.** After
   you confirm, backs up the current controller, installs the candidate,
   rebuilds, and retests; if anything fails, it undoes itself. Future
   generations start from the adopted controller, and `./robot.sh rollback`
   undoes it.

In short: steps 1-3 prepare, step 4 measures what you have, steps 5-6 create and
build a proposal, steps 7-8 prove whether it is better, and step 9 accepts it.

Rules for the order:

- **Step 4** needs no candidate. Run it before step 5, while the CPU is free
  (Gazebo and the model compete for CPU). Repeat it only after the approved
  controller changes (after `adopt` or `rollback`).
- **If step 5 fails** (`No candidate passed`), run step 5 again (or try a
  different goal or a larger model). Steps 6-8 cannot run until a generation
  passes.
- **Steps 7 and 8** work only after step 6 succeeds; before that they stop with
  `No candidate is built`.
- **For a fair comparison,** repeat steps 4 and 7 in a few obstacle layouts with
  the same trial length; `compare` averages all of them.

The sections below follow the order of the commands, not this table: section 4
describes both trials (steps 3, 4, 7) and `compare` (step 8).

### Running the steps without them interfering

- **One step at a time, in order.** Start the next step only after the current
  one shows its "Wait for" result. A step that ends with `ERROR` has not done
  its job; fix it before moving on.
- **Two terminals are enough:** an SSH terminal for steps 2, 5, 6, 8, and 9, and
  a terminal inside the remote desktop for steps 3, 4, and 7. Keep long steps
  in their own terminal; `generate` keeps running even if you press Ctrl+C or
  SSH disconnects (`./robot.sh status` shows it again).
- **Do not run a trial while a generation runs.** It is allowed, but both
  compete for the CPU: the model gets slower and the simulation less smooth,
  which makes the trial numbers less reliable.
- **`robot.sh` refuses combinations that would break something**, so you cannot
  damage a run by mistake:

| Running now | Refused | Allowed |
| --- | --- | --- |
| `generate` | `adopt`, `.\sync_to_vm.ps1` (a second `generate` shows the running one instead) | `status`, `result`, `doctor`, `build` of an earlier candidate, a trial (slow) |
| A `trial` | A second trial; `build` and `adopt` during a candidate trial; `adopt` and `rollback` during a baseline trial | `generate` (slow), `status`, `result`, `compare` |
| `build` | `trial candidate`, `adopt`, a second `build` | `generate`, `trial baseline` |
| `adopt` | Both trials, `build`, `rollback`, a second `adopt` | `status`, `result` |
| `rollback` | `trial baseline`, `adopt`, a second `rollback` | `status`, `result`, `build` |

When a command is refused, the message says why:

| Message | Meaning and fix |
| --- | --- |
| `Another robot.sh command is using ... (held by PID ...: ./robot.sh ...)` | That command is still running; let it finish |
| `Stopping processes left behind by an earlier robot.sh command; they still hold its lock` | Repaired automatically: leftovers such as a stuck `ros2 topic echo` are stopped (forced if needed), and the command continues |
| `The lock for ... is still held` | Rare: a holder could not be stopped (for example, owned by another user); check with the `fuser -v` command shown |
| `A simulation is already running` | `./robot.sh stop-sim` |
| `A generation is still running (PID ...)` | Wait for it: `./robot.sh status` |

Not sure what to do next? Run `./robot.sh` with no arguments; it looks at the
current state and prints the next command. `./robot.sh help` lists all commands.

## 1. Copy the project to the VM: one command

Complete PROJECT_GUIDE.md section 2 first (ROS 2, Docker, Ollama, test image).
Then, in **local Windows PowerShell**, run this whenever files change on Windows:

```powershell
Set-Location 'D:\0.DEV_Local\Release4\ms_robotics_simple_selfcode_e2e'
.\sync_to_vm.ps1
```

It asks for your SSH password twice (once to copy, once to apply), unless you set
up an SSH key (below). It copies **all project files** (source, tests, scripts,
guides, and CI) in one archive, then on the VM:

| What | How |
| --- | --- |
| Never overwritten | `runs/`, `observations/`, `adoptions/`, `generation-*.log`, `.robot/`, `build/`, `install/`, `log/` (they are not copied) |
| Kept | The VM's `robot.conf`, once it exists (your settings) |
| Refused for safety | While a generation is running, or when an adopted controller on the VM differs from Windows (copy it back first; see "After adopting") |
| Done for you | Makes `robot.sh` executable, checks it, and rebuilds the workspace if the source changed |
| Reported | If `Dockerfile.test` changed, the command to rebuild the test image |

To sync anyway after a refusal: `.\sync_to_vm.ps1 -Force`. Files deleted on
Windows are not deleted on the VM. For a different server or folder:
`.\sync_to_vm.ps1 -Server user@host -RemoteDir folder_name`.

If PowerShell reports that running scripts is disabled, run it once with:
`powershell -ExecutionPolicy Bypass -File .\sync_to_vm.ps1`.

Edit `robot.sh` only with an editor that keeps Linux (LF) line endings; Windows
(CRLF) line endings make bash fail with `$'\r': command not found`.

### 1.1 Optional: sign in with an SSH key instead of a password

Industry practice is key-based SSH, which also removes the password prompts. In
**local Windows PowerShell**, once (press Enter to accept the defaults and set a
passphrase if you like):

```powershell
ssh-keygen -t ed25519
Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub" | ssh azureuser@130.131.248.86 "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
ssh azureuser@130.131.248.86 "echo key login works"
```

The last command should not ask for the server password. Keep the private key
(`id_ed25519`, without `.pub`) on your PC only; never copy or share it.

### 1.2 Check the VM

In an **SSH terminal**:

```bash
cd ~/simple_robot_selfcode_ws
./robot.sh doctor
```

Every line should show `[ok]`. Each `[FAIL]` line names the fix and the guide
section. If the only failure is Docker access in this terminal, you do not need
`newgrp docker`: `doctor` and `generate` re-run themselves with the docker group.

`doctor` also starts the test image once with the same isolation `generate` uses
(no network, read-only, non-root) and checks that a program copied to `/tmp` can
run: `[ok] Test container can run built programs`. Without this, every attempt
fails with `[Errno 13] Permission denied: '/tmp/work/build/...'`.

To run that check by hand, plain `docker` commands in an SSH terminal that lacks
the docker group fail with `permission denied ... docker.sock`; prefix them with
`sg docker -c '...'`, run `newgrp docker` first, or reconnect SSH.

## 2. Generate candidates (SSH)

```bash
cd ~/simple_robot_selfcode_ws
./robot.sh generate
```

> **Which model runs?** Without `--model`, `generate` picks the model from the VM's
> GPU and RAM, unless `MODEL` is set in `robot.conf`:
>
> | VM | Model | Time limit per reply |
> | --- | --- | --- |
> | With a GPU | `qwen2.5-coder:7b` | 600 s |
> | 16 GB or more, no GPU | `qwen2.5-coder:7b` | 1800 s |
> | Less than 16 GB, no GPU | `qwen2.5-coder:1.5b` | 600 s |
>
> `generate` prints the choice when it starts, for example
> `Model: qwen2.5-coder:1.5b (up to 600s per reply), attempts: 3`.
> To see the model before generating, run `./robot.sh doctor` (`recommended model: ...`).
> To see the model of a generation that is already running, run `pgrep -af improve.py`
> and read the `--model` value.

For a quicker try with the small model (an empty or broken reply is retried, up to 3 attempts):

```bash
cd ~/simple_robot_selfcode_ws
./robot.sh generate --model qwen2.5-coder:1.5b --model-timeout 600 --attempts 3
```

What it does, in order:

1. Checks Docker, the test image, Ollama, and `improve.py`; stops with the fix if
   anything is missing. Warns if Gazebo is running.
2. Chooses the model for this VM: `qwen2.5-coder:1.5b` on an 8 GB CPU-only VM,
   `qwen2.5-coder:7b` with a 30-minute reply limit on a 16 GB CPU-only VM, and
   `qwen2.5-coder:7b` with a GPU. Pulls it if needed.
3. Starts `improve.py` in the background with a saved `generation-<time>.log`,
   so it **keeps running if you press Ctrl+C or SSH disconnects**.
4. Shows its output, plus a progress line every minute, for example
   `12:05:00 6m00s elapsed: the model is writing attempt 1 (the slowest step on a CPU)`.
5. When it ends, shows the result: for a pass, the code changes and the automatic
   checks; for a failure, why each attempt failed.

Expect 5-30 minutes on a CPU-only VM.

| Need | Command |
| --- | --- |
| Watch again after Ctrl+C or a disconnect | `./robot.sh status` |
| Cancel the generation | `./robot.sh stop` |
| Stop a leftover Gazebo simulation | `./robot.sh stop-sim` |
| Show the last result again | `./robot.sh result` |
| A different goal | `./robot.sh generate --goal "Commit to a turn direction until the forward sector is clear"` |
| A specific model | `./robot.sh generate --model qwen2.5-coder:7b --model-timeout 1800` |
| Fewer or more retries | `./robot.sh generate --attempts 5` |
| Proof of concept: skip the model and use the built-in fallback candidate (PROJECT_GUIDE.md section 5) | `./robot.sh generate --fallback --attempts 0` |
| Try the model, then the fallback if no attempt passes | `./robot.sh generate --fallback` |

If a generation is already running, `generate` shows its progress instead of
starting a second one.

### `build` says "No passing candidate to build yet"

```text
ERROR: No passing candidate to build yet. A generation is still running (PID 66032); wait for it to pass: ./robot.sh status
```

This means `build` has nothing to build yet, not that something is broken.

- **"No passing candidate to build yet"**: `./robot.sh build` builds the most
  recent candidate controller that passed its build and tests. It looks for that
  candidate in `.robot/last_candidate`, and none exists yet (`cmd_build`).
- **"A generation is still running (PID 66032)"**: an earlier `./robot.sh generate`
  is still running as process 66032. When a generation passes, it saves its
  candidate for `build` to use. That message comes from `waiting_hint`.

**What to do:**

1. Check progress with `./robot.sh status`. Run it again until it says a candidate passed.
2. Optionally run `./robot.sh review` to check the candidate before building.
3. Run `./robot.sh build`.

Don't start another `generate`; it will just show you the one that's already running.

**How long to wait:** usually 5-30 minutes on a CPU-only VM. In the worst case,
all 3 attempts run until the model's time limit, plus a Docker build and test for
each: about 30-40 minutes on an 8 GB VM (10-minute limit) or 1.5-2 hours on a
16 GB VM (30-minute limit). If `status` stays on the same attempt for longer than
the limit, run `./robot.sh stop` and generate again.

**Don't want to wait?** Cancel and start a quicker generation with the small model.
An empty or broken reply counts as one failed attempt and is retried, up to 3 attempts:

```bash
./robot.sh stop
./robot.sh generate --model qwen2.5-coder:1.5b --model-timeout 600 --attempts 3
```

## 3. Review and build (SSH)

The review runs automatically when a candidate passes. To see it again:

```bash
./robot.sh review
```

It shows the controller diff (`-` approved, `+` candidate), the generated test
names, and these checks:

| Check | If it fails |
| --- | --- |
| No Markdown fences | Rejected |
| No tests inside the controller header | Rejected |
| Defines `Motion` and `choose_motion()` | Rejected |
| Decision logic changed (ignoring comments and spacing) | Rejected: no fix was proposed |
| No file, process, network, or thread code | Rejected |
| Header guard kept | Warning |
| Generated tests are not just a copy of the baseline tests | Warning |

The checks cannot tell whether the change implements the goal; read the diff.
Then build it:

```bash
./robot.sh build
```

This refuses rejected candidates, then builds the candidate in `~/candidate_ws`
and runs all its tests, leaving the approved workspace untouched. On a failure it
shows the last 25 lines; the full log is `.robot/candidate-build.log`.

## 4. Simulate and compare (remote desktop terminal)

These are steps 3, 4, 7, and 8 of the table at the top. Steps 3 and 4 come
**before** generating; steps 7 and 8 come **after** a successful build.

Open a terminal **inside the remote desktop**. The baseline needs no candidate,
so you can record it at any time, ideally before generating (Gazebo and the
model compete for CPU):

```bash
cd ~/simple_robot_selfcode_ws
./robot.sh trial baseline
```

Only after `./robot.sh build` has succeeded, record the candidate and compare:

```bash
cd ~/simple_robot_selfcode_ws
./robot.sh trial candidate
./robot.sh compare
```

> **Wait for each trial to finish.** For both `./robot.sh trial baseline` and
> `./robot.sh trial candidate`, wait until it records for 60 seconds, stops
> Gazebo, then asks `Did the robot hit an obstacle during the trial? [y/N]`.
> Answer it before starting the next trial; starting `trial candidate` while the
> baseline is still recording fails with `A simulation is already running`.
>
> Before the candidate trial, check that the baseline was actually recorded:
>
> ```bash
> ls observations/
> ```
>
> You should see a `baseline-<date>-<time>` folder containing `metrics.json`. If
> there isn't one, run `./robot.sh trial baseline` first. `compare` needs both
> trials, and it also tells you if one is missing.

If a simulation is still running from earlier (for example a manual
`ros2 launch`, or Gazebo left open), `trial` lists it and refuses to start,
because a leftover controller would also send velocity commands and spoil the
recording. Stop it with one command:

```bash
./robot.sh stop-sim
```

It lists your own leftover Gazebo, launch, bridge, and controller processes,
asks them to stop as Ctrl+C would, and forces any that do not stop within
15 seconds. It never touches other users' processes.

Each `trial`:

1. Checks there is a display, the workspace is built, and no simulation is
   already running, and that `simple_robot` resolves to the right workspace.
2. Launches Gazebo, waits for lidar scans (up to 90 s), then records for
   60 seconds while you watch. Each trial restarts the world, so every trial
   starts from the same pose.
3. Stops Gazebo and prints the trial's numbers.
4. Asks `Did the robot hit an obstacle during the trial? [y/N]`. Collisions are
   not detected automatically, so watch the robot.

Use `./robot.sh trial candidate 120` for a longer trial; compare trials of the
same length. Repeat trials, and try other obstacle layouts (guide section 10C);
`compare` averages all trials of the current baseline and candidate.

`compare` prints a table like this, and a verdict:

```text
Comparison: 2 baseline trial(s) vs 2 candidate trial(s)
  Measure (average per trial)             Baseline  Candidate  Better?
  Left/right turn changes per minute           6.5        2.0  yes
  Longest turn in place (s)                    4.1        2.3  yes
  Time turning in place (s)                   21.3       14.0  yes
  Time driving forward (s)                    38.7       46.0  yes
  Commanded forward distance (m)               7.74       9.2  yes
  Time stopped (s)                              0.0        0.0  same
  Collisions (baseline): 0 of 2 trial(s)
  Collisions (candidate): 0 of 2 trial(s)

PROMISING: fewer left/right turn changes without losing forward motion. ...
```

(Example output; your numbers will differ.)

| Verdict | Meaning |
| --- | --- |
| `PROMISING` | Fewer turn-direction changes, no collision, no large loss of forward motion |
| `REJECT` | The candidate hit an obstacle in at least one trial |
| `NOT BETTER` | No fewer turn changes, or it drives much less or stops much more (it may be stuck) |
| `INCONCLUSIVE` | The baseline did not oscillate in these trials; try a more symmetric layout |

The numbers come from the **commanded** velocities on `/cmd_vel`, not the robot's
measured position. Turning in place is `angular.z` without forward speed; a turn
change is `angular.z` switching between positive and negative.

Each trial is saved in `observations/<label>-<time>/`:

| File | Contents |
| --- | --- |
| `metrics.json` | The trial's numbers, the controller's fingerprint, and your collision answer |
| `cmd_vel.csv` | Every velocity command |
| `bag/` | A ROS bag of `/cmd_vel` and `/scan`, to replay later |
| `launch.log` | Gazebo and controller output |

To replay a recorded bag: `ros2 bag play observations/<label>-<time>/bag`.

## 5. Adopt or roll back (SSH)

Only after `compare` says `PROMISING` in several layouts:

```bash
./robot.sh adopt
```

It refuses unless `compare` shows an improvement (`--force` overrides this), the
built candidate is still in `~/candidate_ws`, and no generation is running.
After you type `ADOPT`, it:

1. Saves the current controller and `CMakeLists.txt` in `adoptions/<time>/`.
2. Copies in the candidate header, and adds its tests as `test_adopted_<time>`
   (a unique name, so later candidates still build).
3. Rebuilds and tests the approved workspace. If that fails, it restores the
   previous controller automatically.

Undo the last adoption with `./robot.sh rollback` (type `ROLLBACK` to confirm).
Later generations start from the adopted controller.

### 5.1 After adopting: copy the files back to Windows

Otherwise the controller on Windows stays the old one: `.\sync_to_vm.ps1`
refuses to overwrite the adopted controller, and `-Force` would replace it. In
**local Windows PowerShell**:

```powershell
Set-Location 'D:\0.DEV_Local\Release4\ms_robotics_simple_selfcode_e2e'
scp azureuser@130.131.248.86:~/simple_robot_selfcode_ws/src/simple_robot/include/simple_robot/obstacle_avoidance.hpp .\src\simple_robot\include\simple_robot\
scp azureuser@130.131.248.86:~/simple_robot_selfcode_ws/src/simple_robot/CMakeLists.txt .\src\simple_robot\
scp "azureuser@130.131.248.86:~/simple_robot_selfcode_ws/src/simple_robot/test/test_adopted_*.cpp" .\src\simple_robot\test\
```

After a rollback, copy the first two files the same way and delete the rolled-back
`test_adopted_<time>.cpp` from `src\simple_robot\test\` on Windows.

## Settings

Edit `robot.conf` on the VM to change defaults; uncomment a line to use it:

| Setting | Default |
| --- | --- |
| `GOAL` | Reduce left/right oscillation, keep stopping on missing readings |
| `MODEL`, `MODEL_TIMEOUT` | Chosen from the VM's RAM and GPU |
| `ATTEMPTS` | 3 |
| `TRIAL_SECONDS` | 60 |
| `SCAN_WAIT_SECONDS` | 90 |
| `CANDIDATE_WS` | `~/candidate_ws` |

Command-line options such as `--goal` override `robot.conf` for one run.

## Where things are saved

| Path | Contents |
| --- | --- |
| `generation-<time>.log` | Console output of each generation |
| `runs/<run-id>/attempt-N/` | Each candidate's files and `test.log` |
| `observations/` | Gazebo trial recordings and numbers |
| `adoptions/` | Backups taken before each adoption |
| `.robot/history.jsonl` | Audit log: every generate, build, trial, compare, adopt, and rollback; view with `./robot.sh history` |
| `.robot/candidate-build.log` | Last candidate build and test output |

## Engineering practices used

- **One entry point with subcommands** (like `git` or `kubectl`), with
  `./robot.sh help` and a `./robot.sh` "what next" hint.
- **One-command deployment** (`sync_to_vm.ps1`): an explicit list of project
  files is packed and applied atomically on the VM, with safety refusals and no
  overwriting of VM-only results or settings.
- **Key-based SSH** recommended instead of passwords.
- **Readiness check** (`doctor`) that fails fast with the exact fix.
- **Strict bash** (`set -Eeuo pipefail`), linted with
  [ShellCheck](https://www.shellcheck.net/) in CI; clear exit codes (0 success,
  1 failure, 2 usage error).
- **Configuration as a file** (`robot.conf`), not edits to the script.
- **One lock per resource** (generator start-up, candidate workspace, approved
  workspace, simulation), so only commands that really conflict wait; for
  example, a baseline trial can run while a generation runs.
- **Long jobs survive disconnects** and can be reattached (`status`) or cancelled
  (`stop`).
- **Human approval gate** for changing the approved controller, with an automatic
  backup and automatic rollback on a failed build.
- **Evidence for every trial**: metrics, raw commands, and a replayable ROS bag;
  results are matched to the exact controller version by its file fingerprint.
- **Append-only audit log** of every action.
- **Automated tests** for the metrics and the script itself
  (`tests/test_trial_metrics.py`, `tests/test_robot_sh.py`), run in CI.

## Troubleshooting

| Message | Fix |
| --- | --- |
| `bash: ./robot.sh: Permission denied` | Run `.\sync_to_vm.ps1` again (it sets this), or `chmod +x robot.sh` |
| `$'\r': command not found` | Windows line endings; restore `robot.sh` with LF endings and run `.\sync_to_vm.ps1` |
| `REFUSED: a generation is running` (sync) | Wait for it (`./robot.sh status`), or `.\sync_to_vm.ps1 -Force` |
| `REFUSED: the VM's approved controller differs` (sync) | Copy the adopted files back to Windows ("After adopting"), then sync |
| `running scripts is disabled on this system` | `powershell -ExecutionPolicy Bypass -File .\sync_to_vm.ps1` |
| `[FAIL] This terminal cannot use Docker` | `sudo usermod -aG docker $USER`, then reconnect SSH (guide 2B) |
| `No graphical display` | Run `trial` in a terminal inside the remote desktop, not SSH |
| `A simulation is already running` or `Gazebo is already running` | `./robot.sh stop-sim` (sync first if your VM has the older message) |
| `No candidate is built` from `trial candidate` or `compare` | Expected until a generation passes and `./robot.sh build` succeeds; record `trial baseline` meanwhile |
| `No lidar scans after 90s` | Rendering problem; see REMOTE_DESKTOP_SETUP.md section 4 and the trial's `launch.log` |
| `Another robot.sh command is using ... (held by PID ...: ./robot.sh ...)` | That command is still running, often a `trial` in the remote desktop terminal; let it finish. If no such command is running, the lock is released automatically when its process ends |
| `The trials do not show an improvement yet` | Run more trials and `./robot.sh compare`; `--force` only if you are sure |
| `ROS bag not recorded` | Metrics are unaffected; see the trial's `bag.log` |

## Limitations

- Generation quality depends on the model; on an 8 GB CPU-only VM most candidates
  fail or change nothing. A larger VM with the 7B model works better.
- Collisions are reported by you, not detected automatically.
- The metrics use commanded velocities, not measured robot positions.
- Each trial needs the remote desktop because Gazebo's lidar requires rendering.
- Simulation results do not make a controller safe for a real robot
  (guide section 11).
