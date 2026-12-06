#!/usr/bin/env bash
# robot.sh: one-command workflow to generate, review, build, simulate, compare,
# and adopt obstacle-avoidance candidates. Run './robot.sh help' for usage.
# Exit codes: 0 success, 1 failure, 2 usage error.

set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly ROOT
readonly STATE="$ROOT/.robot"
readonly HEADER_REL="src/simple_robot/include/simple_robot/obstacle_avoidance.hpp"
readonly GENERATED_TEST_REL="src/simple_robot/test/test_generated.cpp"
readonly BASELINE_TEST_REL="src/simple_robot/test/test_obstacle_avoidance.cpp"
readonly CMAKE_REL="src/simple_robot/CMakeLists.txt"
readonly IMAGE="simple-robot-test:jazzy"
readonly ROS_SETUP="${ROBOT_ROS_SETUP:-/opt/ros/jazzy/setup.bash}"  # override only in tests
readonly OLLAMA_URL="http://127.0.0.1:11434"
# Processes of a robot simulation: Gazebo, the launch, the bridge, and the controller.
# ROBOT_SIM_PATTERN is for tests only, so they never touch a real simulation.
# ROBOT_GENERATOR_PATTERN is for tests only, so they never see a real generation.
readonly GENERATOR_PATTERN="${ROBOT_GENERATOR_PATTERN:-python3 .*improve\.py}"
readonly SIM_PATTERN="${ROBOT_SIM_PATTERN:-ros2 launch simple_robot|gz sim|parameter_bridge|obstacle_avoider}"

# Defaults; override them in robot.conf (see AUTOMATION.md).
CANDIDATE_WS="$HOME/candidate_ws"
GOAL="Reduce left/right oscillation when obstacles are nearly symmetric, while keeping stop behavior on missing readings"
ATTEMPTS=3
MODEL=""          # empty: chosen from the VM's RAM and GPU
MODEL_TIMEOUT=""  # empty: chosen with the model
TRIAL_SECONDS=60
SCAN_WAIT_SECONDS=90
if [[ -f "$ROOT/robot.conf" ]]; then
  # shellcheck source=/dev/null
  source "$ROOT/robot.conf"
fi

LAUNCH_PID=""
BAG_PID=""
CHILD_PID=""
COMMAND_LINE=""

# ---------- output ----------
ts() { date +%H:%M:%S; }
info() { printf '%s %s\n' "$(ts)" "$*"; }
pass() { printf '  [ok]   %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*"; }
warn() { printf '  [warn] %s\n' "$*"; }
die() { printf '%s ERROR: %s\n' "$(ts)" "$*" >&2; exit 1; }
usage_error() { printf 'Usage error: %s\nRun: ./robot.sh help\n' "$*" >&2; exit 2; }
next_step() { printf '\nNext: %s\n' "$*"; }
elapsed() { printf '%dm%02ds' $(($1 / 60)) $(($1 % 60)); }

# ---------- helpers ----------
record_event() {  # append-only audit log: command outcome [key=value ...]
  python3 - "$STATE/history.jsonl" "$@" <<'EOF' || true
import datetime, getpass, json, sys
path, command, outcome, *details = sys.argv[1:]
entry = {"time": datetime.datetime.now().isoformat(timespec="seconds"),
         "user": getpass.getuser(), "command": command, "outcome": outcome}
entry.update(item.split("=", 1) for item in details if "=" in item)
with open(path, "a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\n")
EOF
}

source_ros() {  # source ROS, and a workspace if given, despite 'set -u'
  [[ -f "$ROS_SETUP" ]] || die "ROS 2 Jazzy not found at $ROS_SETUP (guide section 2A)."
  set +u
  # shellcheck source=/dev/null
  source "$ROS_SETUP"
  if [[ $# -gt 0 ]]; then
    if [[ ! -f "$1/install/setup.bash" ]]; then
      set -u
      die "$1 is not built (no install/setup.bash)."
    fi
    # shellcheck source=/dev/null
    source "$1/install/setup.bash"
  fi
  set -u
}

lock_purpose() {
  case "$1" in
    simulation) echo "the simulation (a trial is running)" ;;
    generate) echo "the generator start-up" ;;
    candidate) echo "the candidate workspace ($CANDIDATE_WS)" ;;
    approved) echo "the approved controller workspace" ;;
  esac
}

