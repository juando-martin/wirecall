# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""What the package contains, imports and documents."""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import wirecall

ROOT = Path(__file__).parent.parent
SOURCES = sorted((ROOT / "src" / "wirecall").rglob("*.py"))


def test_all_is_complete():
    for name in wirecall.__all__:
        assert getattr(wirecall, name) is not None, name
    assert len(set(wirecall.__all__)) == len(wirecall.__all__)


def test_only_the_backend_imports_httpx():
    users = {
        p.parent.name
        for p in SOURCES
        if re.search(r"^\s*(import|from) httpx2?\b", p.read_text(), re.M)
    }
    assert users == {"backends"}


def test_extras_stay_optional():
    script = """
import socket, sys
class Blocked:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("pydantic", "cattrs", "attrs"):
            raise ImportError("blocked " + name)
sys.meta_path.insert(0, Blocked())
def refuse(*args): raise AssertionError("connected while importing")
socket.socket.connect = refuse
import wirecall, wirecall.testing
from dataclasses import dataclass
@dataclass
class A: x: int
assert wirecall.Converter().structure({"x": 1}, A) == A(1)
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        env={**os.environ, "NETRC": "/nonexistent"},
    )


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.stem)
def test_everything_has_a_docstring(path):
    """Internal code needs one too; ruff looks only at public names."""
    tree = ast.parse(path.read_text())
    missing = [] if ast.get_docstring(tree) else ["module"]

    def look(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef)):
                special = child.name.startswith("__") and child.name.endswith("__")
                overload = any(
                    getattr(d, "id", "") == "overload" for d in child.decorator_list
                )
                setter = any(
                    getattr(d, "attr", "") == "setter" for d in child.decorator_list
                )
                reference = path.name == "_stubs.py" and child.name in (
                    "_ellipsis",
                    "_not_implemented",
                )
                if setter or reference:
                    continue  # the getter has it; a reference must stay empty
                if not special and not overload and not ast.get_docstring(child):
                    missing.append(f"{path.name}:{child.lineno} {prefix}{child.name}")
                if isinstance(child, ast.ClassDef):
                    look(child, f"{child.name}.")
            elif isinstance(child, (ast.If, ast.Try)):
                look(child, prefix)

    look(tree)
    assert not missing
