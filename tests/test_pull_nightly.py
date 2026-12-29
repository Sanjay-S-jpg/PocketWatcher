import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pull_nightly


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestPullNightly(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.lock_path = self.tmp_path / "test.lock"
        self.log_path = self.tmp_path / "sync.log"

    def tearDown(self):
        for handler in list(pull_nightly.log.handlers):
            handler.close()
            pull_nightly.log.removeHandler(handler)
        self.tmp.cleanup()

    def test_disabled_toggle_skips_git(self):
        called = []
        with patch.object(pull_nightly, "SYNC_LOG_PATH", self.log_path), patch.object(
            pull_nightly, "AUTO_PULL_ENABLED", False
        ), patch.object(pull_nightly, "_run", lambda *a, **kw: called.append(a)):
            self.assertEqual(pull_nightly.main(), 0)
        self.assertEqual(called, [])

    def test_env_flag_override(self):
        called = []
        with patch.dict(os.environ, {"AUTO_PULL_ENABLED": "0"}), patch.object(
            pull_nightly, "SYNC_LOG_PATH", self.log_path
        ), patch.object(pull_nightly, "AUTO_PULL_ENABLED", True), patch.object(
            pull_nightly, "_run", lambda *a, **kw: called.append(a)
        ):
            self.assertEqual(pull_nightly.main(), 0)
        self.assertEqual(called, [])

    def test_already_up_to_date_skips_merge(self):
        cmds = []

        def fake_run(cmd, timeout=90):
            cmds.append(cmd)
            if "rev-list" in cmd:
                return FakeProc(0, stdout="0\n")
            return FakeProc(0)

        with patch.object(pull_nightly, "SYNC_LOG_PATH", self.log_path), patch.object(
            pull_nightly, "LOCK_PATH", self.lock_path
        ), patch.object(pull_nightly, "AUTO_PULL_ENABLED", True), patch.object(
            pull_nightly, "_run", fake_run
        ):
            self.assertEqual(pull_nightly.main(), 0)
        self.assertEqual(len(cmds), 2)
        self.assertEqual(cmds[0][:3], ["git", "fetch", "origin"])
        self.assertEqual(cmds[1][:3], ["git", "rev-list", "--count"])

    def test_fast_forwards_when_behind(self):
        cmds = []

        def fake_run(cmd, timeout=90):
            cmds.append(cmd)
            if "rev-list" in cmd:
                return FakeProc(0, stdout="3\n")
            return FakeProc(0)

        with patch.object(pull_nightly, "SYNC_LOG_PATH", self.log_path), patch.object(
            pull_nightly, "LOCK_PATH", self.lock_path
        ), patch.object(pull_nightly, "AUTO_PULL_ENABLED", True), patch.object(
            pull_nightly, "_run", fake_run
        ):
            self.assertEqual(pull_nightly.main(), 0)
        self.assertEqual(cmds[2], ["git", "merge", "--ff-only", "origin/main"])

    def test_lock_prevents_overlap_and_clears_stale(self):
        with patch.object(pull_nightly, "LOCK_PATH", self.lock_path):
            self.assertTrue(pull_nightly._acquire_lock())
            self.assertFalse(pull_nightly._acquire_lock())
            old_time = time.time() - (pull_nightly.LOCK_STALE_SECONDS + 10)
            os.utime(self.lock_path, (old_time, old_time))
            self.assertTrue(pull_nightly._acquire_lock())
            pull_nightly._release_lock()
            self.assertFalse(self.lock_path.exists())


if __name__ == "__main__":
    unittest.main()
