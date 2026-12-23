"""Sequential short regression; no stress, full-disc or legacy all suite."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SAFE_SUITES = ("processing", "functional", "preview", "subtitle_timing", "subtitle_calibration",
               "vision", "services", "bluray_small", "ui")
STATUSES = ("passed", "failed", "unavailable")


def unit_result(path):
    import unittest
    sys.path.insert(0, str(REPO))
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover(str(REPO / "tests")))
    failures = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    unavailable = len(result.skipped) + len(result.expectedFailures)
    data = {"counts": {"passed": max(0, result.testsRun - failures - unavailable),
                       "failed": failures, "unavailable": unavailable}, "tests_run": result.testsRun}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return 1 if failures else 2 if unavailable else 0


def summarize(suite, path, returncode):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if suite == "unit":
            counts = data["counts"]
            cases = []
        else:
            cases = [{key: row[key] for key in ("name", "status", "seconds")} for row in data["results"]]
            if not cases or any(row["status"] not in STATUSES for row in cases):
                raise ValueError("Invalid test report")
            counts = {status: sum(row["status"] == status for row in cases) for status in STATUSES}
        counts = {status: counts[status] for status in STATUSES}
        if any(type(n) is not int or n < 0 for n in counts.values()) or not sum(counts.values()):
            raise ValueError("Invalid test counts")
        if returncode not in (0, 2) and not counts["failed"]:
            counts["failed"] += 1
        if returncode == 2 and not counts["unavailable"] and not counts["failed"]:
            counts["unavailable"] += 1
        return {"suite": suite, "counts": counts, "exit_code": returncode, "cases": cases}
    except (OSError, ValueError, KeyError, TypeError):
        return {"suite": suite, "counts": {"passed": 0, "failed": 1, "unavailable": 0},
                "exit_code": returncode, "report_error": True}


def final_status(results, ui_reviewed):
    if [row["suite"] for row in results] != ["unit", *SAFE_SUITES]:
        return 1
    if any(row["counts"]["failed"] for row in results):
        return 1
    if not ui_reviewed or any(row["counts"]["unavailable"] for row in results):
        return 2
    return 0


def run(bluray_source=None, review_ui=False):
    from tools.acceptance.temp_paths import allow_iso_mount_traversal
    summary = {"report_version": 1, "started_utc": datetime.now(timezone.utc).isoformat(),
               "suites": [], "ui_reviewed": False,
               "physical_playback": "pending", "stress_and_feature_film": "not_run"}
    with tempfile.TemporaryDirectory(prefix="film_regression_") as directory:
        parent = Path(directory).resolve()
        allow_iso_mount_traversal(parent)
        for suite in ("unit", *SAFE_SUITES):
            with tempfile.TemporaryDirectory(prefix=suite + "_", dir=parent) as step:
                root = Path(step).resolve()
                if suite == "bluray_small":
                    allow_iso_mount_traversal(root)
                env = dict(os.environ, TEMP=str(root), TMP=str(root), FILM_DB_PATH=str(root / "isolated.db"),
                           PYTHONDONTWRITEBYTECODE="1")
                env.pop("FILM_UI_TEST_MODE", None)
                report = root / "unit.json" if suite == "unit" else root / "run" / "report.json"
                if suite == "unit":
                    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--unit-result", str(report)]
                else:
                    command = [sys.executable, "-B", str(REPO / "tools/run_acceptance.py"), "--suite", suite,
                               "--out", str(root / "run")]
                    if suite == "bluray_small" and bluray_source:
                        command += ["--bluray-source", str(bluray_source)]
                print(f"REGRESSION {suite}", flush=True)
                result = subprocess.run(command, cwd=REPO, env=env)
                summary["suites"].append(summarize(suite, report, result.returncode))
                if suite == "ui" and review_ui:
                    print(f"UI_REVIEW_ROOT={root / 'run' / 'screenshots'}", flush=True)
                    try:
                        answer = input("Review both sizes and all workflow screenshots; enter PASS to accept, or Enter to reject: ")
                        summary["ui_reviewed"] = answer.strip() == "PASS"
                    except EOFError:
                        pass
            assert not root.exists(), "Temporary suite output remains"
    summary["temporary_runs_removed"] = not parent.exists()
    summary["finished_utc"] = datetime.now(timezone.utc).isoformat()
    summary["exit_code"] = final_status(summary["suites"], summary["ui_reviewed"])
    return summary


def main():
    sys.path.insert(0, str(REPO))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bluray-source", type=Path, help="Read-only disc with <=15-second, <=16-MiB playlists")
    parser.add_argument("--review-ui", action="store_true", help="Pause before deleting captures for explicit visual acceptance")
    parser.add_argument("--report", type=Path, help="Save only a compact path-free JSON summary")
    parser.add_argument("--unit-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.unit_result:
        return unit_result(args.unit_result)
    if args.bluray_source:
        args.bluray_source = args.bluray_source.resolve(strict=True)
        if args.report and args.report.resolve().is_relative_to(args.bluray_source):
            parser.error("Report must not be written inside the original disc")
    if args.report and args.report.exists():
        parser.error("Choose a new report path; existing files are not replaced")
    summary = run(args.bluray_source, args.review_ui)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, indent=2)
    print(json.dumps({key: value for key, value in summary.items() if key != "suites"}, indent=2), flush=True)
    for suite in summary["suites"]:
        print(suite["suite"], suite["counts"], flush=True)
    return summary["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
