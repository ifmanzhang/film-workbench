import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.run_regression import SAFE_SUITES, final_status, run, summarize


class RegressionRunnerTests(unittest.TestCase):
    def test_reports_exclude_paths_details_and_tool_configuration(self):
        with tempfile.TemporaryDirectory(prefix="film_report_unit_") as directory:
            report = Path(directory) / "report.json"
            report.write_text(json.dumps({"tools": {"secret": "private-token"}, "results": [
                {"name": "case.test", "status": "passed", "seconds": 1, "detail": "private-path"}]}))
            summary = summarize("processing", report, 0)
            self.assertEqual(summary["counts"], {"passed": 1, "failed": 0, "unavailable": 0})
            self.assertNotIn("private", json.dumps(summary))

    def test_missing_invalid_or_interrupted_report_is_not_a_pass(self):
        with tempfile.TemporaryDirectory(prefix="film_report_unit_") as directory:
            report = Path(directory) / "report.json"
            self.assertEqual(summarize("processing", report, 0)["counts"]["failed"], 1)
            report.write_text('{"results":[]}')
            self.assertEqual(summarize("processing", report, 0)["counts"]["failed"], 1)
            report.write_text('{"results":[{"name":"partial","status":"passed","seconds":0}]}')
            self.assertEqual(summarize("processing", report, 99)["counts"]["failed"], 1)
            self.assertEqual(summarize("processing", report, 2)["counts"]["unavailable"], 1)

    def test_all_suites_and_explicit_ui_review_are_required(self):
        results = [{"suite": name, "counts": {"passed": 1, "failed": 0, "unavailable": 0}}
                   for name in ("unit", *SAFE_SUITES)]
        self.assertEqual(final_status(results, True), 0)
        self.assertEqual(final_status(results, False), 2)
        self.assertEqual(final_status(results[:-1], True), 1)
        results[0]["counts"]["unavailable"] = 1
        self.assertEqual(final_status(results, True), 2)
        results[0]["counts"]["failed"] = 1
        self.assertEqual(final_status(results, True), 1)

    def test_dispatch_is_bounded_isolated_sequential_and_cleaned(self):
        roots = []
        suites = []
        def child(command, *, cwd, env):
            root = Path(env["TEMP"])
            self.assertEqual(env["TMP"], str(root))
            self.assertTrue(Path(env["FILM_DB_PATH"]).is_relative_to(root))
            self.assertNotIn("FILM_UI_TEST_MODE", env)
            self.assertFalse(any(previous.exists() for previous in roots))
            roots.append(root)
            if "--unit-result" in command:
                report = Path(command[command.index("--unit-result") + 1])
                data = {"counts": {"passed": 1, "failed": 0, "unavailable": 0}}
                suites.append("unit")
            else:
                suite = command[command.index("--suite") + 1]
                self.assertIn(suite, SAFE_SUITES)
                self.assertNotIn(suite, ("all", "full_disc", "stress", "bluray"))
                suites.append(suite)
                report = Path(command[command.index("--out") + 1]) / "report.json"
                report.parent.mkdir()
                data = {"results": [{"name": "test", "status": "passed", "seconds": 0}]}
            report.write_text(json.dumps(data))
            return SimpleNamespace(returncode=0)
        with patch("tools.run_regression.subprocess.run", side_effect=child), patch("builtins.input", return_value="PASS"), \
                patch("tools.acceptance.temp_paths.allow_iso_mount_traversal"):
            result = run(review_ui=True)
        self.assertEqual(suites, ["unit", *SAFE_SUITES])
        self.assertEqual(result["exit_code"], 0)
        self.assertTrue(result["temporary_runs_removed"])
        self.assertFalse(any(path.exists() for path in roots))

    def test_iso_traversal_grants_only_current_user_on_owned_directory(self):
        from tools.acceptance.temp_paths import allow_iso_mount_traversal
        with patch("tools.acceptance.temp_paths.os.name", "nt"), \
                patch("tools.acceptance.temp_paths.subprocess.run") as command:
            command.return_value.stdout = '"machine\\user","S-1-5-21-1-2-3-1001"\n'
            allow_iso_mount_traversal("owned-new-directory")
            self.assertEqual(command.call_args_list[-1].args[0], ["icacls", "owned-new-directory", "/grant",
                                                                 "*S-1-5-21-1-2-3-1001:(OI)(CI)RX"])
            self.assertEqual(command.call_count, 2)

    def test_invalid_identity_never_changes_test_directory_permissions(self):
        from tools.acceptance.temp_paths import allow_iso_mount_traversal
        with patch("tools.acceptance.temp_paths.os.name", "nt"), \
                patch("tools.acceptance.temp_paths.subprocess.run") as command:
            command.return_value.stdout = '"user","invalid SID"'
            with self.assertRaises(ValueError):
                allow_iso_mount_traversal("owned-new-directory")
            self.assertEqual(command.call_count, 1)
