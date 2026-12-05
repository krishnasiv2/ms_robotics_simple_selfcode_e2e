import contextlib
import io
import json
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

    def test_retries_with_test_feedback_and_does_not_promote(self):
        baseline = (improve.ROOT / improve.HEADER).read_bytes()
        candidates = [
            {"header": "first", "test": "first test"},
            {"header": "second", "test": "second test"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            run_root = Path(directory)
            with mock.patch.object(improve, "ROOT", run_root), \
                 mock.patch("improve.generate", side_effect=candidates) as generate, \
                 mock.patch("improve.test_candidate", side_effect=[(False, "bad build"), (True, "ok")]), \
                 mock.patch("sys.argv", ["improve.py", "--model", "local", "--goal", "avoid", "--attempts", "2"]), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                # The workflow reads the baseline source from its project root.
                import shutil
                shutil.copytree(Path(__file__).resolve().parents[1] / "src", run_root / "src")
                self.assertEqual(improve.main(), 0)
                self.assertEqual(generate.call_args_list[1].args[2], "first")
                self.assertEqual(generate.call_args_list[1].args[4], "bad build")
                self.assertEqual((run_root / improve.HEADER).read_bytes(), baseline)
                logs = list((run_root / "runs").glob("*/attempt-*/test.log"))
                self.assertEqual(len(logs), 2)


if __name__ == "__main__":
    unittest.main()