lock_holders() {  # lock-file: PIDs of other processes that have it open
  local link
  for link in /proc/[0-9]*/fd/*; do
    if [[ "$(readlink "$link" 2>/dev/null)" == "$1" ]]; then
      link=${link#/proc/}
      echo "${link%%/*}"
    fi
  done | sort -u
}

release_stale_lock() {  # name fd: the robot.sh command that took the lock has ended
  # Only robot.sh opens these lock files, so any remaining holder is a process left
  # behind by an earlier robot.sh command (for example a stuck 'ros2 topic echo').
  local name=$1 fd=$2 file="$STATE/$1.lock" pids pid
  eval "exec $fd>&-"  # close our handle so only the other holders are listed
  pids=$(lock_holders "$file")
  if [[ -n "$pids" ]]; then
    info "Stopping processes left behind by an earlier robot.sh command; they still hold its lock:"
    for pid in $pids; do
      printf '  PID %s: %s\n' "$pid" "$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null)"
    done
    # shellcheck disable=SC2086 # one argument per PID
    kill $pids 2>/dev/null || true
    for _ in 1 2 3; do
      if [[ -z "$(lock_holders "$file")" ]]; then break; fi
      sleep 1
    done
    pids=$(lock_holders "$file")
    # shellcheck disable=SC2086 # one argument per PID
    if [[ -n "$pids" ]]; then kill -KILL $pids 2>/dev/null || true; sleep 1; fi
  fi
  eval "exec $fd>\"\$file\""
  flock -n "$fd" || die "The lock for $(lock_purpose "$name") is still held. Check with: fuser -v $file"
}

# One lock per resource, so only commands that really conflict wait for each other:
# generate | candidate (~/candidate_ws) | approved (this workspace) | simulation (Gazebo).
acquire_lock() {
  local name=$1 fd holder="" info="$STATE/$1.lock.info"
  case "$name" in
    simulation) exec 6>"$STATE/simulation.lock"; fd=6 ;;
    generate) exec 7>"$STATE/generate.lock"; fd=7 ;;
    candidate) exec 8>"$STATE/candidate.lock"; fd=8 ;;
    approved) exec 9>"$STATE/approved.lock"; fd=9 ;;
    *) die "Internal error: unknown lock '$name'." ;;
  esac
  if ! flock -n "$fd"; then
    if [[ -f "$info" ]] && kill -0 "$(cut -d'|' -f1 "$info")" 2>/dev/null; then
      holder=" (held by $(cut -d'|' -f2- "$info"))"
      die "Another robot.sh command is using $(lock_purpose "$name")$holder; wait for it to finish."
    fi
    release_stale_lock "$name" "$fd"
  fi
  printf '%s|PID %s: ./robot.sh %s, since %s\n' "$$" "$$" "$COMMAND_LINE" "$(ts)" >"$info"
}

unlocked() { "$@" 6>&- 7>&- 8>&- 9>&-; }  # run a command without passing on robot.sh locks

sha12() { sha256sum "$1" | cut -c1-12; }
code_only() { sed -e 's://.*$::' "$1" | tr -d '[:space:]'; }
in_docker_group() { id -nG "$@" | tr ' ' '\n' | grep -qx docker; }
docker_usable() { docker info >/dev/null 2>&1; }

ensure_docker() {  # re-run the command under the docker group if only this shell lacks it
  if docker_usable; then return 0; fi
  if [[ -z "${ROBOT_SG:-}" ]] && in_docker_group "$USER" && ! in_docker_group; then
    info "This terminal lacks the docker group; re-running with it (same effect as 'newgrp docker')."
    export ROBOT_SG=1
    exec sg docker -c "$(printf '%q ' "$ROOT/robot.sh" "$@")"
  fi
  return 1
}

default_model() {  # prints "<model> <timeout-seconds>" for this VM
  local mem_kb gpu=0
  mem_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then gpu=1; fi
  if [[ -e /dev/kfd ]]; then gpu=1; fi
  if ((gpu)); then
    echo "qwen2.5-coder:7b 600"
  elif ((mem_kb >= 15000000)); then
    echo "qwen2.5-coder:7b 1800"
  else
    echo "qwen2.5-coder:1.5b 600"
  fi
}

model_pulled() {
  local models
  models=$(ollama list 2>/dev/null | awk 'NR > 1 {print $1}') || return 1
  grep -Fxq "$1" <<<"$models"
}

generator_pid() {
  local pid=""
  if [[ -f "$STATE/generator.pid" ]]; then pid=$(<"$STATE/generator.pid"); fi
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null && grep -qa improve.py "/proc/$pid/cmdline" 2>/dev/null; then
    echo "$pid"
    return 0
  fi
  pid=$(pgrep -f "$GENERATOR_PATTERN" | head -n 1 || true)
  if [[ -n "$pid" ]]; then
    echo "$pid"
    return 0
  fi
  return 1
}

latest_log() {
  find "$ROOT" -maxdepth 1 -name 'generation-*.log' -printf '%T@ %p\n' 2>/dev/null |
    sort -nr | head -n 1 | cut -d' ' -f2- || true
}

run_dir_of_log() { grep -o 'in /.*runs/[0-9a-f]*' "$1" | tail -n 1 | sed 's/^in //' || true; }
passed_attempt() { grep -h 'Build and tests passed:' "$1" | tail -n 1 | sed 's/.*passed: //' || true; }

waiting_hint() {  # $1: what to run once a candidate exists; mentions a running generation
  local pid
  if pid=$(generator_pid); then
    echo "A generation is still running (PID $pid); wait for it to pass: ./robot.sh status"
  else
    echo "Run: $1"
  fi
}

has_trial() {  # label header-sha
  local file
  for file in "$ROOT"/observations/"$1"-*/metrics.json; do
    if [[ -f "$file" ]] && grep -q "\"header_sha\": \"$2\"" "$file"; then return 0; fi
  done
  return 1
}

record_once() {  # log command outcome [details]: record a generation outcome only once
  local marker
  marker="$STATE/recorded/$(basename "$1")"
  if [[ -f "$marker" ]]; then return 0; fi
  mkdir -p "$STATE/recorded"
  touch "$marker"
  shift
  record_event "$@"
}

