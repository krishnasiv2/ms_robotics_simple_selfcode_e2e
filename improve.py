#!/usr/bin/env python3
"""Stage locally generated controller candidates; never promote them automatically."""

import argparse
import ipaddress
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HEADER = Path("src/simple_robot/include/simple_robot/obstacle_avoidance.hpp")
GENERATED_TEST = Path("src/simple_robot/test/test_generated.cpp")
IMAGE = "simple-robot-test:jazzy"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
MAX_RESPONSE = 1_000_000
TEST_TIMEOUT = 300
DEFAULT_MODEL_TIMEOUT = 600
FEEDBACK_LIMIT = 8000
DOCKER_ACCESS_ERRORS = (
    "permission denied while trying to connect to the docker",
    "cannot connect to the docker daemon",
)
FENCED = re.compile(r"\A```[\w+-]*[ \t]*\r?\n(.*?)\r?\n?```\s*\Z", re.DOTALL)
# A reply cut off by the length limit may lack the final closing fence.
CODE_BLOCK = re.compile(r"```[\w+-]*[ \t]*\r?\n(.*?)(?:```|\Z)", re.DOTALL)
TEST_MACRO = re.compile(r"\bTEST(_F)?\s*\(")
TEST_PREAMBLE = """#include <cmath>
#include <limits>

#include <gtest/gtest.h>
#include <sensor_msgs/msg/laser_scan.hpp>

#include "simple_robot/obstacle_avoidance.hpp"

using simple_robot::choose_motion;
using simple_robot::Motion;

"""
# Proof-of-concept fallback when a small model cannot produce a passing change:
# commit to turning left when obstacles are nearly symmetric instead of flipping sides.
FALLBACK_OLD = """  if (std::min(left, right) < stop_distance) {
    return left >= right ? Motion::turn_left : Motion::turn_right;
  }
"""
FALLBACK_NEW = """  if (std::min(left, right) < stop_distance) {
    // Nearly symmetric obstacles: always turn left instead of flipping with sensor noise.
    constexpr double symmetric_margin = 0.15;
    if (std::abs(left - right) < symmetric_margin) {
      return Motion::turn_left;
    }
    return left >= right ? Motion::turn_left : Motion::turn_right;
  }
"""
FALLBACK_TEST = TEST_PREAMBLE + """namespace
{
sensor_msgs::msg::LaserScan scan_with(float right, float left)
{
  sensor_msgs::msg::LaserScan scan;
  scan.angle_min = -0.5;
  scan.angle_increment = 0.5;
  scan.range_min = 0.05;
  scan.range_max = 8.0;
  scan.ranges = {right, left, left};
  return scan;
}
}  // namespace

TEST(FallbackSymmetric, NearlySymmetricObstaclesAlwaysTurnLeft)
{
  EXPECT_EQ(choose_motion(scan_with(0.50f, 0.55f)), Motion::turn_left);
  EXPECT_EQ(choose_motion(scan_with(0.55f, 0.50f)), Motion::turn_left);
}

TEST(FallbackSymmetric, ClearlyAsymmetricObstaclesTurnTowardOpenSide)
{
  EXPECT_EQ(choose_motion(scan_with(2.0f, 0.3f)), Motion::turn_right);
  EXPECT_EQ(choose_motion(scan_with(0.3f, 2.0f)), Motion::turn_left);
}

TEST(FallbackSymmetric, StillStopsOnMissingReadings)
{
  const float invalid = std::numeric_limits<float>::quiet_NaN();
  EXPECT_EQ(choose_motion(scan_with(invalid, 0.5f)), Motion::stop);
  EXPECT_EQ(choose_motion(scan_with(0.5f, invalid)), Motion::stop);
}
"""


class UnusableReplyError(ValueError):
    """The model answered, but not with a usable header and test; worth another attempt."""


def validate_ollama_url(value):
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Ollama URL must be an http(s) URL with a host")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Ollama URL must not include credentials, a query, or a fragment")
    if parsed.path not in {"", "/"}:
        raise ValueError("Ollama URL must not include a path")
    try:
        parsed.port
    except ValueError as error:
        raise ValueError("Ollama URL has an invalid port") from error
    if parsed.hostname != "localhost":
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError as error:
            raise ValueError("Use localhost or a private/loopback IP address for Ollama") from error
        if not (address.is_loopback or address.is_private or address.is_link_local):
            raise ValueError("Ollama must be on localhost or a private network")
    return value.rstrip("/")


