import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import improve


class ModelResponseTests(unittest.TestCase):
    def test_reads_json_candidate_from_local_model(self):
        response = json.dumps({
            "response": json.dumps({"header": "header", "test": "test"})
        }).encode()
        with mock.patch("improve.urllib.request.build_opener") as build_opener:
            open_url = build_opener.return_value.open
            open_url.return_value.__enter__.return_value.read.return_value = response
            result = improve.generate("model", "goal", "old", "baseline", "")
        self.assertEqual(result, {"header": "header", "test": "test"})
        self.assertEqual(open_url.call_args.args[0].full_url, "http://127.0.0.1:11434/api/generate")

    def test_allows_private_robot_or_edge_model_host(self):
        response = json.dumps({
            "response": json.dumps({"header": "header", "test": "test"})
        }).encode()
        with mock.patch("improve.urllib.request.build_opener") as build_opener:
            open_url = build_opener.return_value.open
            open_url.return_value.__enter__.return_value.read.return_value = response
            improve.generate("model", "goal", "old", "baseline", "", "http://192.168.1.20:11434/")
        self.assertEqual(open_url.call_args.args[0].full_url, "http://192.168.1.20:11434/api/generate")

    def test_rejects_public_or_ambiguous_model_hosts(self):
        for url in ("http://8.8.8.8:11434", "http://robot.example:11434",
                    "http://user:pass@127.0.0.1:11434", "http://127.0.0.1:11434/api"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                improve.validate_ollama_url(url)

    def test_rejects_non_text_ollama_response(self):
        response = json.dumps({"response": {"header": "header", "test": "test"}}).encode()
        with mock.patch("improve.urllib.request.build_opener") as build_opener:
            build_opener.return_value.open.return_value.__enter__.return_value.read.return_value = response
            with self.assertRaises(ValueError):
                improve.generate("model", "goal", "old", "baseline", "")

    def test_rejects_missing_generated_test(self):
        response = json.dumps({"response": json.dumps({"header": "header"})}).encode()
        with mock.patch("improve.urllib.request.build_opener") as build_opener:
            build_opener.return_value.open.return_value.__enter__.return_value.read.return_value = response
            with self.assertRaises(ValueError):
                improve.generate("model", "goal", "old", "baseline", "")


class CandidateTests(unittest.TestCase):
    def test_container_start_failure_is_not_treated_as_code_feedback(self):
        failed = mock.Mock(returncode=125, stdout="daemon unavailable")
        with mock.patch("improve.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "daemon unavailable"):
                improve.test_candidate(Path("."))

    def test_stages_generated_files_without_changing_original(self):
        before = (improve.ROOT / improve.HEADER).read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            attempt = Path(directory)
            improve.stage_candidate(attempt, {"header": "new header", "test": "new test"})
            self.assertEqual((attempt / improve.HEADER).read_text(), "new header")
            self.assertEqual((attempt / improve.GENERATED_TEST).read_text(), "new test")
            cmake = (attempt / "src/simple_robot/CMakeLists.txt").read_text()
            self.assertIn("ament_add_gtest(test_generated test/test_generated.cpp)", cmake)
        self.assertEqual((improve.ROOT / improve.HEADER).read_bytes(), before)

    def test_retries_from_approved_header_with_failure_feedback(self):
        baseline = (improve.ROOT / improve.HEADER).read_bytes()
        header = "enum class Motion { stop };\ninline Motion choose_motion(int) { return Motion::stop; }\n"
        test = '#include "simple_robot/obstacle_avoidance.hpp"\nTEST(A, B) {}\n'
        candidates = [{"header": "// first\n" + header, "test": test},
                      {"header": header, "test": test}]
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.check_docker"), \
                 mock.patch("improve.generate", side_effect=candidates) as generate, \
                 mock.patch("improve.test_candidate", side_effect=[(False, "bad build"), (True, "ok")]), \
                 mock.patch("sys.argv", ["improve.py", "--model", "local", "--goal", "avoid", "--attempts", "2"]), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                # The workflow reads the baseline source from its project root.
                shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
                self.assertEqual(improve.main(), 0)
                second = generate.call_args_list[1].args
                self.assertEqual(second[2], (run_root / improve.HEADER).read_text(encoding="utf-8"))
                self.assertIn("// first", second[4])
                self.assertIn("bad build", second[4])
                self.assertEqual((run_root / improve.HEADER).read_bytes(), baseline)
                logs = list((run_root / "runs").glob("*/attempt-*/test.log"))
                self.assertEqual(len(logs), 2)

    def test_unusable_model_reply_is_a_failed_attempt_and_retried(self):
        header = "enum class Motion { stop };\ninline Motion choose_motion(int) { return Motion::stop; }\n"
        test = '#include "simple_robot/obstacle_avoidance.hpp"\nTEST(A, B) {}\n'
        replies = [improve.UnusableReplyError("Generated header and test must be nonempty strings"),
                   {"header": header, "test": test}]
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.check_docker"), \
                 mock.patch("improve.generate", side_effect=replies) as generate, \
                 mock.patch("improve.test_candidate", return_value=(True, "ok")), \
                 mock.patch("sys.argv", ["improve.py", "--model", "local", "--goal", "avoid", "--attempts", "2"]), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
                self.assertEqual(improve.main(), 0)
                self.assertIn("nonempty strings", generate.call_args_list[1].args[4])
                log = next((run_root / "runs").glob("*/attempt-1/test.log")).read_text()
                self.assertTrue(log.startswith("Rejected before build"))

    def test_unchanged_header_is_rejected_and_retried_with_feedback(self):
        test = '#include "simple_robot/obstacle_avoidance.hpp"\nTEST(A, B) {}\n'
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
            approved = (run_root / improve.HEADER).read_text(encoding="utf-8")
            changed = approved.replace("0.65", "0.7")
            replies = [{"header": "// copy\n" + approved, "test": test},
                       {"header": changed, "test": test}]
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.check_docker"), \
                 mock.patch("improve.generate", side_effect=replies) as generate, \
                 mock.patch("improve.test_candidate", return_value=(True, "ok")) as test_candidate, \
                 mock.patch("sys.argv", ["improve.py", "--model", "local", "--goal", "avoid", "--attempts", "2"]), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(improve.main(), 0)
                self.assertEqual(test_candidate.call_count, 1)
                self.assertIn("header is unchanged", generate.call_args_list[1].args[4])

    def test_fallback_with_no_model_attempts_builds_marked_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
            approved = (run_root / improve.HEADER).read_text(encoding="utf-8")
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.check_docker"), \
                 mock.patch("improve.generate") as generate, \
                 mock.patch("improve.test_candidate", return_value=(True, "ok")) as test_candidate, \
                 mock.patch("sys.argv", ["improve.py", "--model", "m", "--goal", "g",
                                         "--attempts", "0", "--fallback"]), \
                 contextlib.redirect_stdout(io.StringIO()) as out, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(improve.main(), 0)
            generate.assert_not_called()
            attempt = test_candidate.call_args.args[0]
            self.assertTrue((attempt / "FALLBACK").is_file())
            self.assertIn(f"Build and tests passed: {attempt}", out.getvalue())
            candidate = {"header": (attempt / improve.HEADER).read_text(encoding="utf-8"),
                         "test": (attempt / improve.GENERATED_TEST).read_text(encoding="utf-8")}
            self.assertIn("symmetric_margin", candidate["header"])
            self.assertEqual(improve.check_candidate(candidate, approved), [])

    def test_zero_attempts_needs_fallback(self):
        with mock.patch("sys.argv", ["improve.py", "--model", "m", "--goal", "g", "--attempts", "0"]), \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            improve.main()

    def test_rejects_mixed_up_candidate_without_building(self):
        mixed_up = {"header": '#include "simple_robot/obstacle_avoidance.hpp"\nTEST(A, B) {}\n',
                    "test": '#include "simple_robot/obstacle_avoidance.hpp"\nTEST(A, B) {}\n'}
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.check_docker"), \
                 mock.patch("improve.generate", return_value=mixed_up), \
                 mock.patch("improve.test_candidate") as test_candidate, \
                 mock.patch("sys.argv", ["improve.py", "--model", "local", "--goal", "avoid", "--attempts", "1"]), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
                self.assertEqual(improve.main(), 1)
                test_candidate.assert_not_called()
                log = next((run_root / "runs").glob("*/attempt-1/test.log")).read_text()
                self.assertIn("Rejected before build", log)
                self.assertIn("must not contain tests", log)

    def test_docker_permission_error_in_container_run_is_not_code_feedback(self):
        failed = mock.Mock(returncode=1, stdout="permission denied while trying to connect "
                                                "to the docker API at unix:///var/run/docker.sock")
        with mock.patch("improve.subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, "permission denied"):
                improve.test_candidate(Path("."))


class PreflightTests(unittest.TestCase):
    def test_docker_permission_error_stops_before_calling_model(self):
        denied = mock.Mock(returncode=1, stderr="permission denied while trying to connect "
                                                "to the docker API at unix:///var/run/docker.sock")
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(improve, "ROOT", Path(directory)), \
             mock.patch("improve.subprocess.run", return_value=denied), \
             mock.patch("improve.generate") as generate, \
             mock.patch("sys.argv", ["improve.py", "--model", "m", "--goal", "g"]):
            with self.assertRaisesRegex(RuntimeError, "newgrp docker"):
                improve.main()
            generate.assert_not_called()
            self.assertFalse((Path(directory) / "runs").exists())

    def test_missing_image_suggests_build(self):
        missing = mock.Mock(returncode=1, stderr="Error: No such image: simple-robot-test:jazzy")
        with mock.patch("improve.subprocess.run", return_value=missing):
            with self.assertRaisesRegex(RuntimeError, "docker build -f Dockerfile.test"):
                improve.check_docker()

    def test_stopped_daemon_suggests_starting_docker(self):
        stopped = mock.Mock(returncode=1, stderr="Cannot connect to the Docker daemon at "
                                                 "unix:///var/run/docker.sock")
        with mock.patch("improve.subprocess.run", return_value=stopped):
            with self.assertRaisesRegex(RuntimeError, "systemctl start docker"):
                improve.check_docker()


class FenceTests(unittest.TestCase):
    APPROVED = (improve.ROOT / improve.HEADER).read_text(encoding="utf-8")

    def test_reads_header_and_test_from_code_blocks(self):
        reply = ("Here you go:\n```cpp\n" + self.APPROVED.replace("0.65", "0.7")
                 + "```\n\n```cpp\n#include \"simple_robot/obstacle_avoidance.hpp\"\n"
                 "TEST(A, B) {}\n```\n")
        result = improve.complete_candidate(improve.parse_reply(reply), self.APPROVED)
        self.assertIn("0.7", result["header"])
        self.assertNotIn("TEST(", result["header"])
        self.assertIn("TEST(A, B)", result["test"])
        self.assertEqual(improve.check_candidate(result), [])

    def test_completes_bare_function_and_test_without_includes(self):
        function = ("#include <cmath>\ninline Motion choose_motion("
                    "const sensor_msgs::msg::LaserScan & scan)\n{\n  return Motion::stop;\n}\n")
        reply = f"```cpp\n{function}```\n```cpp\nTEST(A, B) {{}}\n```"
        result = improve.complete_candidate(improve.parse_reply(reply), self.APPROVED)
        self.assertIn("#ifndef SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_", result["header"])
        self.assertIn("return Motion::stop;", result["header"])
        self.assertEqual(result["header"].count("choose_motion("), 1)
        self.assertEqual(improve.check_candidate(result), [])

    def test_reply_without_test_block_is_unusable(self):
        with self.assertRaises(improve.UnusableReplyError):
            improve.parse_reply("```cpp\ninline Motion choose_motion() {}\n```")

    def test_strips_fence_around_whole_file(self):
        self.assertEqual(improve.strip_code_fences("```cpp\nint x;\n```"), "int x;")
        self.assertEqual(improve.strip_code_fences("\n```\nint x;\n```\n"), "int x;")

    def test_leaves_unfenced_code_unchanged(self):
        self.assertEqual(improve.strip_code_fences("int x;\n"), "int x;\n")

    def test_generate_returns_unfenced_code(self):
        response = json.dumps({"response": json.dumps(
            {"header": "```cpp\nheader\n```", "test": "```\ntest\n```"})}).encode()
        with mock.patch("improve.urllib.request.build_opener") as build_opener:
            open_url = build_opener.return_value.open
            open_url.return_value.__enter__.return_value.read.return_value = response
            result = improve.generate("model", "goal", "old", "baseline", "", model_timeout=1200)
        self.assertEqual(result, {"header": "header", "test": "test"})
        self.assertEqual(open_url.call_args.kwargs["timeout"], 1200)


if __name__ == "__main__":
    unittest.main()
