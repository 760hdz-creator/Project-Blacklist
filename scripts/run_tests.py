#!/usr/bin/env python3
"""Run every scripts/test_*.py (synthetic data only, no game files needed).

    .venv/Scripts/python -I scripts/run_tests.py [-k SUBSTRING]

Each test file runs in its own interpreter under -I, the way the tools are run.
Exit code 0 when all pass, 1 otherwise.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-k", default="", help="only test files whose name contains this")
    args = ap.parse_args(argv)
    here = Path(__file__).resolve().parent
    tests = sorted(p for p in here.glob("test_*.py") if args.k in p.name)
    if not tests:
        print("no test files matched", file=sys.stderr)
        return 1
    failed = []
    for path in tests:
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, "-I", str(path)], capture_output=True, text=True,
                              cwd=here.parent)
        dt = time.perf_counter() - t0
        ok = proc.returncode == 0
        print(f"{'PASS' if ok else 'FAIL'}  {path.name:<28} {dt:6.2f} s")
        if not ok:
            failed.append(path.name)
            tail = (proc.stdout + proc.stderr).strip().splitlines()[-25:]
            print("\n".join("      " + line for line in tail))
    print(f"{len(tests) - len(failed)}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
