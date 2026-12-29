"""Exercise supervision without touching the user's runtime or database."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import wellbeing_service


class TestSupervisorProcesses(unittest.TestCase):
    def test_runtime_directory_creates_missing_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "DigitalWellbeing" / "runtime"
            with patch.object(wellbeing_service, "RUNTIME_DIR", runtime):
                wellbeing_service._ensure_runtime_dir()
                wellbeing_service._ensure_runtime_dir()
            self.assertTrue(runtime.is_dir())

    def test_restart_single_instance_and_graceful_tracker_stop(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            runtime = folder / "runtime"
            runtime.mkdir()
            (folder / "api.py").write_text(
                "from pathlib import Path\nimport time\n"
                "flag = Path(__file__).with_suffix('.started')\n"
                "if not flag.exists():\n    flag.touch()\n    raise SystemExit(1)\n"
                "while not (Path(__file__).parent / 'runtime' / 'stop').exists(): time.sleep(.1)\n", encoding="utf-8"
            )
            (folder / "tracker.py").write_text(
                "from pathlib import Path\nimport time\n"
                "base = Path(__file__).parent\n"
                "while not (base / 'runtime' / 'stop').exists(): time.sleep(.1)\n"
                "(base / 'flushed').touch()\n", encoding="utf-8"
            )
            harness = (
                "import wellbeing_service as s; from pathlib import Path; import os; "
                "p=Path(os.environ['TEST_DIR']); s.RUNTIME_DIR=p/'runtime'; "
                "s.STATE_FILE=s.RUNTIME_DIR/'service-state.json'; s.LOCK_FILE=s.RUNTIME_DIR/'supervisor.lock'; "
                "s.STOP_FILE=s.RUNTIME_DIR/'stop'; s.SERVICES={'api':p/'api.py','tracker':p/'tracker.py'}; "
                "s.MIN_BACKOFF_SECONDS=1; s.supervise()"
            )
            env = dict(os.environ, TEST_DIR=str(folder), PYTHONDONTWRITEBYTECODE="1")
            with (folder / "supervisor.log").open("w", encoding="utf-8") as log:
                proc = subprocess.Popen([sys.executable, "-c", harness], cwd=root, env=env, stdout=log, stderr=log)
                try:
                    state_file = runtime / "service-state.json"
                    deadline = time.monotonic() + 18
                    while time.monotonic() < deadline:
                        if proc.poll() is not None:
                            self.fail("Supervisor exited early")
                        try:
                            state = json.loads(state_file.read_text(encoding="utf-8"))
                            if state["services"]["api"]["recent_restarts"] >= 1 and state["services"]["api"]["status"] == "running":
                                break
                        except (OSError, KeyError, json.JSONDecodeError):
                            pass
                        time.sleep(.2)
                    else:
                        self.fail("Service did not recover")
                    second = subprocess.run([sys.executable, "-c", harness], check=False, cwd=root, env=env, capture_output=True, timeout=5)
                    self.assertEqual(second.returncode, 0)
                    (runtime / "stop").touch()
                    proc.wait(timeout=20)
                    self.assertEqual(proc.returncode, 0)
                    self.assertTrue((folder / "flushed").exists())
                finally:
                    if proc.poll() is None:
                        (runtime / "stop").touch()
                        proc.wait(timeout=40)
