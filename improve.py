#!/usr/bin/env python3
"""Stage locally generated controller candidates; never promote them automatically."""

import argparse
import ipaddress
import json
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


def generate(model, goal, header, baseline_test, feedback, ollama_url=DEFAULT_OLLAMA_URL):
    prompt = f"""You are improving a simulation-only ROS 2 C++ obstacle avoider.
Goal: {goal}
Return a JSON object with exactly two string fields: "header" and "test".
"header" is the entire replacement header implementing the existing
simple_robot::Motion and choose_motion(const sensor_msgs::msg::LaserScan&) API.
"test" is an additional complete Google Test C++ source file including
"simple_robot/obstacle_avoidance.hpp". Add meaningful edge-case tests.
Keep the existing baseline tests passing. Stop on missing or unusable readings.
Do not use file, network, process, or shell operations. Do not output markdown.

Current header:
{header}

Existing baseline test:
{baseline_test}

Previous build/test feedback (empty on first attempt):
{feedback}
"""
    body = json.dumps({
        "model": model, "prompt": prompt, "stream": False, "format": "json"
    }).encode("utf-8")
    request = urllib.request.Request(
        validate_ollama_url(ollama_url) + "/api/generate", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=600) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Model response exceeds the 1 MB limit")
    response_json = json.loads(raw)
    if not isinstance(response_json, dict) or not isinstance(response_json.get("response"), str):
        raise ValueError("Ollama response must contain a text 'response' field")
    candidate = json.loads(response_json["response"])
    if not isinstance(candidate, dict) or set(candidate) != {"header", "test"}:
        raise ValueError("Model must return exactly 'header' and 'test'")
    if any(not isinstance(candidate[key], str) or not candidate[key].strip()
           for key in ("header", "test")):
        raise ValueError("Generated header and test must be nonempty strings")
    return candidate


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
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g", "--workdir", "/tmp",
        "--mount", f"type=bind,src={attempt.resolve()},dst=/input,readonly",
        "--env", "HOME=/tmp", IMAGE, "bash", "-c", script,
    ]
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=TEST_TIMEOUT, check=False,
        )
        if result.returncode == 125:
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
    args = parser.parse_args()
    if not 1 <= args.attempts <= 5:
        parser.error("--attempts must be between 1 and 5")
    try:
        ollama_url = validate_ollama_url(args.ollama_url)
    except ValueError as error:
        parser.error(str(error))

    run = ROOT / "runs" / uuid.uuid4().hex
    run.mkdir(parents=True)
    header = (ROOT / HEADER).read_text(encoding="utf-8")
    baseline = (ROOT / "src/simple_robot/test/test_obstacle_avoidance.cpp").read_text(
        encoding="utf-8")
    feedback = ""
    for number in range(1, args.attempts + 1):
        print(f"Generating attempt {number}/{args.attempts} in {run}", flush=True)
        candidate = generate(args.model, args.goal, header, baseline, feedback, ollama_url)
        attempt = run / f"attempt-{number}"
        attempt.mkdir()
        stage_candidate(attempt, candidate)
        passed, log = test_candidate(attempt)
        (attempt / "test.log").write_text(log, encoding="utf-8")
        if passed:
            print(f"Build and tests passed: {attempt}")
            print("Candidate is NOT approved or installed. Review it and test in Gazebo.")
            return 0
        print(f"Attempt {number} failed; see {attempt / 'test.log'}", file=sys.stderr)
        header = candidate["header"]
        feedback = log[-16000:]
    print("No candidate passed; approved source was not changed.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError,
            urllib.error.URLError, subprocess.SubprocessError) as error:
        print(f"Improvement failed: {error}", file=sys.stderr)
        sys.exit(1)
