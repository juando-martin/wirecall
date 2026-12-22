# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The public signatures, as seen by mypy and pyright in strict mode."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent / "typing"
BAD = HERE / "bad_client.py"


def expected_lines():
    return {
        i for i, line in enumerate(BAD.read_text().splitlines(), 1) if "# error" in line
    }


def run(*command):
    return subprocess.run(
        command, capture_output=True, text=True, cwd=HERE.parent.parent
    )


def mypy(path):
    return run(
        sys.executable,
        "-m",
        "mypy",
        "--strict",
        "--disable-error-code=empty-body",
        "--no-error-summary",
        str(path),
    )


def pyright(path):
    return json.loads(
        run("pyright", "--pythonpath", sys.executable, "--outputjson", str(path)).stdout
    )


def test_mypy_accepts_the_good_client():
    result = mypy(HERE / "good_client.py")
    assert result.returncode == 0, result.stdout


def test_mypy_reports_the_mistakes():
    found = {
        int(n) for n in re.findall(r"bad_client\.py:(\d+): error", mypy(BAD).stdout)
    }
    assert found == expected_lines()


needs_pyright = pytest.mark.skipif(
    not shutil.which("pyright"), reason="pyright is not installed"
)


@needs_pyright
def test_pyright_accepts_the_good_client():
    report = pyright(HERE / "good_client.py")
    assert (
        report["generalDiagnostics"] == [] and report["summary"]["filesAnalyzed"] == 1
    )


@needs_pyright
def test_pyright_reports_the_mistakes():
    report = pyright(BAD)
    assert {
        d["range"]["start"]["line"] + 1 for d in report["generalDiagnostics"]
    } >= expected_lines()
    wrong = {
        d["range"]["start"]["line"] + 1 for d in report["generalDiagnostics"]
    } - expected_lines()
    assert wrong == set(), report
