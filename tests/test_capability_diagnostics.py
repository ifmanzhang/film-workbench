import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.services.capability_cache import capability_signature, encode_capabilities, read_capabilities, MAX_AGE
from src.services.tool_finder import ToolStatus


class CapabilityCacheTests(unittest.TestCase):
    def test_cache_expiry_changes_and_corruption(self):
        raw = encode_capabilities(ToolStatus(ffmpeg_ok=True), "a", now=100)
        self.assertTrue(read_capabilities(raw, "a", now=101).ffmpeg_ok)
        for data, key, now in ((raw, "b", 101), (raw, "a", 99), (raw, "a", 100 + MAX_AGE),
                               ("[]", "a", 101), ("{bad", "a", 101)):
            self.assertIsNone(read_capabilities(data, key, now=now))
        bad = json.loads(raw)
        bad["status"]["ffmpeg_ok"] = "true"
        self.assertIsNone(read_capabilities(json.dumps(bad), "a", now=101))

    def test_failure_cache_is_short_lived(self):
        raw = encode_capabilities(ToolStatus(errors=["failed"]), "a", now=100)
        self.assertIsNotNone(read_capabilities(raw, "a", now=159))
        self.assertIsNone(read_capabilities(raw, "a", now=160))

    def test_worker_cache_force_and_cancel_paths(self):
        from src.workers.tool_detect_worker import ToolDetectWorker
        cached = encode_capabilities(ToolStatus(ffmpeg_ok=True), "test")
        with patch("src.workers.tool_detect_worker.capability_signature", return_value="test"), \
             patch("src.workers.tool_detect_worker.detect_tools", return_value=ToolStatus()) as detect:
            worker = ToolDetectWorker("", "", "", cache_json=cached)
            worker.run()
            self.assertTrue(worker.cache_hit)
            detect.assert_not_called()
            self.assertEqual(worker.cache_json, cached)
            forced = ToolDetectWorker("", "", "", cache_json=cached, force=True)
            forced.run()
            detect.assert_called_once()
            self.assertFalse(forced.cache_hit)
            with patch.object(forced, "isInterruptionRequested", return_value=True):
                forced.cache_json = ""
                forced.run()
                self.assertEqual(forced.cache_json, "")

    def test_executable_change_invalidates_signature(self):
        with tempfile.TemporaryDirectory(prefix="film_caps_unit_") as directory:
            path = Path(directory) / "tool.exe"
            path.write_bytes(b"test")
            with patch("src.services.capability_cache._find_tool", side_effect=lambda n, h: h):
                before = capability_signature([str(path), "", "", ""])
                path.write_bytes(b"changed executable")
                self.assertNotEqual(before, capability_signature([str(path), "", "", ""]))

    def test_diagnostics_excludes_sensitive_data(self):
        from src.core.database import init_db, get_connection, set_setting
        from src.services.diagnostics import build_diagnostics, export_diagnostics
        secret = "private-user-media-and-api-secret"
        with tempfile.TemporaryDirectory(prefix="film_diag_unit_") as directory:
            db = Path(directory) / "film.db"
            init_db(db)
            conn = get_connection(db)
            try:
                set_setting(conn, "tmdb_api_key", secret)
                conn.execute("INSERT INTO media_files(path,title) VALUES (?,?)", (secret, secret))
                conn.execute("INSERT INTO processing_jobs(operation,params,command,log_path,error_msg,status) VALUES ('remux',?,?,?,?,?)", (secret, secret, secret, secret, secret))
                conn.commit()
                status = ToolStatus(ffmpeg=secret, errors=[secret], ffmpeg_ok=True)
                result = build_diagnostics(conn, status)
                self.assertNotIn(secret, json.dumps(result))
                self.assertEqual(result["library"]["media_count"], 1)
                out = Path(directory) / "diagnostics.json"
                export_diagnostics(conn, out, status)
                self.assertEqual(json.loads(out.read_text()), result)
            finally:
                conn.close()
