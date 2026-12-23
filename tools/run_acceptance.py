"""Run real-media acceptance against a new disposable directory (never film.db)."""
from __future__ import annotations

import argparse
import importlib
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.dont_write_bytecode = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "artifacts/acceptance" / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    parser.add_argument("--suite", choices=("processing", "functional", "preview", "subtitle_timing", "subtitle_calibration", "services", "bluray", "bluray_small", "ui", "all", "full_disc", "stress", "vision"), default="processing")
    parser.add_argument("--bluray-source", type=Path)
    parser.add_argument("--playlist", help="Explicit main-feature playlist name for full_disc")
    parser.add_argument("--stress-minutes", type=float, default=30)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--stress-source", type=Path)
    parser.add_argument("--vision-codec", action="append", choices=("libx265", "hevc_nvenc"))
    parser.add_argument("--temporary", action="store_true", help="Automatically remove this run's fixtures, database and reports on exit")
    args = parser.parse_args()
    if args.bluray_source and args.out.resolve().is_relative_to(args.bluray_source.resolve()):
        parser.error("The output directory must not be inside the real Blu-ray source")
    if args.suite == "full_disc" and (not args.bluray_source or not args.playlist):
        parser.error("full_disc requires --bluray-source and an explicit --playlist")
    if not 1 <= args.workers <= 8 or not 0 < args.stress_minutes <= 120:
        parser.error("Stress limits: 1-8 workers and 0-120 minutes")

    if args.temporary:
        parent = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(prefix="film_acceptance_", dir=parent) as directory:
            root = Path(directory).resolve()
            assert root.is_relative_to(parent) and root != parent
            if args.suite in {"bluray_small", "bluray", "all"}:
                from acceptance.temp_paths import allow_iso_mount_traversal
                allow_iso_mount_traversal(root)
            args.out = root / "run"
            try:
                result = run_suites(args)
            finally:
                print(f"Removing this temporary acceptance run: {root}", flush=True)
        assert not root.exists(), "Temporary acceptance output remains"
        print("Temporary fixtures, database and reports removed.", flush=True)
        return result
    return run_suites(args)


def run_suites(args):
    from acceptance.support import Acceptance, sha256
    original_db = REPO / "film.db"
    original_digest = sha256(original_db) if original_db.exists() else None
    a = Acceptance(args.out)
    def verify_database():
        assert (sha256(original_db) if original_db.exists() else None) == original_digest
        return {"real_database_unchanged": True}

    try:
        a.case("environment.actual_tool_probes", a.initialize)
        if a.results[-1]["status"] == "passed":
            from acceptance.media import seed
            a.case("fixtures.generate_real_multitrack_media", lambda: seed(a))
            if a.results[-1]["status"] == "passed":
                suites = ("processing", "functional", "preview", "services", "bluray", "ui") if args.suite == "all" else (args.suite,)
                for name in suites:
                    module = importlib.import_module("acceptance." + name)
                    if name in ("bluray", "bluray_small"):
                        module.run(a, args.bluray_source)
                    elif name == "full_disc":
                        module.run(a, args.bluray_source, args.playlist)
                    elif name == "stress":
                        module.run(a, args.stress_minutes, args.workers, args.stress_source)
                    elif name == "vision":
                        module.run(a, args.vision_codec or ("libx265", "hevc_nvenc"))
                    else:
                        module.run(a)
    finally:
        try:
            a.case("safety.real_database_unchanged", verify_database)
        finally:
            if a.conn is not None:
                a.conn.close()
    counts = {s: sum(r["status"] == s for r in a.results) for s in ("passed", "failed", "unavailable")}
    print(counts, flush=True)
    print(f"Report: {a.root / 'report.json'}", flush=True)
    return 1 if counts["failed"] else 2 if counts["unavailable"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
