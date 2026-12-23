from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from unittest.mock import patch

from .support import Unavailable


def run(a):
    from src.services.subtitle_params import resolve_subtitle_folder_tracks
    from src.core.database import update_media_title, revert_media_title, recover_interrupted_jobs
    from src.workers.episode_match import EpisodeMatchWorker

    def incremental_scan():
        from src.core.scanner import scan_files
        from src.services.media_info import probe
        media = a.copy_fixture("base", "incremental-scan.mkv")
        db = a.root / "scan.db"
        from src.core.database import init_db, get_connection
        init_db(db)
        with patch("src.core.scanner.probe", wraps=probe) as actual:
            first = scan_files([media], db)
            assert scan_files([media], db) == first and actual.call_count == 1
            with media.open("ab") as stream:
                stream.write(b"changed fixture")
            assert scan_files([media], db) == first and actual.call_count == 2
        conn = get_connection(db)
        try:
            assert conn.execute("SELECT count(*) FROM media_streams").fetchone()[0] >= 5
        finally:
            conn.close()
        return {"unchanged_probe_skipped": True, "changed_source_reprobed": True}
    a.case("library.real_incremental_scan", incremental_scan)

    def batch_subtitles():
        root = a.root / "episodes"
        root.mkdir()
        subs = root / "Subs"
        subs.mkdir()
        files = []
        for episode in (1, 2):
            video = root / f"Film.S01E{episode:02}.mp4"
            shutil.copy2(a.fixtures["mp4"], video)
            subtitle = subs / f"Film.S01E{episode:02}.eng.srt"
            subtitle.write_text(f"1\n00:00:00,000 --> 00:00:02,500\nEPISODE {episode}\n", encoding="utf-8")
            files.append(video)
        for episode, video in enumerate(files, 1):
            params = resolve_subtitle_folder_tracks({"mode": "soft", "subtitle_folder": str(subs)}, str(video))
            assert len(params["tracks"]) == 1
            row, info = a.run_job(video, "subtitle", params)
            text = a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-map", "0:s:0", "-f", "srt", "-"]).stdout.decode()
            assert f"EPISODE {episode}" in text
        return {"episodes_matched_and_muxed": 2}
    a.case("subtitles.batch_match_and_verify_embedded_text", batch_subtitles)

    def changed_source():
        video = a.copy_fixture("base", "changed-after-queueing.mkv")
        jid, worker = a.make_job(video, "remux", {})
        with video.open("ab") as stream:
            stream.write(b"source changed after queueing")
        worker.run()
        row = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        assert row["status"] == "error" and not row["output_path"]
        return {"changed_input_rejected": True}
    a.case("queue.real_input_fingerprint_guard", changed_source)

    def late_cancel():
        from src.core.job_queue import validate_output
        jid, worker = a.make_job(a.fixtures["base"], "transcode", {"codec": "hevc_nvenc"})
        def cancel_after_real_probe(*args):
            result = validate_output(*args)
            worker.cancel()
            return result
        # Only the timing is injected. The processor and ffprobe really run.
        with patch("src.core.job_queue.validate_output", side_effect=cancel_after_real_probe):
            worker.run()
        row = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        assert row["status"] == "cancelled", "Cancellation during validation published a completed job"
        assert not row["output_path"]
        assert not (a.root / "outputs" / f"job-{jid}.mkv").exists()
        assert not list((a.root / "outputs").glob("*.partial.mkv"))
        return {"late_cancellation_preserved": True}
    a.case("queue.cancel_after_real_output_validation", late_cancel)

    def recovery():
        jid, worker = a.make_job(a.fixtures["base"], "remux", {})
        a.conn.execute("UPDATE processing_jobs SET status='running', progress=42 WHERE id=?", (jid,))
        a.conn.commit()
        assert recover_interrupted_jobs(a.conn) == 1
        a.conn.commit()
        assert a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (jid,)).fetchone()[0] == "pending"
        worker.run()
        assert a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (jid,)).fetchone()[0] == "done"
        return {"interrupted_job_restarted": True}
    a.case("queue.recover_and_execute_interrupted_job", recovery)

    def failing_vs():
        from src.processors.denoise import DenoiseVapourSynth
        class FailingAfterFrames(DenoiseVapourSynth):
            def _generate_vpy(self, directory):
                path = Path(directory) / "failing.vpy"
                path.write_text(
                    "import vapoursynth as vs\ncore=vs.core\ncore.num_threads=1\n"
                    "clip=core.std.BlankClip(width=384,height=216,length=36,fpsnum=12,format=vs.YUV420P8)\n"
                    "def check(n,f):\n"
                    "    if n >= 12: raise vs.Error('acceptance injected frame failure')\n"
                    "    return f\n"
                    "core.std.ModifyFrame(clip,clips=clip,selector=check).set_output()\n",
                    encoding="utf-8",
                )
                return str(path)
        processor = FailingAfterFrames(str(a.fixtures["base"]), codec="hevc_nvenc", duration_sec=3)
        row, _ = a.run_job(a.fixtures["base"], "denoise", {}, processor=processor, expected="error")
        return {"truncated_pipeline_rejected": True, "status": row["status"]}
    a.case("queue.vapoursynth_partial_stream_failure", failing_vs)

    def invalid_key():
        media = a.copy_fixture("base", "Sample.Show.S01E01.invalid-key.mkv")
        mid = a.import_media(media)
        errors = []
        worker = EpisodeMatchWorker([mid], str(a.db), "film-acceptance-invalid", "en-US", {})
        worker.error.connect(errors.append)
        worker.run()
        assert errors and "401" in errors[0], "Invalid TMDB credentials were silently treated as no matches"
        return {"real_http_401_reported": True}
    a.case("tmdb.invalid_key_error_path", invalid_key)

    def live_match():
        original = Path(__file__).resolve().parents[2] / "film.db"
        if not original.is_file():
            raise Unavailable("No local database with a TMDB API key is available")
        with sqlite3.connect(original.as_uri() + "?mode=ro", uri=True) as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key='tmdb_api_key'").fetchone()
        if not row or not row[0]:
            raise Unavailable("TMDB API key is not configured")
        key = row[0]
        media = a.copy_fixture("base", "Breaking.Bad.S01E01.mkv")
        mid = a.import_media(media)
        old = a.conn.execute("SELECT title FROM media_files WHERE id=?", (mid,)).fetchone()[0]
        results, errors, cache, names = [], [], {}, {}
        worker = EpisodeMatchWorker([mid], str(a.db), key, "zh-CN", cache, names)
        worker.result.connect(results.append)
        worker.error.connect(errors.append)
        worker.run()
        assert not errors, errors
        assert results and mid in results[0], "Live TMDB matching returned no episode"
        title = results[0][mid]
        assert "S01E01" in title
        update_media_title(a.conn, mid, title)
        a.conn.commit()
        assert a.conn.execute("SELECT title FROM media_files WHERE id=?", (mid,)).fetchone()[0] == title
        assert revert_media_title(a.conn, mid)
        a.conn.commit()
        assert a.conn.execute("SELECT title FROM media_files WHERE id=?", (mid,)).fetchone()[0] == old
        return {"episode_title": title, "database_update_and_revert": True, "show_cache_populated": bool(cache)}
    a.case("tmdb.live_match_update_and_revert", live_match)
