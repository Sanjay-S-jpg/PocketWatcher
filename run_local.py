"""Local price-check wrapper that syncs with GitHub Pages state.

Quick ON/OFF switches (edit the values below anytime):
  - LOCAL_TRACKER_ENABLED = True  -> run local scheduled checks
    LOCAL_TRACKER_ENABLED = False -> do nothing and exit immediately
  - AUTO_SYNC_GITHUB = True       -> git pull before checking, git commit+push after
    AUTO_SYNC_GITHUB = False      -> keep readings local only (website won't update)
  - RUN_ON_BOOT_IF_MISSED = True  -> catch up after PC startup if 1 PM or 9 PM was missed
    RUN_ON_BOOT_IF_MISSED = False -> skip catch-up runs on startup

Optional command-line overrides:
  python run_local.py --no-sync   -> run a check locally without pulling/pushing
  python run_local.py --if-missed -> only run if the latest 1 PM / 9 PM slot was missed
"""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

# === ON / OFF TOGGLES ===
LOCAL_TRACKER_ENABLED = True
AUTO_SYNC_GITHUB = True
RUN_ON_BOOT_IF_MISSED = True
# ========================

MISSED_CHECK_HOURS = (13, 21)  # 1:00 PM and 9:00 PM local time

BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = BASE_DIR / "state"
SYNC_LOG_PATH = BASE_DIR / "local_sync.log"
LOCK_PATH = Path(tempfile.gettempdir()) / "prodestimator_local_run.lock"
LOCK_STALE_SECONDS = 30 * 60

STATE_FILES = (
    "state/prices.db",
    "state/tracker.log",
    "state/state.json",
    "products.csv",
)

log = logging.getLogger("local_sync")
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def setup_logging():
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    log.setLevel(logging.INFO)
    log.handlers.clear()

    file_handler = logging.FileHandler(SYNC_LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)

    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        log.addHandler(stream_handler)