# ---------- readiness ----------
check_ready() {  # mode: full | generate; returns 1 if a blocking check fails
  local mode=$1 failed=0 model timeout help_text
  read -r model timeout <<<"$(default_model)"
  if [[ -f "$ROS_SETUP" ]]; then pass "ROS 2 Jazzy installed"; else
    fail "ROS 2 Jazzy missing (guide section 2A)"; failed=1
  fi
  if [[ -f "$ROOT/install/setup.bash" ]]; then
    pass "Approved workspace built"
  elif [[ "$mode" == full ]]; then
    fail "Workspace not built: colcon build (guide section 2E)"; failed=1
  else
    warn "Workspace not built; needed later for trials (guide section 2E)"
  fi
  if ! command -v docker >/dev/null 2>&1; then
    fail "Docker not installed: sudo apt install -y docker.io (guide section 2B)"; failed=1
  elif ! docker_usable; then
    fail "This terminal cannot use Docker: sudo usermod -aG docker $USER, then reconnect SSH (guide section 2B)"; failed=1
  else
    pass "Docker usable"
    if docker image inspect "$IMAGE" >/dev/null 2>&1; then
      pass "Test image $IMAGE built"
      if [[ "$mode" == full ]]; then
        # Same isolation as improve.py: the tests compiled in /tmp must be able to run there.
        if timeout 120 docker run --rm --network none --read-only --cap-drop ALL \
          --security-opt no-new-privileges --user 65534:65534 \
          --tmpfs /tmp:rw,exec,nosuid,nodev,size=64m --workdir /tmp \
          "$IMAGE" bash -c 'cp /bin/true /tmp/t && /tmp/t' >/dev/null 2>&1; then
          pass "Test container can run built programs"
        else
          fail "Test container cannot run built programs from /tmp, so every candidate would fail (AUTOMATION.md section 1.2)"; failed=1
        fi
      fi
    else
      fail "Test image missing: docker build -f Dockerfile.test -t $IMAGE . (guide section 2F)"; failed=1
    fi
  fi
  if ! command -v ollama >/dev/null 2>&1; then
    fail "Ollama not installed: curl -fsSL https://ollama.com/install.sh | sh (guide section 2C)"; failed=1
  elif ! curl -fsS "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then
    fail "Ollama not responding: sudo systemctl enable --now ollama"; failed=1
  else
    pass "Ollama running"
    if model_pulled "$model"; then pass "Model $model pulled"; else
      warn "Model $model not pulled yet; 'generate' pulls it"
    fi
  fi
  help_text=$(python3 "$ROOT/improve.py" --help 2>/dev/null || true)
  # Older copies mount the test container's /tmp noexec, so no candidate can ever pass.
  if grep -q -- '--fallback' <<<"$help_text" && grep -q '/tmp:rw,exec' "$ROOT/improve.py"; then
    pass "improve.py is current"
  else
    fail "improve.py missing or outdated: copy it from Windows (AUTOMATION.md, step 1)"; failed=1
  fi
  if [[ -f "$ROOT/trial_metrics.py" ]]; then pass "trial_metrics.py present"; else
    fail "trial_metrics.py missing: copy it from Windows (AUTOMATION.md, step 1)"; failed=1
  fi
  info "Memory available: $(awk '/^MemAvailable:/ {printf "%.1f", $2 / 1048576}' /proc/meminfo) GiB; recommended model: $model (timeout ${timeout}s)"
  if [[ -n "$(sim_pids)" ]]; then warn "A simulation is running and slows the model down; stop it: ./robot.sh stop-sim"; fi
  return "$failed"
}

# ---------- commands ----------
cmd_help() {
  cat <<'EOF'
Usage: ./robot.sh <command> [options]

Workflow (S = SSH terminal, D = terminal inside the remote desktop):
  S  ./robot.sh doctor                    Check the VM is ready (guide section 2)
  S  ./robot.sh generate [options]        Generate candidates (section 5); survives SSH disconnects
  S  ./robot.sh status                    Reattach to a running generation
  S  ./robot.sh build                     Build and test the passing candidate in ~/candidate_ws (section 7)
  D  ./robot.sh trial baseline [seconds]  Run the approved controller in Gazebo and record it (section 8)
  D  ./robot.sh trial candidate [seconds] Run the candidate in Gazebo and record it
  S  ./robot.sh compare                   Compare the recorded trials
  S  ./robot.sh adopt [--force]           Make the candidate the approved controller (section 9)

Other commands:
  ./robot.sh                Show the next step
  ./robot.sh result         Show the latest generation result
  ./robot.sh review [dir]   Re-run the automatic checks and show the code changes
  ./robot.sh stop           Cancel a running generation
  ./robot.sh stop-sim       Stop a leftover Gazebo simulation
  ./robot.sh rollback       Undo the last adoption
  ./robot.sh history        Show the audit log of recent commands

generate options:
  --model NAME          Ollama model (default: chosen from RAM/GPU)
  --model-timeout SECS  Seconds per model reply (default: chosen with the model)
  --goal TEXT           Behavior to improve (default in robot.conf)
  --attempts N          Retries, 1-5 (default 3); 0 with --fallback skips the model
  --fallback            Proof of concept: if no model attempt passes, test a built-in
                        candidate (not model-generated) so the next steps can be tried

Settings: robot.conf. Audit log: .robot/history.jsonl. Details: AUTOMATION.md
EOF
}

cmd_doctor() {
  info "Checking this VM (guide section 2)..."
  if check_ready full; then
    info "Ready."
    next_step "./robot.sh generate"
  else
    die "Fix the [FAIL] items above, then run ./robot.sh doctor again."
  fi
}