def generate(model, goal, header, baseline_test, feedback, ollama_url=DEFAULT_OLLAMA_URL,
             model_timeout=DEFAULT_MODEL_TIMEOUT):
    # Small local models write plain code blocks far more reliably than C++ escaped in JSON.
    prompt = f"""You are improving a simulation-only ROS 2 C++ obstacle avoider.
Goal: {goal}

Reply with exactly two Markdown C++ code blocks and nothing else.

Block 1: the complete new header. Start from the current header below and change
the logic of choose_motion to implement the goal; returning the header unchanged is
rejected. Keep the include guard, the includes,
namespace simple_robot, enum class Motion {{ stop, forward, turn_left, turn_right }},
and the signature: inline Motion choose_motion(const sensor_msgs::msg::LaserScan & scan)
Still return Motion::stop when either side has no usable readings. No tests in block 1.

Block 2: a new Google Test file with 2 to 4 NEW TEST cases for the goal; do not just
copy the baseline tests. It must
#include "simple_robot/obstacle_avoidance.hpp" and may copy the scan_with helper
from the baseline test. Do not use file, network, process, thread, or shell operations.

Current header:
```cpp
{header}
```

Baseline test (must keep passing):
```cpp
{baseline_test}
```

Previous attempt feedback (empty on the first attempt):
{feedback}
"""
    body = json.dumps({
        "model": model, "prompt": prompt, "stream": False,
        "options": {"num_ctx": 8192, "num_predict": 3072, "temperature": 0.2},
    }).encode("utf-8")
    request = urllib.request.Request(
        validate_ollama_url(ollama_url) + "/api/generate", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=model_timeout) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Model response exceeds the 1 MB limit")
    response_json = json.loads(raw)
    if not isinstance(response_json, dict) or not isinstance(response_json.get("response"), str):
        raise ValueError("Ollama response must contain a text 'response' field")
    return complete_candidate(parse_reply(response_json["response"]), header)


def parse_reply(text):
    """Read the header and test from two code blocks, or from a JSON object."""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        if not {"header", "test"} <= set(parsed):
            raise UnusableReplyError("Model must return both 'header' and 'test'")
        candidate = {key: parsed[key] for key in ("header", "test")}
    else:
        blocks = [block for block in CODE_BLOCK.findall(text) if block.strip()]
        tests = [block for block in blocks if TEST_MACRO.search(block)]
        headers = sorted((block for block in blocks if not TEST_MACRO.search(block)),
                         key=lambda block: "choose_motion" not in block)
        if not headers or not tests:
            raise UnusableReplyError(
                "Reply must contain two C++ code blocks: the header, then a test file "
                "with TEST cases")
        candidate = {"header": headers[0], "test": tests[0]}
    if any(not isinstance(candidate[key], str) or not candidate[key].strip()
           for key in ("header", "test")):
        raise UnusableReplyError("Generated header and test must be nonempty strings")
    return {key: strip_code_fences(candidate[key]) for key in ("header", "test")}


def complete_candidate(candidate, approved_header):
    """Add boilerplate a small model often leaves out; the logic stays the model's."""
    header, test = candidate["header"], candidate["test"]
    start = approved_header.find("inline Motion choose_motion")
    end = approved_header.find("}  // namespace simple_robot")
    if (start >= 0 and end > start and re.search(r"\bchoose_motion\s*\(", header)
            and not re.search(r"\benum\s+class\s+Motion\b", header)
            and "namespace simple_robot" not in header):
        function = "\n".join(
            line for line in header.strip().splitlines()
            if not line.lstrip().startswith("#include"))
        header = approved_header[:start] + function.strip() + "\n\n" + approved_header[end:]
    if TEST_MACRO.search(test) and "simple_robot/obstacle_avoidance.hpp" not in test:
        test = TEST_PREAMBLE + test.lstrip()
    return {"header": header, "test": test}


def strip_code_fences(text):
    """Remove a Markdown fence wrapping the whole file, which small models often add."""
    match = FENCED.match(text.strip())
    return match.group(1) if match else text


def code_only(text):
    """Source without // comments or whitespace, to spot copies that only reformat."""
    return re.sub(r"\s+", "", re.sub(r"//.*", "", text))


