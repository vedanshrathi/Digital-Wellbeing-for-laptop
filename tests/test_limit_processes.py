"""Isolated crash recovery tests. Child fixtures exit abruptly on their own."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import tracker
import wellbeing_service


class TestLimitProcesses(unittest.TestCase):
    def test_tracker_failure_requests_native_notification(self):
        with patch("alerts.notify") as notify:
            wellbeing_service._notify_tracker_failure()
        self.assertTrue(notify.call_args.kwargs["send_os"])
        self.assertIn("not being enforced", notify.call_args.args[2])

    def test_overlay_crash_retries_without_killing_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "overlay.py"
            script.write_text(
                "import os, time\nfrom pathlib import Path\n"
                "p=Path(__file__).parent\n"
                "if not (p/'started').exists():\n    (p/'started').touch()\n    os._exit(23)\n"
                "deadline=time.monotonic()+20\n"
                "while not (p/'stop').exists() and time.monotonic()<deadline: time.sleep(.05)\n",
                encoding="utf-8")
            command = [sys.executable, str(script)]
            proc, retry = tracker.ensure_limit_overlay(None, 0, 0, command)
            self.assertEqual(proc.wait(timeout=10), 23)
            same, same_retry = tracker.ensure_limit_overlay(proc, retry, 4, command)
            self.assertIs(same, proc)
            self.assertEqual(same_retry, retry)
            replacement, _ = tracker.ensure_limit_overlay(proc, retry, 5, command)
            try:
                self.assertIsNot(replacement, proc)
            finally:
                (root / "stop").touch()
                self.assertEqual(replacement.wait(timeout=25), 0)

    def run_supervisor_case(self, *, repeated):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime"
            runtime.mkdir()
            (root / "api.py").write_text(
                "import time\nfrom pathlib import Path\np=Path(__file__).parent\n"
                "end=time.monotonic()+30\n"
                "while not (p/'runtime'/'stop').exists() and time.monotonic()<end: time.sleep(.05)\n",
                encoding="utf-8")
            (root / "tracker.py").write_text(
                "import os, time\nfrom pathlib import Path\np=Path(__file__).parent\n"
                "if REPEATED or not (p/'crashed').exists():\n    (p/'crashed').touch()\n    os._exit(23)\n"
                "(p/'recovered').touch()\nend=time.monotonic()+30\n"
                "while not (p/'runtime'/'stop').exists() and time.monotonic()<end: time.sleep(.05)\n"
                .replace("REPEATED", repr(repeated)), encoding="utf-8")
            harness = """
import os
from pathlib import Path
import wellbeing_service as s
p=Path(os.environ['TEST_ROOT'])
s.RUNTIME_DIR=p/'runtime'
s.STATE_FILE=s.RUNTIME_DIR/'service-state.json'
s.LOCK_FILE=s.RUNTIME_DIR/'supervisor.lock'
s.STOP_FILE=s.RUNTIME_DIR/'stop'
s.SERVICES={'api':p/'api.py','tracker':p/'tracker.py'}
s.MIN_BACKOFF_SECONDS=0
s.MAX_RESTARTS_IN_WINDOW=2
s._notify_tracker_failure=lambda: (p/'warning-sent').touch()
s.supervise()
"""
            import json
            import os
            env = dict(os.environ, TEST_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1")
            with (root / "log").open("w", encoding="utf-8") as log:
                proc = subprocess.Popen([sys.executable, "-c", harness], env=env, stdout=log, stderr=log)
                try:
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        if proc.poll() is not None:
                            self.fail("Supervisor exited early")
                        try:
                            state = json.loads((runtime / "service-state.json").read_text(encoding="utf-8"))
                            status = state["services"]["tracker"]["status"]
                            if repeated and status == "failed" and (root / "warning-sent").exists():
                                break
                            if not repeated and status == "running" and (root / "recovered").exists():
                                break
                        except (OSError, ValueError, KeyError):
                            pass
                        time.sleep(.1)
                    else:
                        self.fail("Expected tracker recovery state was not reached")
                finally:
                    (runtime / "stop").touch()
                    self.assertEqual(proc.wait(timeout=40), 0)

    def test_tracker_crash_is_restarted(self):
        self.run_supervisor_case(repeated=False)

    def test_tracker_crash_loop_sends_warning(self):
        self.run_supervisor_case(repeated=True)


if __name__ == "__main__":
    unittest.main()