cmd_generate() {
  local model=$MODEL timeout=$MODEL_TIMEOUT goal=$GOAL attempts=$ATTEMPTS pid log
  local default_name default_timeout fallback=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --model) model=${2:?--model needs a value}; shift 2 ;;
      --model-timeout) timeout=${2:?--model-timeout needs a value}; shift 2 ;;
      --goal) goal=${2:?--goal needs a value}; shift 2 ;;
      --attempts) attempts=${2:?--attempts needs a value}; shift 2 ;;
      --fallback) fallback=(--fallback); shift ;;
      -h | --help) cmd_help; return 0 ;;
      *) usage_error "unknown generate option '$1'" ;;
    esac
  done
  if pid=$(generator_pid); then
    info "A generator is already running (PID $pid); showing its progress."
    cmd_status
    return 0
  fi
  acquire_lock generate
  read -r default_name default_timeout <<<"$(default_model)"
  if [[ -z "$model" ]]; then model=$default_name; fi
  if [[ -z "$timeout" ]]; then
    if [[ "$model" == "$default_name" ]]; then timeout=$default_timeout; else timeout=600; fi
  fi
  info "Checking readiness..."
  check_ready generate || die "Fix the [FAIL] items above, then run ./robot.sh generate again."
  if [[ "$attempts" != 0 ]] && ! model_pulled "$model"; then
    info "Pulling $model (one-time download)..."
    ollama pull "$model"
  fi
  log="$ROOT/generation-$(date +%Y%m%d-%H%M%S).log"
  info "Model: $model (up to ${timeout}s per reply), attempts: $attempts"
  if ((${#fallback[@]})); then
    info "Fallback: if no model attempt passes, the built-in candidate (not model-generated) is tested."
  fi
  info "Goal: $goal"
  setsid nohup python3 -u "$ROOT/improve.py" --model "$model" --attempts "$attempts" \
    --model-timeout "$timeout" --goal "$goal" "${fallback[@]}" >"$log" 2>&1 </dev/null 6>&- 7>&- 8>&- 9>&- &
  pid=$!
  printf '%s\n' "$pid" >"$STATE/generator.pid"
  date +%s >"$STATE/generator.start"
  record_event generate started "model=$model" "timeout=$timeout" "attempts=$attempts" \
    "fallback=${#fallback[@]}" "goal=$goal" "log=$log"
  info "Generator started (PID $pid). It keeps running if you press Ctrl+C or SSH disconnects."
  flock -u 7
  cmd_status
}

phase() {
  local run attempts current
  if grep -q '^Using the built-in fallback' "$1"; then
    echo "Docker is building and testing the built-in fallback candidate"
    return 0
  fi
  run=$(run_dir_of_log "$1")
  attempts=$(grep -c '^Generating attempt' "$1" || true)
  if [[ -z "$run" || "$attempts" -eq 0 ]]; then
    echo "checking Docker and loading the model"
    return 0
  fi
  current="$run/attempt-$attempts"
  if [[ ! -d "$current" ]]; then
    echo "the model is writing attempt $attempts (the slowest step on a CPU)"
  elif [[ ! -f "$current/test.log" ]]; then
    echo "Docker is building and testing attempt $attempts"
  else
    echo "attempt $attempts finished; starting the next step"
  fi
}

print_new_lines() {  # log shown-count; prints lines after shown-count and echoes the new total
  local total
  total=$(wc -l <"$1")
  if ((total > $2)); then sed -n "$(($2 + 1)),${total}p" "$1" | sed 's/^/  | /' >&2; fi
  echo "$total"
}

cmd_status() {
  local log pid start now shown=0 last_beat=0
  log=$(latest_log)
  [[ -n "$log" ]] || die "No generation has run yet. Start one: ./robot.sh generate"
  if ! pid=$(generator_pid); then
    info "No generator is running."
    cmd_result
    return 0
  fi
  start=$(cat "$STATE/generator.start" 2>/dev/null || stat -c %Y "$log")
  info "Watching $(basename "$log"). Ctrl+C stops watching only; generation continues."
  trap 'printf "\n"; info "Stopped watching. Generation continues: ./robot.sh status to reattach, ./robot.sh stop to cancel."; exit 0' INT
  while kill -0 "$pid" 2>/dev/null; do
    shown=$(print_new_lines "$log" "$shown")
    now=$(date +%s)
    if ((now - last_beat >= 60)); then
      info "$(elapsed $((now - start))) elapsed: $(phase "$log")"
      last_beat=$now
    fi
    sleep 5
  done
  trap - INT
  print_new_lines "$log" "$shown" >/dev/null
  rm -f "$STATE/generator.pid"
  info "Generation finished after $(elapsed $(($(date +%s) - start)))."
  cmd_result
}

cmd_stop() {
  local pid
  if ! pid=$(generator_pid); then
    info "No generator is running."
    return 0
  fi
  kill -TERM "$pid"
  for _ in $(seq 1 10); do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    sleep 1
  done
  if kill -0 "$pid" 2>/dev/null; then kill -KILL "$pid"; fi
  rm -f "$STATE/generator.pid"
  record_event stop ok "pid=$pid"
  info "Generation stopped. A Docker test already running finishes on its own (at most 5 minutes) and removes itself."
}

explain_failure() {
  local test_log=$1
  if head -n 1 "$test_log" | grep -q '^Rejected before build'; then
    echo "  Rejected before build (the reply could not compile):"
    sed -n '2,$p' "$test_log" | sed 's/^/    /'
  elif grep -qi 'permission denied while trying to connect to the docker' "$test_log"; then
    echo "  Docker access failed; this run used an older improve.py (guide section 2H)."
  elif grep -q 'Container test timed out' "$test_log"; then
    echo "  The build or tests took longer than 5 minutes."
  elif grep -q 'error:' "$test_log"; then
    echo "  Compiler errors (first 5):"
    grep -m 5 'error:' "$test_log" | sed 's/^/    /'
  elif grep -q '\[  FAILED  \]' "$test_log"; then
    echo "  Failing tests:"
    grep '\[  FAILED  \]' "$test_log" | sort -u | head -n 10 | sed 's/^/    /'
  else
    echo "  Last lines:"
    tail -n 10 "$test_log" | sed 's/^/    /'
  fi
}

cmd_result() {
  local log attempt run test_log
  log=$(latest_log)
  [[ -n "$log" ]] || die "No generation log found. Run: ./robot.sh generate"
  if generator_pid >/dev/null; then
    info "Generation is still running: ./robot.sh status"
    return 0
  fi
  info "Result of $(basename "$log"):"
  tail -n 4 "$log" | sed 's/^/  | /'
  attempt=$(passed_attempt "$log")
  if [[ -n "$attempt" && -d "$attempt" ]]; then
    printf '%s\n' "$attempt" >"$STATE/last_candidate"
    record_once "$log" generate passed "candidate=$attempt"
    cmd_review "$attempt"
    return 0
  fi
  record_once "$log" generate failed "log=$log"
  if grep -q '^Improvement failed:' "$log"; then
    warn "The run stopped early; see the message above and guide section 6."
  fi
  run=$(run_dir_of_log "$log")
  if [[ -n "$run" ]]; then
    for test_log in "$run"/attempt-*/test.log; do
      if [[ ! -f "$test_log" ]]; then continue; fi
      printf '\n===== %s\n' "${test_log#"$ROOT"/}"
      explain_failure "$test_log"
    done
  fi
  next_step "./robot.sh generate   (try again; a larger model on a bigger VM writes better code)"
}

check_candidate() {  # attempt-dir [quiet]; returns 1 if the candidate must be rejected
  local attempt=$1 quiet=${2:-} header test ok=1
  header="$attempt/$HEADER_REL"
  test="$attempt/$GENERATED_TEST_REL"
  {
    if [[ -f "$attempt/FALLBACK" ]]; then
      warn "Built-in fallback candidate (improve.py --fallback), not written by the model"
    fi
    if grep -q '```' "$header" "$test"; then fail "Markdown fences in the generated files"; ok=0; else
      pass "No Markdown fences"
    fi
    if grep -Eq '\bTEST(_F)?[[:space:]]*\(' "$header"; then fail "Tests inside the controller header"; ok=0; else
      pass "No tests in the controller header"
    fi
    if grep -Eq 'enum[[:space:]]+class[[:space:]]+Motion' "$header" && grep -Eq 'choose_motion[[:space:]]*\(' "$header"; then
      pass "Defines Motion and choose_motion()"
    else
      fail "Missing Motion or choose_motion()"; ok=0
    fi
    if grep -q '#ifndef SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_' "$header"; then pass "Header guard kept"; else
      warn "Header guard missing"
    fi
    if [[ "$(code_only "$ROOT/$HEADER_REL")" == "$(code_only "$header")" ]]; then
      fail "Decision logic unchanged: no fix was proposed"; ok=0
    else
      pass "Decision logic changed"
    fi
    if grep -Eq 'fstream|fopen|popen|system[[:space:]]*\(|socket|std::thread|getenv' "$header" "$test"; then
      fail "File, process, network, or thread code found"; ok=0
    else
      pass "No file, process, network, or thread code"
    fi
    if [[ "$(code_only "$ROOT/$BASELINE_TEST_REL")" == "$(code_only "$test")" ]]; then
      warn "Generated tests are a copy of the baseline tests"
    fi
  } >"$STATE/checks.txt"
  if [[ -z "$quiet" ]]; then cat "$STATE/checks.txt"; elif ((ok == 0)); then grep -F '[FAIL]' "$STATE/checks.txt"; fi
  ((ok == 1))
}

cmd_review() {
  local attempt=${1:-} count
  if [[ -z "$attempt" && -f "$STATE/last_candidate" ]]; then attempt=$(<"$STATE/last_candidate"); fi
  [[ -n "$attempt" && -d "$attempt" ]] || die "No passing candidate to review yet. $(waiting_hint './robot.sh generate')"
  printf '\n'
  info "Review of ${attempt#"$ROOT"/}"
  echo "--- Controller changes (- approved, + candidate):"
  if diff -q --strip-trailing-cr "$ROOT/$HEADER_REL" "$attempt/$HEADER_REL" >/dev/null; then
    echo "  (identical to the approved controller)"
  else
    diff -u --strip-trailing-cr "$ROOT/$HEADER_REL" "$attempt/$HEADER_REL" | tail -n +3 || true
  fi
  count=$(grep -Ec '\bTEST(_F)?[[:space:]]*\(' "$attempt/$GENERATED_TEST_REL" || true)
  echo "--- Generated tests ($count):"
  grep -Eo '\bTEST(_F)?[[:space:]]*\([^)]*\)' "$attempt/$GENERATED_TEST_REL" | sed 's/^/  /' || true
  echo "--- Automatic checks:"
  if check_candidate "$attempt"; then
    info "Automatic checks passed. Read the diff: does it implement the goal and still stop on missing readings?"
    next_step "./robot.sh build"
  else
    info "REJECT this candidate (see [FAIL] above); 'build' will refuse it."
    next_step "./robot.sh generate"
  fi
}

cmd_build() {
  local attempt=${1:-} build_log="$STATE/candidate-build.log"
  if [[ -z "$attempt" && -f "$STATE/last_candidate" ]]; then attempt=$(<"$STATE/last_candidate"); fi
  [[ -n "$attempt" && -d "$attempt" ]] || die "No passing candidate to build yet. $(waiting_hint './robot.sh generate')"
  check_candidate "$attempt" quiet || die "This candidate failed the automatic checks (./robot.sh review); not building it."
  acquire_lock candidate
  info "Building ${attempt#"$ROOT"/} in $CANDIDATE_WS (the approved workspace is not touched); about 1-2 minutes..."
  rm -rf "${CANDIDATE_WS:?}/src" "$CANDIDATE_WS/build" "$CANDIDATE_WS/install" "$CANDIDATE_WS/log"
  mkdir -p "$CANDIDATE_WS"
  cp -R "$attempt/src" "$CANDIDATE_WS/"
  if (cd "$CANDIDATE_WS" && source_ros && unlocked colcon build --packages-select simple_robot &&
    source_ros "$CANDIDATE_WS" &&
    unlocked colcon test --packages-select simple_robot --event-handlers console_direct+ &&
    unlocked colcon test-result --verbose) >"$build_log" 2>&1; then
    printf '%s\n' "$attempt" >"$STATE/built_candidate"
    record_event build passed "candidate=$attempt"
    info "Candidate built and its tests passed. Full log: $build_log"
    next_step "In a terminal INSIDE the remote desktop: ./robot.sh trial baseline, then ./robot.sh trial candidate"
  else
    tail -n 25 "$build_log"
    record_event build failed "candidate=$attempt"
    die "Build or tests failed. Full log: $build_log"
  fi
}

sim_pids() { pgrep -u "$USER" -f "$SIM_PATTERN" || true; }

signal_and_wait() {  # signal seconds: signal all simulation processes; 0 once none are left
  local pids
  pids=$(sim_pids)
  if [[ -z "$pids" ]]; then return 0; fi
  # shellcheck disable=SC2086 # one argument per PID
  kill -s "$1" $pids 2>/dev/null || true
  for _ in $(seq 1 "$2"); do
    if [[ -z "$(sim_pids)" ]]; then return 0; fi
    sleep 1
  done
  return 1
}

cmd_stop_sim() {
  if [[ -z "$(sim_pids)" ]]; then
    info "No simulation is running."
    return 0
  fi
  info "Stopping these simulation processes:"
  pgrep -u "$USER" -af "$SIM_PATTERN" | sed 's/^/  /' || true
  info "Asking them to stop (same as Ctrl+C)..."
  if ! signal_and_wait INT 10; then
    info "Some are still running; asking again (SIGTERM)..."
    if ! signal_and_wait TERM 5; then
      info "Forcing the rest to stop (SIGKILL)..."
      signal_and_wait KILL 3 || true
    fi
  fi
  if [[ -n "$(sim_pids)" ]]; then
    pgrep -u "$USER" -af "$SIM_PATTERN" | sed 's/^/  /' || true
    die "These processes did not stop. Check them with: ps -fp <PID>"
  fi
  record_event stop-sim ok
  info "Simulation stopped."
  next_step "./robot.sh trial baseline   (in a terminal inside the remote desktop)"
}

run_interruptible() {  # stdout-file stderr-file command...: Ctrl+C is handled at once
  # bash postpones a Ctrl+C trap until a foreground command finishes, and 'timeout'
  # moves itself out of the terminal's process group; 'wait' can be interrupted.
  # Output files are passed in, not redirected at the call: a redirection on the call
  # would also capture the Ctrl+C handler's messages.
  local out=$1 err=$2 status=0
  shift 2
  (exec "$@" >"$out" 2>"$err" 6>&- 7>&- 8>&- 9>&-) &
  CHILD_PID=$!
  wait "$CHILD_PID" || status=$?
  CHILD_PID=""
  return "$status"
}

stop_child() {
  if [[ -n "$CHILD_PID" ]] && kill -0 "$CHILD_PID" 2>/dev/null; then
    kill -TERM -- "-$CHILD_PID" 2>/dev/null || kill -TERM "$CHILD_PID" 2>/dev/null || true
    for _ in 1 2 3 4 5 6; do
      if ! kill -0 "$CHILD_PID" 2>/dev/null; then break; fi
      sleep 1
    done
    kill -KILL -- "-$CHILD_PID" 2>/dev/null || kill -KILL "$CHILD_PID" 2>/dev/null || true
  fi
  CHILD_PID=""
}

terminate() {  # pid seconds [group]: Ctrl+C, then SIGTERM, then SIGKILL; never waits forever
  local pid=$1 seconds=$2 target=$1 signal
  if [[ "${3:-}" == group ]]; then target="-$1"; fi
  for signal in INT TERM KILL; do
    kill -s "$signal" -- "$target" 2>/dev/null || true
    for _ in $(seq 1 "$seconds"); do
      if ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" 2>/dev/null || true
        return 0
      fi
      sleep 1
    done
  done
}

stop_simulation() {
  stop_child
  if [[ -n "$BAG_PID" ]] && kill -0 "$BAG_PID" 2>/dev/null; then terminate "$BAG_PID" 5; fi
  BAG_PID=""
  if [[ -n "$LAUNCH_PID" ]] && kill -0 "$LAUNCH_PID" 2>/dev/null; then
    info "Stopping Gazebo..."
    terminate "$LAUNCH_PID" 15 group
  fi
  LAUNCH_PID=""
}

cmd_trial() {
  local label=${1:-} seconds=${2:-$TRIAL_SECONDS} ws prefix out answer waited=0
  case "$label" in
    baseline) ws=$ROOT ;;
    candidate) ws=$CANDIDATE_WS ;;
    *) usage_error "trial needs 'baseline' or 'candidate'" ;;
  esac
  if [[ ! "$seconds" =~ ^[0-9]+$ ]] || ((seconds < 10 || seconds > 600)); then usage_error "seconds must be 10-600"; fi
  [[ -n "${DISPLAY:-}" ]] || die "No graphical display. Run this in a terminal INSIDE the remote desktop (REMOTE_DESKTOP_SETUP.md), not plain SSH."
  if [[ ! -f "$ws/install/setup.bash" ]]; then
    if [[ "$label" == baseline ]]; then die "The approved workspace is not built (guide section 2E)."; fi
    die "No candidate is built yet. $(waiting_hint './robot.sh build')"
  fi
  if [[ -n "$(sim_pids)" ]]; then
    pgrep -u "$USER" -af "$SIM_PATTERN" | sed 's/^/  /' >&2 || true
    die "A simulation is already running (listed above). Stop it first: ./robot.sh stop-sim"
  fi
  if generator_pid >/dev/null; then warn "A generator is running; the simulation will be slower and less representative."; fi
  acquire_lock simulation
  if [[ "$label" == baseline ]]; then acquire_lock approved; else acquire_lock candidate; fi
  source_ros "$ws"
  prefix=$(unlocked ros2 pkg prefix simple_robot)
  [[ "$prefix" == "$ws/"* ]] || die "simple_robot resolves to $prefix instead of $ws. Open a fresh terminal and retry."
  out="$ROOT/observations/$label-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$out"
  info "Starting Gazebo with the $label controller ($prefix)..."
  setsid ros2 launch simple_robot simulation.launch.py >"$out/launch.log" 2>&1 6>&- 7>&- 8>&- 9>&- &
  LAUNCH_PID=$!
  trap stop_simulation EXIT
  trap 'printf "\n"; info "Cancelling the trial (nothing is saved); stopping Gazebo..."; exit 130' INT TERM
  info "Waiting for lidar scans (up to ${SCAN_WAIT_SECONDS}s)..."
  until run_interruptible /dev/null /dev/null timeout -k 2 5 ros2 topic echo --once --qos-reliability best_effort /scan; do
    kill -0 "$LAUNCH_PID" 2>/dev/null || die "The simulation exited early. Log: $out/launch.log"
    waited=$((waited + 5))
    ((waited < SCAN_WAIT_SECONDS)) || die "No lidar scans after ${SCAN_WAIT_SECONDS}s; check rendering (REMOTE_DESKTOP_SETUP.md section 4). Log: $out/launch.log"
  done
  ros2 bag record -o "$out/bag" /cmd_vel /scan >"$out/bag.log" 2>&1 6>&- 7>&- 8>&- 9>&- &
  BAG_PID=$!
  info "Recording for ${seconds}s. Watch the robot in Gazebo for collisions (Ctrl+C cancels)."
  run_interruptible "$out/cmd_vel.csv" "$out/echo.log" timeout -k 5 "$seconds" ros2 topic echo --csv /cmd_vel || true
  stop_simulation
  trap - EXIT INT TERM
  if [[ ! -d "$out/bag" ]]; then warn "ROS bag not recorded (see $out/bag.log); metrics are unaffected."; fi
  python3 "$ROOT/trial_metrics.py" summarize "$out" --label "$label" --seconds "$seconds" \
    --header-sha "$(sha12 "$ws/$HEADER_REL")" --source "$ws" || warn "No velocity commands recorded; see $out/launch.log"
  if [[ -t 0 ]]; then
    read -r -p "Did the robot hit an obstacle during the trial? [y/N] " answer
    case "$answer" in
      y | Y | yes | YES) python3 "$ROOT/trial_metrics.py" set-collision "$out" yes ;;
      *) python3 "$ROOT/trial_metrics.py" set-collision "$out" no ;;
    esac
  fi
  record_event trial ok "label=$label" "dir=$out"
  info "Saved in ${out#"$ROOT"/} (cmd_vel.csv, metrics.json, bag/, launch.log)."
  if [[ "$label" == baseline ]]; then next_step "./robot.sh trial candidate"; else next_step "./robot.sh compare"; fi
}