def check_candidate(candidate, approved_header=None):
    """Return reasons a candidate cannot compile or is mixed up, without building it."""
    header, test = candidate["header"], candidate["test"]
    problems = []
    if approved_header is not None and code_only(header) == code_only(approved_header):
        problems.append("The header is unchanged; change the logic of choose_motion to "
                        "implement the goal.")
    if "```" in header or "```" in test:
        problems.append("Remove all Markdown ``` fences; return raw C++ only.")
    if not re.search(r"\benum\s+class\s+Motion\b", header):
        problems.append("The header must define enum class Motion.")
    if not re.search(r"\bchoose_motion\s*\(", header):
        problems.append("The header must define choose_motion().")
    if re.search(r"\bTEST(_F)?\s*\(", header):
        problems.append("The header must not contain tests; put tests in the test file.")
    if "simple_robot/obstacle_avoidance.hpp" in header:
        problems.append("The header must not include itself.")
    if not re.search(r"\bTEST(_F)?\s*\(", test):
        problems.append("The test file must contain at least one TEST.")
    if "simple_robot/obstacle_avoidance.hpp" not in test:
        problems.append('The test file must #include "simple_robot/obstacle_avoidance.hpp".')
    return problems


def check_docker():
    """Fail before calling the model if Docker or the test image is unusable."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, text=True,
            errors="replace", timeout=60, check=False)
    except FileNotFoundError as error:
        raise RuntimeError("Docker is not installed or not on PATH.") from error
    if result.returncode == 0:
        return
    message = result.stderr.strip()
    lowered = message.lower()
    if "permission denied" in lowered:
        hint = ("This terminal cannot use Docker. Run 'newgrp docker' in this terminal, "
                "or log out of SSH and reconnect, then retry.")
    elif "cannot connect to the docker daemon" in lowered or "error during connect" in lowered:
        hint = "Docker is not running. Start it with: sudo systemctl start docker"
    else:
        hint = f"Build the test image first: docker build -f Dockerfile.test -t {IMAGE} ."
    raise RuntimeError(f"Docker check failed: {message}\n{hint}")


def stage_candidate(attempt, candidate):
    shutil.copytree(ROOT / "src", attempt / "src")
    (attempt / HEADER).write_text(candidate["header"], encoding="utf-8")
    (attempt / GENERATED_TEST).write_text(candidate["test"], encoding="utf-8")
    cmake = attempt / "src/simple_robot/CMakeLists.txt"
    original = cmake.read_text(encoding="utf-8")
    marker = "\nendif()\n\nament_package()"
    if original.count(marker) != 1:
        raise ValueError("Cannot locate the test block in CMakeLists.txt")
    generated_target = """
  ament_add_gtest(test_generated test/test_generated.cpp)
  target_include_directories(test_generated PRIVATE include)
  ament_target_dependencies(test_generated sensor_msgs)"""
    cmake.write_text(original.replace(marker, generated_target + marker), encoding="utf-8")


def test_candidate(attempt):
    name = "robot-candidate-" + uuid.uuid4().hex
    script = (
        "set -e; mkdir /tmp/work; cp -R /input/src /tmp/work/src; "
        ". /opt/ros/jazzy/setup.sh; cd /tmp/work; "
        "colcon build --packages-select simple_robot; "
        "colcon test --packages-select simple_robot --event-handlers console_direct+; "
        "colcon test-result --verbose; "
        """python3 -c 'import glob, sys, xml.etree.ElementTree as ET; """
        """files = glob.glob("build/simple_robot/test_results/**/test_generated*.xml", recursive=True); """
        """sys.exit(0 if files and sum(int(ET.parse(f).getroot().get("tests", "0")) """
        """for f in files) > 0 else "Generated suite ran no tests")'"""
    )
    command = [
        "docker", "run", "--rm", "--name", name,
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "256",
        "--memory", "2g", "--cpus", "2", "--user", "65534:65534",
        # Docker mounts --tmpfs noexec by default; the built test binaries must run from /tmp.
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=1g", "--workdir", "/tmp",
        "--mount", f"type=bind,src={attempt.resolve()},dst=/input,readonly",
        "--env", "HOME=/tmp", IMAGE, "bash", "-c", script,
    ]
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=TEST_TIMEOUT, check=False,
        )
        if result.returncode == 125 or (
                result.returncode != 0
                and any(text in result.stdout.lower() for text in DOCKER_ACCESS_ERRORS)):
            raise RuntimeError("Docker failed to start the test container:\n" + result.stdout)
        return result.returncode == 0, result.stdout
    except subprocess.TimeoutExpired as exc:
        cleanup = subprocess.run(
            ["docker", "rm", "-f", name], capture_output=True, text=True, check=False)
        if cleanup.returncode != 0:
            raise RuntimeError(
                f"Test timed out and container {name} could not be removed: {cleanup.stderr}")
        output = exc.stdout or b""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return False, output + "\nContainer test timed out.\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Name of an installed local Ollama model")
    parser.add_argument("--goal", required=True, help="Specific obstacle-avoidance improvement")
    parser.add_argument(
        "--ollama-url", default=DEFAULT_OLLAMA_URL,
        help="Ollama base URL on localhost or a private robot/edge network")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument(
        "--model-timeout", type=int, default=DEFAULT_MODEL_TIMEOUT,
        help="Seconds to wait for each model reply (60-3600); raise it on CPU-only machines")
    parser.add_argument(
        "--fallback", action="store_true",
        help="Proof of concept: if no model attempt passes, build and test a built-in "
             "candidate (not model-generated). With --attempts 0 the model is skipped")
    args = parser.parse_args()
    if not (0 if args.fallback else 1) <= args.attempts <= 5:
        parser.error("--attempts must be between 1 and 5 (0 is allowed with --fallback)")
    if not 60 <= args.model_timeout <= 3600:
        parser.error("--model-timeout must be between 60 and 3600 seconds")
    try:
        ollama_url = validate_ollama_url(args.ollama_url)
    except ValueError as error:
        parser.error(str(error))

    check_docker()
    run = ROOT / "runs" / uuid.uuid4().hex
    run.mkdir(parents=True)
    # Every attempt starts from the approved header; failed code goes only into feedback.
    header = (ROOT / HEADER).read_text(encoding="utf-8")
    baseline = (ROOT / "src/simple_robot/test/test_obstacle_avoidance.cpp").read_text(
        encoding="utf-8")
    feedback = ""
    for number in range(1, args.attempts + 1):
        print(f"Generating attempt {number}/{args.attempts} in {run}", flush=True)
        attempt = run / f"attempt-{number}"
        try:
            candidate = generate(args.model, args.goal, header, baseline, feedback, ollama_url,
                                 args.model_timeout)
        except UnusableReplyError as error:
            attempt.mkdir()
            (attempt / "test.log").write_text(
                f"Rejected before build:\n- Unusable model reply: {error}\n", encoding="utf-8")
            print(f"Attempt {number} failed: unusable model reply ({error})", file=sys.stderr)
            feedback = (
                f"Your previous reply was unusable: {error}.\n"
                "Reply with two C++ code blocks: first the complete header with "
                "choose_motion, then a Google Test file with TEST cases.")
            continue
        attempt.mkdir()
        stage_candidate(attempt, candidate)
        problems = check_candidate(candidate, header)
        if problems:
            log = "Rejected before build:\n" + "\n".join(f"- {p}" for p in problems) + "\n"
            passed = False
        else:
            print(f"Building and testing attempt {number} in Docker", flush=True)
            passed, log = test_candidate(attempt)
        (attempt / "test.log").write_text(log, encoding="utf-8")
        if passed:
            print(f"Build and tests passed: {attempt}")
            print("Candidate is NOT approved or installed. Review it and test in Gazebo.")
            return 0
        print(f"Attempt {number} failed; see {attempt / 'test.log'}", file=sys.stderr)
        feedback = (
            "Your previous header was rejected:\n"
            + candidate["header"][:FEEDBACK_LIMIT]
            + "\n\nReason (build/test output):\n" + log[-FEEDBACK_LIMIT:])
    if args.fallback:
        return run_fallback(run, header)
    print("No candidate passed; approved source was not changed.", file=sys.stderr)
    return 1


