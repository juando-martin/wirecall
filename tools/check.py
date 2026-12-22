#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Run every check of the project, as a CI server would.

Use ``uv run python tools/check.py``. Add ``--all-pythons`` to run the tests on
each supported version of Python, and ``--petstore`` to include the tests that
start a container.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ("3.11", "3.12", "3.13", "3.14")
CODE = ("src", "tests", "examples", "tools", "docs")


def run(name: str, command: list[str], env: dict[str, str]) -> tuple[str, int, str]:
    """Run one check and return its name, exit status and output."""
    result = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return name, result.returncode, result.stdout


def main() -> int:
    """Run the checks side by side and report the ones that fail."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-pythons", action="store_true")
    parser.add_argument("--petstore", action="store_true")
    args = parser.parse_args()
    python = [sys.executable, "-m"]
    tests = [*python, "pytest", "-q", "-n", "2"]
    if not args.petstore:
        tests += ["-m", "not petstore"]
    with tempfile.TemporaryDirectory() as temp:
        checks = [
            ("lint", [*python, "ruff", "check", "."], {}),
            ("format", [*python, "ruff", "format", "--check", *CODE], {}),
            ("mypy", [*python, "mypy"], {}),
            ("pyright", [*python, "pyright", "--pythonpath", sys.executable], {}),
            ("tests", tests, {}),
        ]
        if (ROOT / "docs" / "conf.py").exists():
            build = [sys.executable, "tools/docs.py", "build", "--output", f"{temp}/h"]
            checks.append(("docs", build, {}))
        if args.all_pythons:
            for version in VERSIONS:
                command = ["uv", "run", "-q", "--all-extras", "--python", version]
                env = {"UV_PROJECT_ENVIRONMENT": str(ROOT / ".venvs" / version)}
                checks.append(
                    (f"tests {version}", [*command, "python", "-m", *tests[2:]], env)
                )
        with ThreadPoolExecutor(len(checks)) as pool:
            results = list(pool.map(lambda check: run(*check), checks))
    failed = 0
    for name, status, output in results:
        print(f"{'ok    ' if status == 0 else 'FAILED'} {name}")
        if status:
            failed += 1
            print(output)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
