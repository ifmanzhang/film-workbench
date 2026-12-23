"""Process termination must finish before a job deletes its working files."""
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src.services.subprocess_runner import terminate_and_wait


def process():
    return SimpleNamespace(poll=Mock(return_value=None), terminate=Mock(), kill=Mock(),
                           wait=Mock(return_value=1), args=["encoder"], _handle=None)


def winapi(*results):
    return SimpleNamespace(WaitForSingleObject=Mock(side_effect=results), WAIT_TIMEOUT=258)


class ProcessCleanupTests(unittest.TestCase):
    def test_termination_race_still_waits(self):
        proc = process()
        proc.terminate.side_effect = PermissionError("already terminating")
        terminate_and_wait(proc)
        proc.wait.assert_called_once_with(timeout=2.0)

    def test_kill_race_still_waits(self):
        proc = process()
        proc.wait.side_effect = [subprocess.TimeoutExpired(proc.args, 2), 1]
        proc.kill.side_effect = PermissionError("already terminating")
        terminate_and_wait(proc)
        self.assertEqual(proc.wait.call_count, 2)

    def test_windows_cached_return_code_does_not_bypass_native_wait(self):
        proc, api = process(), winapi(0)
        proc._handle = 123
        proc.poll.return_value = 1
        with patch("sys.platform", "win32"), patch.dict(sys.modules, {"_winapi": api}):
            terminate_and_wait(proc)
        api.WaitForSingleObject.assert_called_once_with(123, 2000)
        proc.wait.assert_called_once_with(timeout=2.0)
        proc.terminate.assert_not_called()

    def test_windows_native_timeout_escalates_and_waits_again(self):
        proc, api = process(), winapi(258, 0)
        proc._handle = 123
        with patch("sys.platform", "win32"), patch.dict(sys.modules, {"_winapi": api}):
            terminate_and_wait(proc)
        self.assertEqual(api.WaitForSingleObject.call_args_list, [call(123, 2000), call(123, 2000)])
        proc.kill.assert_called_once()

    def test_vapoursynth_uses_the_shared_wait(self):
        from src.processors.denoise.vapoursynth import DenoiseVapourSynth
        proc = process()
        with patch("src.processors.denoise.vapoursynth.terminate_and_wait") as wait:
            DenoiseVapourSynth._terminate_and_wait(proc)
        wait.assert_called_once_with(proc, timeout=3.0)

    @unittest.skipUnless(sys.platform == "win32", "Windows exit-code/file-handle race")
    def test_cached_exit_code_waits_for_real_child_to_release_file(self):
        with tempfile.TemporaryDirectory(prefix="film_exit_unit_") as directory:
            path = Path(directory) / "held.tmp"
            child = subprocess.Popen(
                [sys.executable, "-u", "-c",
                 "import sys,time; f=open(sys.argv[1],'wb'); print('ready',flush=True); time.sleep(10)", str(path)],
                stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            timer = None
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                # Simulate the premature returncode cached by older Windows Popen.terminate().
                child.returncode = 1
                timer = threading.Timer(.1, lambda: os.kill(child.pid, signal.SIGTERM))
                start = time.monotonic()
                timer.start()
                terminate_and_wait(child)
                self.assertGreaterEqual(time.monotonic() - start, .08)
                path.unlink()
            finally:
                if timer:
                    timer.join()
                child.returncode = None
                terminate_and_wait(child)
                child.stdout.close()


if __name__ == "__main__":
    unittest.main()