compare_quietly() {
  python3 "$ROOT/trial_metrics.py" compare "$ROOT/observations" \
    --baseline-sha "$(sha12 "$ROOT/$HEADER_REL")" --candidate-sha "$(sha12 "$CANDIDATE_WS/$HEADER_REL")" "$@"
}

cmd_compare() {
  local code=0
  [[ -f "$CANDIDATE_WS/$HEADER_REL" ]] || die "No candidate is built yet. $(waiting_hint './robot.sh build')"
  compare_quietly || code=$?
  record_event compare ok "code=$code"
  case "$code" in
    0) next_step "Repeat trials in other obstacle layouts (guide section 10C), then: ./robot.sh adopt" ;;
    2) next_step "Record the missing trial named above (in the remote desktop terminal)" ;;
    *) next_step "./robot.sh generate   (try another candidate)" ;;
  esac
}

add_test_target() {  # stamp: add the adopted test to CMakeLists.txt where improve.py expects it
  python3 - "$ROOT/$CMAKE_REL" "$1" <<'EOF'
import sys
from pathlib import Path
path, stamp = Path(sys.argv[1]), sys.argv[2]
text = path.read_text(encoding="utf-8")
marker = "\nendif()\n\nament_package()"
if text.count(marker) != 1:
    sys.exit("CMakeLists.txt layout changed; cannot add the test target")
target = (f"\n  ament_add_gtest(test_adopted_{stamp} test/test_adopted_{stamp}.cpp)"
          f"\n  target_include_directories(test_adopted_{stamp} PRIVATE include)"
          f"\n  ament_target_dependencies(test_adopted_{stamp} sensor_msgs)")
path.write_text(text.replace(marker, target + marker), encoding="utf-8")
EOF
}