def fallback_candidate(approved_header):
    if FALLBACK_OLD not in approved_header:
        raise RuntimeError("The built-in fallback no longer applies: the approved controller "
                           "was already changed (for example, the fallback was adopted).")
    return {"header": approved_header.replace(FALLBACK_OLD, FALLBACK_NEW, 1),
            "test": FALLBACK_TEST}


def run_fallback(run, approved_header):
    """Build and test the built-in candidate so the rest of the loop can be exercised."""
    print(f"Using the built-in fallback candidate (not model-generated) in {run}", flush=True)
    attempt = run / "attempt-fallback"
    attempt.mkdir()
    stage_candidate(attempt, fallback_candidate(approved_header))
    (attempt / "FALLBACK").write_text(
        "Built-in fallback candidate from improve.py --fallback; not written by the model.\n",
        encoding="utf-8")
    print("Building and testing the fallback candidate in Docker", flush=True)
    passed, log = test_candidate(attempt)
    (attempt / "test.log").write_text(log, encoding="utf-8")
    if passed:
        print(f"Build and tests passed: {attempt}")
        print("This is the built-in FALLBACK, not model-generated. It is NOT approved or "
              "installed. Review it and test in Gazebo.")
        return 0
    print(f"Fallback failed; see {attempt / 'test.log'}", file=sys.stderr)
    print("No candidate passed; approved source was not changed.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError,
            urllib.error.URLError, subprocess.SubprocessError) as error:
        print(f"Improvement failed: {error}", file=sys.stderr)
        sys.exit(1)
