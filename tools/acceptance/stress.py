from __future__ import annotations

import ctypes
import json
import shutil
import time
from pathlib import Path

from .support import sha256


def process_memory():
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile", "private_bytes",
            )]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    process = ctypes.windll.kernel32.GetCurrentProcess
    process.restype = ctypes.c_void_p
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(process()), ctypes.byref(counters), counters.cb,
    )
    assert ok, "Cannot measure acceptance process memory"
    return {"working_set": counters.working_set, "private_bytes": counters.private_bytes}


def run(a, minutes, workers, source):
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtTest import QTest
    from src.core.job_queue import JobQueue
    from src.processors import build_processor, BuildContext
    from .processing import verify_media

    app = QCoreApplication.instance() or QCoreApplication([])
    source = (source or a.fixtures["base"]).resolve(strict=True)
    original_hash = sha256(source)
    sample = a.root / "fixtures/stress-120s.mkv"
    records, metrics = [], []
    queue = JobQueue()
    queue.set_max_workers(workers)
    errors = []
    queue.job_failed.connect(lambda jid, msg: errors.append((jid, msg)))
    started = time.monotonic()

    def prepare():
        source_duration = float(a.probe(source)["format"]["duration"])
        loop = ["-stream_loop", "-1"] if source_duration < 120 else []
        a.command([a.ffmpeg, "-v", "error", "-n", *loop, "-i", source,
                   "-t", "120", "-map", "0:v:0", "-map", "0:a?", "-map_chapters", "-1",
                   "-c", "copy", sample], timeout=180)
        info = a.probe(sample)
        assert 119 <= float(info["format"]["duration"]) <= 122
        a.import_media(sample)
        return {"duration": float(info["format"]["duration"]),
                "bytes": sample.stat().st_size, "streams": len(info["streams"])}
    a.case("stress.prepare_long_sample", prepare)
    if a.results[-1]["status"] != "passed":
        return

    def sustained():
        nonlocal started
        started = time.monotonic()
        deadline = started + minutes * 60
        peak_running, batch = 0, 0
        next_metric, next_progress = 0, 0
        source_info = a.probe(sample)
        duration = float(source_info["format"]["duration"])
        while time.monotonic() < deadline:
            batch += 1
            jobs = []
            for slot in range(workers):
                codec = "hevc_nvenc" if slot % 2 == 0 else "av1_nvenc"
                operation = "transcode" if slot % 4 < 2 else "downsample"
                params = {"codec": codec, "cq": 28}
                dims = None
                if operation == "downsample":
                    params.update(resolution="1920:1080", use_gpu_scale=True)
                    dims = (1920, 1080)
                processor = build_processor(operation, BuildContext(str(sample), params, duration))
                jid, unused_worker = a.make_job(sample, operation, params, processor=processor)
                del unused_worker
                jobs.append((jid, "av1" if codec == "av1_nvenc" else "hevc", dims))
                queue.submit(jid, processor, str(a.root / "outputs"), f"stress-{jid}")
            batch_started = time.monotonic()
            while queue.active_count() or not queue.is_idle():
                app.processEvents()
                now = time.monotonic()
                running = a.conn.execute("SELECT count(*) FROM processing_jobs WHERE status='running'").fetchone()[0]
                peak_running = max(peak_running, running)
                assert now - batch_started < 600, "A stress batch stalled for over 10 minutes"
                assert not errors, errors
                if now >= next_metric:
                    gpu = a.command(["nvidia-smi", "--query-gpu=temperature.gpu,memory.used,utilization.gpu",
                                     "--format=csv,noheader,nounits"], timeout=10).stdout.decode().strip()
                    temperature, memory_mb, utilization = (int(v.strip()) for v in gpu.splitlines()[0].split(","))
                    free = shutil.disk_usage(a.root).free
                    metric = {"seconds": round(now - started, 2), "running": running,
                              "temperature_c": temperature, "gpu_memory_mb": memory_mb,
                              "gpu_utilization": utilization, "free_bytes": free, **process_memory()}
                    metrics.append(metric)
                    (a.root / "stress-metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
                    assert temperature < 88, "Temperature safety stop"
                    assert free > 10_000_000_000, "Disk reserve safety stop"
                    next_metric = now + 5
                if now >= next_progress:
                    print(f"STRESS seconds={now-started:.0f} batch={batch} active={running} completed={len(records)}", flush=True)
                    next_progress = now + 30
                QTest.qWait(100)
            for jid, codec, dims in jobs:
                row = dict(a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone())
                assert row["status"] == "done", row
                output = Path(row["output_path"])
                info = a.probe(output)
                verify_media(a, sample, info, codec=codec, dims=dims)
                a.command([a.ffmpeg, "-v", "error", "-xerror", "-ss", str(duration - 2),
                           "-i", output, "-map", "0:v:0", "-frames:v", "12", "-f", "null", "-"], timeout=30)
                record = {"job_id": jid, "codec": codec, "duration": float(info["format"]["duration"]),
                          "bytes": output.stat().st_size, "sha256": sha256(output)}
                records.append(record)
                # Keep the first batch as evidence, bound disk use for later batches.
                if batch > 1:
                    assert output.resolve().is_relative_to((a.root / "outputs").resolve())
                    output.unlink()
            assert not list((a.root / "outputs").glob("*.partial.mkv"))
            (a.root / "stress-jobs.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
        assert peak_running == workers, f"Only {peak_running} concurrent workers were exercised"
        return {"elapsed_seconds": round(time.monotonic() - started, 2), "batches": batch,
                "completed_jobs": len(records), "peak_running": peak_running,
                "peak_gpu_temperature_c": max(m["temperature_c"] for m in metrics),
                "peak_gpu_memory_mb": max(m["gpu_memory_mb"] for m in metrics),
                "first_process_memory": metrics[0], "last_process_memory": metrics[-1],
                "per_job_details": "stress-jobs.json", "metrics": "stress-metrics.json"}

    try:
        a.case("stress.sustained_concurrent_jobs", sustained)
    finally:
        assert queue.shutdown(30000), "Stress queue did not shut down"
        app.processEvents()
        def unchanged():
            assert sha256(source) == original_hash
            assert not list((a.root / "outputs").glob("*.partial.mkv"))
            return {"source_unchanged": True, "all_workers_stopped": True}
        a.case("safety.stress_cleanup", unchanged)