def _env_flag(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _run(cmd, timeout=180):
    return subprocess.run(
        cmd,
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_SUBPROCESS_FLAGS,
    )


def _git_available():
    return shutil.which("git") is not None


def _acquire_lock():
    if LOCK_PATH.exists():
        age = time.time() - LOCK_PATH.stat().st_mtime
        if age < LOCK_STALE_SECONDS:
            return False
        log.warning("Removing stale lock file (age=%.0fs)", age)
        LOCK_PATH.unlink(missing_ok=True)
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        return True
    except FileExistsError:
        return False


def _release_lock():
    LOCK_PATH.unlink(missing_ok=True)


def _copy_if_exists(src, dst):
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _git_pull_before_run():
    fetch = _run(["git", "fetch", "origin", "main"], timeout=60)
    if fetch.returncode != 0:
        log.warning("git fetch failed (offline or auth issue): %s", fetch.stderr.strip())
        return False

    behind = _run(["git", "rev-list", "--count", "HEAD..origin/main"], timeout=30)
    if behind.returncode == 0 and behind.stdout.strip() == "0":
        log.info("Already up to date with origin/main")
        return True

    # Try fast-forward first (never rewrites history).
    ff = _run(["git", "merge", "--ff-only", "origin/main"], timeout=60)
    if ff.returncode == 0:
        log.info("Fast-forwarded to latest origin/main")
        return True

    # Fall back to rebase with autostash if local commits diverged.
    rebase = _run(["git", "pull", "--rebase", "--autostash", "origin", "main"], timeout=90)
    if rebase.returncode == 0:
        log.info("Rebased cleanly onto origin/main")
        return True

    _run(["git", "rebase", "--abort"], timeout=30)
    log.warning("Could not sync from origin/main (aborted rebase): %s", rebase.stderr.strip())
    return False


def _git_push_after_run():
    existing = [rel for rel in STATE_FILES if (BASE_DIR / rel).exists()]
    if not existing:
        log.warning("No state files found to sync")
        return False

    add = _run(["git", "add", "-f", "--", *existing], timeout=30)
    if add.returncode != 0:
        log.error("git add failed: %s", add.stderr.strip())
        return False

    diff = _run(["git", "diff", "--cached", "--quiet", "--", *existing], timeout=30)
    if diff.returncode == 0:
        log.info("No state changes to commit")
        return True

    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M IST")
    commit = _run(
        ["git", "commit", "-m", f"chore: local price check {stamp}", "--", *existing],
        timeout=30,
    )
    if commit.returncode != 0:
        log.error("git commit failed: %s", commit.stderr.strip())
        return False

    push = _run(["git", "push", "origin", "HEAD:main"], timeout=90)
    if push.returncode == 0:
        log.info("Pushed updated state to origin/main")
        return True

    log.error(
        "git push failed (commit kept locally for next sync): %s",
        push.stderr.strip(),
    )
    return False


def _last_scheduled_slot(now=None):
    current = (now or datetime.now().astimezone()).astimezone()
    candidates = [
        current.replace(hour=hour, minute=0, second=0, microsecond=0)
        for hour in MISSED_CHECK_HOURS
    ]
    past = [slot for slot in candidates if slot <= current]
    if past:
        return max(past)
    yesterday = current - timedelta(days=1)
    return yesterday.replace(hour=max(MISSED_CHECK_HOURS), minute=0, second=0, microsecond=0)


def _last_check_time(state_path=None):
    path = state_path or (STATE_DIR / "state.json")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = (data.get("generated_at") or "").strip()
        if not raw:
            return None
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return parsed.astimezone()
    except (OSError, ValueError, TypeError):
        return None


def _is_slot_missed(now=None, state_path=None):
    slot = _last_scheduled_slot(now)
    last = _last_check_time(state_path)
    return (last is None or last < slot), slot, last


def main():
    parser = argparse.ArgumentParser(description="Run local price check and sync to GitHub Pages.")
    parser.add_argument("--no-sync", action="store_true", help="Skip git pull/push for this run.")
    parser.add_argument(
        "--if-missed",
        action="store_true",
        help="Only run if the latest scheduled slot (1 PM / 9 PM) was missed.",
    )
    args = parser.parse_args()

    setup_logging()

    enabled = _env_flag("LOCAL_TRACKER_ENABLED", LOCAL_TRACKER_ENABLED)
    if not enabled:
        log.info("LOCAL_TRACKER_ENABLED is False - skipping run")
        return 0

    if args.if_missed:
        catchup_enabled = _env_flag("RUN_ON_BOOT_IF_MISSED", RUN_ON_BOOT_IF_MISSED)
        if not catchup_enabled:
            log.info("RUN_ON_BOOT_IF_MISSED is False - skipping catch-up run")
            return 0
        missed, slot, last = _is_slot_missed()
        if not missed:
            log.info("Latest slot %s already checked at %s - skipping catch-up run", slot.isoformat(timespec="minutes"), last.isoformat(timespec="minutes"))
            return 0

    sync_enabled = (not args.no_sync) and _env_flag("AUTO_SYNC_GITHUB", AUTO_SYNC_GITHUB)
    if sync_enabled and not _git_available():
        log.warning("git not found on PATH - running without GitHub sync")
        sync_enabled = False

    if not _acquire_lock():
        log.info("Another local price check is already running - skipping")
        return 0

    try:
        log.info("=== Local price check started (sync=%s, if_missed=%s) ===", sync_enabled, args.if_missed)

        if sync_enabled:
            _git_pull_before_run()
            if args.if_missed:
                missed, slot, last = _is_slot_missed()
                if not missed:
                    log.info(
                        "Latest slot %s already covered after sync (%s) - skipping catch-up run",
                        slot.isoformat(timespec="minutes"),
                        last.isoformat(timespec="minutes"),
                    )
                    return 0

        # Continue from the shared state DB so history stays consistent.
        _copy_if_exists(STATE_DIR / "prices.db", BASE_DIR / "prices.db")
        _copy_if_exists(STATE_DIR / "tracker.log", BASE_DIR / "tracker.log")

        check = _run([sys.executable, str(BASE_DIR / "main.py")], timeout=600)
        if check.returncode != 0:
            log.warning("main.py exited with code %s: %s", check.returncode, check.stderr.strip())
        else:
            log.info("main.py completed")

        export = _run(
            [sys.executable, str(BASE_DIR / "export_state.py"), str(STATE_DIR / "state.json")],
            timeout=180,
        )
        if export.returncode != 0:
            log.error("export_state.py failed: %s", export.stderr.strip())
            return 1
        log.info("Exported state/state.json")

        _copy_if_exists(BASE_DIR / "prices.db", STATE_DIR / "prices.db")
        _copy_if_exists(BASE_DIR / "tracker.log", STATE_DIR / "tracker.log")

        if sync_enabled:
            _git_push_after_run()

        log.info("=== Local price check finished ===")
        return 0
    except subprocess.TimeoutExpired as exc:
        log.error("Step timed out: %s", exc.cmd)
        return 1
    except Exception as exc:
        log.exception("Unexpected error in local wrapper: %s", exc)
        return 1
    finally:
        _release_lock()


if __name__ == "__main__":
    sys.exit(main())