build_approved() {  # log-file
  (cd "$ROOT" && source_ros && unlocked colcon build --symlink-install --packages-select simple_robot &&
    source_ros "$ROOT" &&
    unlocked colcon test --packages-select simple_robot --event-handlers console_direct+ &&
    unlocked colcon test-result --verbose) >"$1" 2>&1
}

restore_adoption() {  # adoption-dir
  local dir=$1 stamp
  stamp=$(basename "$dir")
  cp "$dir/obstacle_avoidance.hpp" "$ROOT/$HEADER_REL"
  cp "$dir/CMakeLists.txt" "$ROOT/$CMAKE_REL"
  rm -f "$ROOT/src/simple_robot/test/test_adopted_$stamp.cpp"
  build_approved "$dir/rollback-build.log" || warn "Rebuild after restoring failed; see $dir/rollback-build.log"
  mv "$dir" "$dir.rolled-back"
}

cmd_adopt() {
  local force=0 attempt stamp dir answer
  if [[ "${1:-}" == "--force" ]]; then force=1; fi
  [[ -f "$STATE/built_candidate" ]] || die "No built candidate. Run: ./robot.sh build"
  attempt=$(<"$STATE/built_candidate")
  cmp -s "$attempt/$HEADER_REL" "$CANDIDATE_WS/$HEADER_REL" || die "$CANDIDATE_WS no longer holds the built candidate; run ./robot.sh build"
  if generator_pid >/dev/null; then die "A generator is running and reads the approved controller; wait for it first."; fi
  if ((!force)) && ! compare_quietly --quiet; then
    die "The trials do not show an improvement yet (./robot.sh compare). To adopt anyway: ./robot.sh adopt --force"
  fi
  [[ -t 0 ]] || die "adopt needs an interactive terminal for confirmation."
  acquire_lock approved
  acquire_lock candidate
  info "This replaces the approved controller with ${attempt#"$ROOT"/}."
  read -r -p "Type ADOPT to continue: " answer
  [[ "$answer" == "ADOPT" ]] || die "Cancelled; nothing changed."
  stamp=$(date +%Y%m%d%H%M%S)
  dir="$ROOT/adoptions/$stamp"
  mkdir -p "$dir"
  cp "$ROOT/$HEADER_REL" "$dir/obstacle_avoidance.hpp"
  cp "$ROOT/$CMAKE_REL" "$dir/CMakeLists.txt"
  printf '%s\n' "$attempt" >"$dir/source.txt"
  cp "$attempt/$HEADER_REL" "$ROOT/$HEADER_REL"
  cp "$attempt/$GENERATED_TEST_REL" "$ROOT/src/simple_robot/test/test_adopted_$stamp.cpp"
  add_test_target "$stamp"
  info "Rebuilding and testing the approved workspace..."
  if build_approved "$dir/build.log"; then
    record_event adopt ok "candidate=$attempt" "backup=$dir"
    info "Adopted. Backup and build log: ${dir#"$ROOT"/}. Undo with: ./robot.sh rollback"
    next_step "Copy the adopted files back to Windows (AUTOMATION.md, 'After adopting')"
  else
    warn "Build or tests failed; restoring the previous controller."
    restore_adoption "$dir"
    record_event adopt rolled-back "candidate=$attempt"
    die "Adoption undone. Log: $dir.rolled-back/build.log"
  fi
}

