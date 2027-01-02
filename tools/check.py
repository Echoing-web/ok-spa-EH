"""Run the project's full local checks: unit tests, i18n consistency, strict docs build, and golden replay.

This is the commit / pull-request gate. During iteration run only related tests
with ``python run_tests.py <selector>`` (see run_tests.py --help).

Usage:
    python tools/check.py [-j N] [--changed] [--skip-docs] [--skip-i18n] [--skip-golden] [--golden-dir DIR]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(name: str, args: list[str]) -> int:
    print(f"\n==> {name}: {' '.join(args)}", flush=True)
    proc = subprocess.run(args, cwd=ROOT, env=os.environ.copy())
    if proc.returncode != 0:
        print(f"[FAILED] {name} exited with {proc.returncode}", file=sys.stderr)
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=0,
        help="parallel test worker count (default: 0 = auto CPU count up to 8; 1 = serial)",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="run only tests transitively affected by git changes instead of the full suite",
    )
    parser.add_argument("--skip-docs", action="store_true")
    parser.add_argument("--skip-i18n", action="store_true")
    parser.add_argument("--skip-golden", action="store_true")
    parser.add_argument(
        "--golden-dir",
        action="append",
        default=[],
        help="extra screenshot directory for tools/golden_replay.py (repeatable)",
    )
    args = parser.parse_args()

    test_cmd = [sys.executable, os.path.join("run_tests.py"), "-j", str(args.workers)]
    if args.changed:
        test_cmd.extend(["--changed", "--transitive"])

    steps: list[tuple[str, list[str]]] = [("unit tests", test_cmd)]

    if not args.skip_golden:
        golden_script = os.path.join("tools", "golden_replay.py")
        if os.path.isfile(os.path.join(ROOT, golden_script)):
            golden_cmd = [sys.executable, golden_script]
            for d in args.golden_dir:
                golden_cmd.extend(["--dir", d])
            steps.append(("golden screenshot replay", golden_cmd))

    if not args.skip_i18n:
        helper = os.path.join(
            ".agents", "skills", "ok-script-i18n", "scripts", "task_i18n_helper.py"
        )
        if os.path.isfile(os.path.join(ROOT, helper)):
            steps.append(
                ("i18n check", [sys.executable, helper, "check", "--i18n", "i18n"])
            )
        else:
            print(f"[skip] i18n helper not found: {helper}")
    if not args.skip_docs:
        steps.append(("docs build", [sys.executable, "-m", "mkdocs", "build", "--strict"]))

    for name, cmd in steps:
        rc = _run(name, cmd)
        if rc != 0:
            return rc
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
