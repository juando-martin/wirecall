# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Offline Sphinx configuration; building opens no connection."""

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "docs" / "_ext"))

project = "wirecall"
copyright = "2026, Juan Domingo Martín"
release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
    "sphinx.ext.intersphinx",
    "marker_types",
    "module_reference",
]
html_theme = "classic"
html_static_path = ["_static"]
html_css_files = ["layout.css"]
exclude_patterns = ["_build"]
default_role = "py:obj"
nitpicky = True
nitpick_ignore_regex = [
    # Type variables have no page to link to.
    (r"py:.*", r"(cattrs|pydantic)\..*"),
    (r"py:(class|obj)", r"(.*\.)?(C|P|R|S|T|P\.args|P\.kwargs)"),
    (r"py:(class|obj)", r"(.*\.)?(Service|(Async|Base)?Client|Response)(T|Co)"),
]
intersphinx_mapping = {
    "python": ("https://docs.python.org/3", "_inventories/python.inv")
}
autodoc_member_order = "bysource"
autodoc_typehints = "signature"
autodoc_typehints_format = "short"
autodoc_preserve_defaults = True
python_use_unqualified_type_names = True
python_maximum_signature_line_length = 88
napoleon_google_docstring = True
napoleon_numpy_docstring = False
napoleon_use_ivar = True
