import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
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

    def test_last_scheduled_slot_and_missed_detection(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        state_file = self.tmp_path / "state.json"

        # Before 1 PM -> previous slot is yesterday 9 PM.
        morning = datetime(2026, 12, 29, 10, 30, tzinfo=ist)
        self.assertEqual(
            run_local._last_scheduled_slot(morning),
            datetime(2026, 12, 28, 21, 0, tzinfo=ist),
        )
        state_file.write_text(
            json.dumps({"generated_at": "2026-12-28T21:01:10+05:30"}), encoding="utf-8"
        )
        missed, _, _ = run_local._is_slot_missed(morning, state_file)
        self.assertFalse(missed)

        # After 1 PM -> slot is today 1 PM -> missed if last check was yesterday 9 PM.
        afternoon = datetime(2026, 12, 29, 15, 0, tzinfo=ist)
        self.assertEqual(
            run_local._last_scheduled_slot(afternoon),
            datetime(2026, 12, 29, 13, 0, tzinfo=ist),
        )
        missed, _, _ = run_local._is_slot_missed(afternoon, state_file)
        self.assertTrue(missed)

        # After 9 PM -> slot is today 9 PM.
        night = datetime(2026, 12, 29, 22, 15, tzinfo=ist)
        self.assertEqual(
            run_local._last_scheduled_slot(night),
            datetime(2026, 12, 29, 21, 0, tzinfo=ist),
        )

    def test_if_missed_respects_boot_toggle(self):
        called = []
        with patch.object(run_local, "SYNC_LOG_PATH", self.log_path), patch.object(
            run_local, "LOCAL_TRACKER_ENABLED", True
        ), patch.object(run_local, "RUN_ON_BOOT_IF_MISSED", False), patch.object(
            run_local, "_run", lambda *a, **kw: called.append(a)
        ), patch("sys.argv", ["run_local.py", "--if-missed"]):
            self.assertEqual(run_local.main(), 0)
        self.assertEqual(called, [])

    def test_if_missed_skips_when_already_checked_after_slot(self):
        called = []
        with patch.object(run_local, "SYNC_LOG_PATH", self.log_path), patch.object(
            run_local, "LOCAL_TRACKER_ENABLED", True
        ), patch.object(run_local, "RUN_ON_BOOT_IF_MISSED", True), patch.object(
            run_local, "_is_slot_missed", lambda: (False, datetime.now().astimezone(), datetime.now().astimezone())
        ), patch.object(run_local, "_run", lambda *a, **kw: called.append(a)), patch(
            "sys.argv", ["run_local.py", "--if-missed"]
        ):
            self.assertEqual(run_local.main(), 0)
        self.assertEqual(called, [])

    def test_if_missed_skips_after_sync_if_remote_covered_slot(self):
        cmds = []
        checks = iter([
            (True, datetime.now().astimezone(), None),
            (False, datetime.now().astimezone(), datetime.now().astimezone()),
        ])

        def fake_run(cmd, timeout=180):
            cmds.append(cmd)
            if "rev-list" in cmd:
                return FakeProc(0, stdout="0\n")
            return FakeProc(0)

        with patch.object(run_local, "SYNC_LOG_PATH", self.log_path), patch.object(
            run_local, "LOCK_PATH", self.lock_path
        ), patch.object(run_local, "LOCAL_TRACKER_ENABLED", True), patch.object(
            run_local, "AUTO_SYNC_GITHUB", True
        ), patch.object(run_local, "RUN_ON_BOOT_IF_MISSED", True), patch.object(
            run_local, "_is_slot_missed", lambda: next(checks)
        ), patch.object(run_local, "_run", fake_run), patch(
            "sys.argv", ["run_local.py", "--if-missed"]
        ):
            self.assertEqual(run_local.main(), 0)

        self.assertFalse(any("main.py" in str(part) for cmd in cmds for part in cmd))


if __name__ == "__main__":
    unittest.main()