cmd_rollback() {
  local dir answer
  dir=$(find "$ROOT/adoptions" -mindepth 1 -maxdepth 1 -type d -regex '.*/[0-9]+' 2>/dev/null | sort | tail -n 1 || true)
  [[ -n "$dir" ]] || die "No adoption to undo."
  [[ -t 0 ]] || die "rollback needs an interactive terminal for confirmation."
  acquire_lock approved
  info "This restores the controller from before adoption $(basename "$dir") ($(cat "$dir/source.txt"))."
  read -r -p "Type ROLLBACK to continue: " answer
  [[ "$answer" == "ROLLBACK" ]] || die "Cancelled; nothing changed."
  restore_adoption "$dir"
  record_event rollback ok "adoption=$(basename "$dir")"
  info "Restored. Copy the restored files back to Windows (AUTOMATION.md, 'After adopting')."
}

cmd_history() {
  [[ -f "$STATE/history.jsonl" ]] || die "No history yet."
  python3 - "$STATE/history.jsonl" <<'EOF'
import json, sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()[-20:]
for line in lines:
    entry = json.loads(line)
    extra = ", ".join(f"{k}={v}" for k, v in entry.items() if k not in {"time", "user", "command", "outcome"})
    print(f"{entry['time']}  {entry['command']:<9} {entry['outcome']:<11} {extra}")
EOF
}

