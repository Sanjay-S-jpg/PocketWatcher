"""Nightly git-pull wrapper for keeping this repo synced with GitHub.

Quick ON/OFF toggle (edit the value below anytime):
  - AUTO_PULL_ENABLED = True   -> pull latest changes from origin/main
    AUTO_PULL_ENABLED = False  -> do nothing and exit immediately

Optional environment variable override:
  AUTO_PULL_ENABLED=0 (or false/no/off) skips the run without editing this file.
"""

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# === ON / OFF TOGGLE ===
AUTO_PULL_ENABLED = True
# =======================

BASE_DIR = Path(__file__).resolve().parent
SYNC_LOG_PATH = BASE_DIR / "local_sync.log"
LOCK_PATH = Path(tempfile.gettempdir()) / "prodestimator_local_run.lock"
LOCK_STALE_SECONDS = 30 * 60

log = logging.getLogger("nightly_pull")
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


def _run(cmd, timeout=90):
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


def _pull_latest():
    fetch = _run(["git", "fetch", "origin", "main"], timeout=60)
    if fetch.returncode != 0:
        log.warning("nightly pull: git fetch failed (offline or auth issue): %s", fetch.stderr.strip())
        return False

    behind = _run(["git", "rev-list", "--count", "HEAD..origin/main"], timeout=30)
    if behind.returncode == 0 and behind.stdout.strip() == "0":
        log.info("nightly pull: already up to date with origin/main")
        return True

    ff = _run(["git", "merge", "--ff-only", "origin/main"], timeout=60)
    if ff.returncode == 0:
        log.info("nightly pull: fast-forwarded to latest origin/main")
        return True

    rebase = _run(["git", "pull", "--rebase", "--autostash", "origin", "main"], timeout=90)
    if rebase.returncode == 0:
        log.info("nightly pull: rebased cleanly onto origin/main")
        return True

    _run(["git", "rebase", "--abort"], timeout=30)
    log.warning("nightly pull: could not sync from origin/main (aborted rebase): %s", rebase.stderr.strip())
    return False


def main():
    setup_logging()

    if not _env_flag("AUTO_PULL_ENABLED", AUTO_PULL_ENABLED):
        log.info("AUTO_PULL_ENABLED is False - skipping nightly pull")
        return 0

    if shutil.which("git") is None:
        log.warning("git not found on PATH - skipping nightly pull")
        return 0

    if not _acquire_lock():
        log.info("Another sync/check is already running - skipping nightly pull")
        return 0

    try:
        log.info("=== Nightly git pull started ===")
        ok = _pull_latest()
        log.info("=== Nightly git pull finished (ok=%s) ===", ok)
        return 0 if ok else 1
    except subprocess.TimeoutExpired as exc:
        log.error("nightly pull timed out: %s", exc.cmd)
        return 1
    except Exception as exc:
        log.exception("Unexpected error in nightly pull: %s", exc)
        return 1
    finally:
        _release_lock()


if __name__ == "__main__":
    sys.exit(main())
