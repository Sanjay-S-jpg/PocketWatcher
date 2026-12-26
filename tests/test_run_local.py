import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import run_local


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestRunLocal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.lock_path = self.tmp_path / "test.lock"
        self.log_path = self.tmp_path / "sync.log"

    def tearDown(self):
        for handler in list(run_local.log.handlers):
            handler.close()
            run_local.log.removeHandler(handler)
        self.tmp.cleanup()

    def test_env_flag(self):
        with patch.dict(os.environ, {"TEST_FLAG": "0"}):
            self.assertFalse(run_local._env_flag("TEST_FLAG", True))
        with patch.dict(os.environ, {"TEST_FLAG": "true"}):
            self.assertTrue(run_local._env_flag("TEST_FLAG", False))
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(run_local._env_flag("MISSING_FLAG", True))

    def test_disabled_toggle_skips_run(self):
        called = []
        with patch.object(run_local, "SYNC_LOG_PATH", self.log_path), patch.object(
            run_local, "LOCAL_TRACKER_ENABLED", False
        ), patch.object(run_local, "_run", lambda *a, **kw: called.append(a)), patch(
            "sys.argv", ["run_local.py"]
        ):
            self.assertEqual(run_local.main(), 0)
        self.assertEqual(called, [])

    def test_lock_prevents_overlap_and_clears_stale_lock(self):
        with patch.object(run_local, "LOCK_PATH", self.lock_path):
            self.assertTrue(run_local._acquire_lock())
            self.assertFalse(run_local._acquire_lock())
            # Age the lock past stale threshold.
            old_time = time.time() - (run_local.LOCK_STALE_SECONDS + 10)
            os.utime(self.lock_path, (old_time, old_time))
            self.assertTrue(run_local._acquire_lock())
            run_local._release_lock()
            self.assertFalse(self.lock_path.exists())

    def test_no_sync_skips_git_commands(self):
        cmds = []

        def fake_run(cmd, timeout=180):
            cmds.append(cmd)
            return FakeProc(0)

        with patch.object(run_local, "SYNC_LOG_PATH", self.log_path), patch.object(
            run_local, "LOCK_PATH", self.lock_path
        ), patch.object(run_local, "BASE_DIR", self.tmp_path), patch.object(
            run_local, "STATE_DIR", self.tmp_path / "state"
        ), patch.object(run_local, "LOCAL_TRACKER_ENABLED", True), patch.object(
            run_local, "AUTO_SYNC_GITHUB", True
        ), patch.object(run_local, "_run", fake_run), patch(
            "sys.argv", ["run_local.py", "--no-sync"]
        ):
            self.assertEqual(run_local.main(), 0)

        self.assertEqual(len(cmds), 2)
        self.assertFalse(any(cmd[0] == "git" for cmd in cmds))
        self.assertTrue(str(cmds[0][1]).endswith("main.py"))
        self.assertTrue(str(cmds[1][1]).endswith("export_state.py"))


if __name__ == "__main__":
    unittest.main()
