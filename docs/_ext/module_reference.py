# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Discover remaining modules for internal reference generation."""

import importlib
import re
from pathlib import Path

from docutils import nodes
from docutils.statemachine import StringList
from sphinx.util.docutils import SphinxDirective

PACKAGES = ("wirecall", "wirecall.openapi", "wirecall.xml")
ELSEWHERE = {"wirecall.pydantic", "wirecall.cattrs", "wirecall.openapi", "wirecall.xml"}


def public_members(module):
    """Return the names that the page of the public API describes already."""
    members = vars(importlib.import_module(module))
    packages = [importlib.import_module(n) for n in PACKAGES]
    return sorted(
        name
        for package in packages
        for name in package.__all__
        if name in members and members[name] is getattr(package, name)
    )


class RemainingModules(SphinxDirective):
    """Render modules not documented on another page."""

    def run(self):
        """Expand source module names into autodoc directives."""
        source = Path(self.env.srcdir)
        package = source.parent / "src" / "wirecall"
        documented = set(ELSEWHERE)
        for page in source.glob("*.rst"):
            self.env.note_dependency(str(page))
            documented.update(
                re.findall(
                    r"^\.\. automodule:: ([\w.]+)",
                    page.read_text(),
                    re.MULTILINE,
                )
            )
        lines = []
        for path in sorted(package.rglob("*.py")):
            if path.name == "__main__.py":
                continue
            parts = path.relative_to(package.parent).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            module = ".".join(parts)
            if module not in documented:
                lines.append(f".. automodule:: {module}")
                if path.name != "__init__.py":
                    lines.append("   :members:")
                    public = public_members(module)
                    if public:
                        lines.append(f"   :exclude-members: {', '.join(public)}")
                lines.append("")
        container = nodes.container()
        self.state.nested_parse(
            StringList(lines, source=str(source / "internals.rst")),
            self.content_offset,
            container,
        )
        return container.children


def setup(app) -> dict:
    """Register automatic internal module reference discovery."""
    app.add_directive("wirecall-modules", RemainingModules)
    return {"version": "1", "parallel_read_safe": True}
