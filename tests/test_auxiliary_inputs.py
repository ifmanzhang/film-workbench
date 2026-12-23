import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.processors.planned import prepare
from src.services.file_fingerprint import fingerprint, ensure_auxiliary_sources_unchanged, InputFingerprintError
from src.services.processing_plan import compile_plan


class AuxiliaryInputTests(unittest.TestCase):
    def test_changed_subtitle_is_rejected_before_source_probe_or_encode(self):
        with tempfile.TemporaryDirectory(prefix="film_auxiliary_unit_") as directory:
            sub = Path(directory) / "subtitle.srt"
            sub.write_bytes(b"original")
            params = {"_subtitle_fingerprints": {str(sub): fingerprint(str(sub))}}
            owner = SimpleNamespace(processing_plan=compile_plan("transcode", params))
            sub.write_bytes(b"changed")
            with patch("src.processors.planned.probe_media") as probe:
                with self.assertRaises(InputFingerprintError):
                    prepare(owner)
                probe.assert_not_called()

    def test_json_roundtrip_and_missing_disc_file(self):
        with tempfile.TemporaryDirectory(prefix="film_auxiliary_unit_") as directory:
            source = Path(directory) / "clip.m2ts"
            source.write_bytes(b"small sample")
            params = json.loads(json.dumps({"_bluray_fingerprints": {str(source): fingerprint(str(source))}}))
            ensure_auxiliary_sources_unchanged(params)
            source.unlink()
            with self.assertRaises(InputFingerprintError):
                ensure_auxiliary_sources_unchanged(params)

    def test_malformed_signature_is_not_silently_ignored(self):
        for signatures in ([], {"path": "bad"}, {"path": [1, 2]}):
            with self.assertRaises(InputFingerprintError):
                ensure_auxiliary_sources_unchanged({"_subtitle_fingerprints": signatures})
