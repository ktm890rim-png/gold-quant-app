"""Plain-python test runner for gold-quant-app (pytest NOT required).

Discovers every ``test_*.py`` file in this directory, imports it, and
calls each module-level ``test_*`` function in name order. A test
passes when it returns without raising; any exception (including an
import error in the file itself) is a failure and is reported.

Usage:
    python3 tests/run_tests.py            # from the project root
    python3 /path/to/tests/run_tests.py   # from anywhere

Exit code: 0 when every test passes, 1 otherwise.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import traceback

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_TESTS_DIR)


def _load_module(path: str):
    """Import a test file by path under a unique module name."""
    stem = os.path.splitext(os.path.basename(path))[0]
    module_name = f"goldquant_tests.{stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def discover_test_files() -> list:
    """All test_*.py files next to this runner, sorted by name."""
    names = [
        name
        for name in os.listdir(_TESTS_DIR)
        if name.startswith("test_") and name.endswith(".py")
    ]
    return [os.path.join(_TESTS_DIR, name) for name in sorted(names)]


def run_file(path: str) -> tuple:
    """Run one test file; returns (passed, failed, [failure lines])."""
    label = os.path.basename(path)
    failures = []
    try:
        module = _load_module(path)
    except Exception:  # noqa: BLE001 - an import error fails the file
        failures.append(f"FAIL {label}: import error\n{traceback.format_exc()}")
        print(failures[-1])
        return 0, 1, failures

    tests = [
        (name, getattr(module, name))
        for name in sorted(dir(module))
        if name.startswith("test_") and callable(getattr(module, name))
    ]
    if not tests:
        failures.append(f"FAIL {label}: no test_* functions found")
        print(failures[-1])
        return 0, 1, failures

    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception:  # noqa: BLE001 - report and continue
            failed += 1
            line = f"FAIL {label}::{name}\n{traceback.format_exc()}"
            failures.append(line)
            print(line)
        else:
            passed += 1
            print(f"PASS {label}::{name}")
    return passed, failed, failures


def main() -> int:
    # Test modules resolve project imports relative to the project
    # root / tests dir; make both importable regardless of cwd.
    for path in (_PROJECT_ROOT, _TESTS_DIR):
        if path not in sys.path:
            sys.path.insert(0, path)

    files = discover_test_files()
    if not files:
        print(f"No test_*.py files found in {_TESTS_DIR}")
        return 1

    total_passed = 0
    total_failed = 0
    for path in files:
        passed, failed, _failures = run_file(path)
        total_passed += passed
        total_failed += failed

    total = total_passed + total_failed
    print(
        f"\n{total_passed}/{total} tests passed "
        f"across {len(files)} file(s); {total_failed} failed"
    )
    return 1 if total_failed else 0


if __name__ == "__main__":
    sys.exit(main())
