import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class AcceptanceSafetyTests(unittest.TestCase):
    def test_full_disc_inventory_normalizes_only_ac3_display_enrichment(self):
        from tools.acceptance.full_disc import track_inventory
        before = {"tracks": [{"type": "audio", "codec": "AC-3", "properties": {"language": "eng"}}]}
        after = {"tracks": [{"type": "audio", "codec": "AC-3 Dolby Surround EX", "properties": {"language": "eng"}}]}
        self.assertEqual(track_inventory(before), track_inventory(after))
        after["tracks"][0]["codec"] = "AAC"
        self.assertNotEqual(track_inventory(before), track_inventory(after))

    def test_output_inside_disc_source_is_rejected_before_writing(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "disc"
            source.mkdir()
            output = source / "acceptance"
            result = subprocess.run(
                [sys.executable, str(repo / "tools/run_acceptance.py"),
                 "--bluray-source", str(source), "--out", str(output)],
                capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("must not be inside", result.stderr)
            self.assertFalse(output.exists())
