from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path


class Unavailable(RuntimeError):
    """An explicitly recorded environment or sample limitation."""


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Acceptance:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self.db = self.root / "film.db"
        os.environ["FILM_DB_PATH"] = str(self.db)
        os.environ.pop("FILM_UI_TEST_MODE", None)
        self.results: list[dict] = []
        self.fixtures: dict[str, Path] = {}
        self.outputs: dict[str, Path] = {}
        self.tool_status: dict = {}
        self.conn = None

    def command(self, args, timeout=120) -> subprocess.CompletedProcess:
        args = [str(x) for x in args]
        result = subprocess.run(
            args, capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise AssertionError(
                f"{Path(args[0]).name} exited {result.returncode}: "
                + result.stderr.decode("utf-8", errors="replace")[-3000:]
                + result.stdout.decode("utf-8", errors="replace")[-1000:]
            )
        return result

    def initialize(self) -> dict:
        from dataclasses import asdict
        from src.core.database import init_db, get_connection, set_setting
        from src.services.tool_finder import detect_tools

        init_db()
        self.conn = get_connection()
        program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        status = detect_tools(
            mkvmerge_hint=str(program_files / "MKVToolNix/mkvmerge.exe"),
            mkvpropedit_hint=str(program_files / "MKVToolNix/mkvpropedit.exe"),
        )
        self.tool_status = asdict(status)
        for name in ("ffmpeg", "mkvmerge", "mkvpropedit"):
            set_setting(self.conn, name + "_path", getattr(status, name))
        for name in ("vspipe_path", "vs_source_filter", "vspipe_ok", "vs_bm3d_ok",
                     "vs_bm3dcuda_ok", "vs_knlm_ok", "vs_mv_ok", "nlmeans_opencl_ok"):
            value = getattr(status, name)
            set_setting(self.conn, name, str(int(value)) if isinstance(value, bool) else value)
        set_setting(self.conn, "output_dir", str(self.root / "outputs"))
        set_setting(self.conn, "av1_nvenc_available", str(int(status.av1_nvenc_available)))
        self.conn.commit()
        self.ffmpeg = status.ffmpeg
        self.ffprobe = str(Path(self.ffmpeg).with_name("ffprobe.exe"))
        assert status.ffmpeg_ok, "FFmpeg unavailable"
        assert status.mkvmerge_ok and status.mkvpropedit_ok, "MKVToolNix unavailable"
        return self.tool_status

    def case(self, name, callback) -> None:
        start = time.monotonic()
        print(f"RUN  {name}", flush=True)
        try:
            detail = callback()
            result = {"name": name, "status": "passed", "detail": detail}
        except Unavailable as exc:
            result = {"name": name, "status": "unavailable", "detail": str(exc)}
        except Exception:
            result = {"name": name, "status": "failed", "detail": traceback.format_exc()}
        result["seconds"] = round(time.monotonic() - start, 3)
        self.results.append(result)
        self.save()
        print(f"{result['status'].upper():11} {name} ({result['seconds']}s)", flush=True)
        if result["status"] != "passed":
            print(str(result["detail"])[-3000:], flush=True)

    def save(self) -> None:
        (self.root / "report.json").write_text(json.dumps(
            {"tools": self.tool_status, "results": self.results},
            indent=2, ensure_ascii=False, default=str,
        ), encoding="utf-8")

    def probe(self, path: Path) -> dict:
        return json.loads(self.command([
            self.ffprobe, "-v", "error", "-show_format", "-show_streams",
            "-show_chapters", "-of", "json", path,
        ]).stdout)

    def frames(self, path: Path) -> list[str]:
        result = self.command([
            self.ffmpeg, "-v", "error", "-i", path, "-map", "0:v:0",
            "-f", "framemd5", "-",
        ])
        return [line.rsplit(",", 1)[-1].strip()
                for line in result.stdout.decode().splitlines() if not line.startswith("#")]

    def import_media(self, path: Path) -> int:
        from src.core.scanner import scan_files
        return scan_files([path])[0]

    def make_job(self, path, operation, params, *, processor=None, stem=""):
        from src.core.database import create_job
        from src.core.job_queue import JobWorker
        from src.processors import build_processor, BuildContext
        from src.services.file_fingerprint import fingerprint

        path = Path(path).resolve()
        media_id = self.import_media(path)
        row = self.conn.execute("SELECT * FROM media_files WHERE id=?", (media_id,)).fetchone()
        if processor is None:
            processor = build_processor(operation, BuildContext(str(path), params, row["duration_sec"] or 0))
        assert processor is not None, f"Unregistered operation: {operation}"
        if processor.output_mode == "in_place":
            assert path.is_relative_to(self.root), "In-place acceptance requires a disposable input"
        fp, method = fingerprint(str(path))
        job_id = create_job(self.conn, {
            "file_id": media_id, "operation": operation,
            "params": json.dumps(params, default=str), "command": "",
            "overwrite_mode": "keep_original", "input_fingerprint": fp,
            "input_fingerprint_method": method,
        })
        self.conn.commit()
        worker = JobWorker(job_id, processor, str(self.root / "outputs"), stem or f"job-{job_id}")
        return job_id, worker

    def run_job(self, path, operation, params, *, processor=None, stem="", expected="done", cancel_on_progress=False,
                timeout_seconds=180, progress_interval=0, cancel_after_percent=0):
        jid, worker = self.make_job(path, operation, params, processor=processor, stem=stem)
        observed = []
        last_report = [time.monotonic()]

        def progress(job_id, percent):
            observed.append(percent)
            if progress_interval and time.monotonic() - last_report[0] >= progress_interval:
                print(f"PROGRESS job={job_id} percent={percent:.1f}", flush=True)
                last_report[0] = time.monotonic()
            if cancel_on_progress and percent >= cancel_after_percent:
                worker.cancel()

        worker.signals.progress_updated.connect(progress)
        timed_out = threading.Event()

        def timeout():
            timed_out.set()
            worker.cancel()

        timer = threading.Timer(timeout_seconds, timeout)
        timer.start()
        try:
            worker.run()
        finally:
            timer.cancel()
        row = dict(self.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone())
        log = Path(row["log_path"])
        assert log.is_relative_to(self.root), "Test log escaped disposable database directory"
        assert not timed_out.is_set(), f"Job {jid} timed out"
        assert row["status"] == expected, log.read_text(encoding="utf-8")[-5000:]
        assert not list((self.root / "outputs").glob("*.partial.mkv")), "Partial output leaked"
        if expected != "done":
            assert not row["output_path"], row
            return row, None
        output = Path(row["output_path"])
        assert output.is_file(), row
        return row, self.probe(output)

    def copy_fixture(self, name: str, new_name: str) -> Path:
        path = self.root / "fixtures" / new_name
        shutil.copy2(self.fixtures[name], path)
        return path
