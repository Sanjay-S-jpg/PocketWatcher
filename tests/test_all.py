"""Run all unit tests for ProdEstimator.

Usage:
    .\.venv\Scripts\python.exe tests\test_all.py
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TESTS_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main():
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir=str(TESTS_DIR), pattern="test_*.py", top_level_dir=str(PROJECT_ROOT))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    total = result.testsRun
    failed = len(result.failures)
    errors = len(result.errors)
    skipped = len(result.skipped)
    passed = total - failed - errors - skipped
    status = "ALL TESTS PASSED" if result.wasSuccessful() else "TESTS FAILED"

    print()
    print("=" * 42)
    print(f"  {status}")
    print("-" * 42)
    print(f"  Total   : {total}")
    print(f"  Passed  : {passed}")
    print(f"  Failed  : {failed}")
    print(f"  Errors  : {errors}")
    print(f"  Skipped : {skipped}")
    print("=" * 42)

    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