cmd_next() {
  local log attempt built=""
  if generator_pid >/dev/null; then next_step "./robot.sh status   (a generation is running)"; return 0; fi
  log=$(latest_log)
  if [[ -z "$log" ]]; then next_step "./robot.sh doctor, then ./robot.sh generate"; return 0; fi
  attempt=$(passed_attempt "$log")
  if [[ -z "$attempt" ]]; then next_step "./robot.sh result (why the last run failed), then ./robot.sh generate"; return 0; fi
  if [[ -f "$STATE/built_candidate" ]]; then built=$(<"$STATE/built_candidate"); fi
  if [[ "$built" != "$attempt" ]]; then next_step "./robot.sh review, then ./robot.sh build"; return 0; fi
  if ! has_trial baseline "$(sha12 "$ROOT/$HEADER_REL")"; then
    next_step "In a terminal INSIDE the remote desktop: ./robot.sh trial baseline"
  elif ! has_trial candidate "$(sha12 "$CANDIDATE_WS/$HEADER_REL")"; then
    next_step "In a terminal INSIDE the remote desktop: ./robot.sh trial candidate"
  else
    next_step "./robot.sh compare"
  fi
}

main() {
  COMMAND_LINE="$*"
  mkdir -p "$STATE"
  local command=${1:-next}
  if [[ $# -gt 0 ]]; then shift; fi
  case "$command" in
    next) cmd_next; echo "All commands: ./robot.sh help" ;;
    help | -h | --help) cmd_help ;;
    doctor) ensure_docker doctor "$@" || true; cmd_doctor ;;
    generate) ensure_docker generate "$@" || true; cmd_generate "$@" ;;
    status) cmd_status ;;
    stop) cmd_stop ;;
    stop-sim) cmd_stop_sim ;;
    result) cmd_result ;;
    review) cmd_review "$@" ;;
    build) cmd_build "$@" ;;
    trial) cmd_trial "$@" ;;
    compare) cmd_compare ;;
    adopt) cmd_adopt "$@" ;;
    rollback) cmd_rollback ;;
    history) cmd_history ;;
    *) usage_error "unknown command '$command'" ;;
  esac
}

main "$@"
