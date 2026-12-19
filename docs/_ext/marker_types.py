# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""Show ``Form[str]`` in signatures, as authors write it.

To Sphinx it is ``Annotated[str, FormParam()]``, which is long and does not
link. Options of a marker are left out, and ``PathParam`` shows the plain type,
because there is no alias for it.
"""

import re

ANNOTATED = re.compile(
    r"~?(?:typing\.)?Annotated\[((?:[^\[\],]|\[(?:[^\[\]]|\[[^\]]*\])*\])+), "
    r"~?(?:\w+\.)*(\w+)Param\([^()]*\)\]"
)


def shorten(text):
    """Replace every marked type in a signature."""

    def name(match):
        if match[2] == "Path":
            return match[1]
        return f"~wirecall.{match[2]}[{match[1]}]"

    return ANNOTATED.sub(name, text) if text else text


def process_signature(app, what, name, obj, options, signature, result):
    """Shorten the marked types of one signature."""
    return shorten(signature), shorten(result)


def resolve_name(app, env, node, content):
    """Link names that Sphinx does not find by itself.

    Aliases such as ``Form`` are listed as data, but a signature asks for a
    class. Docstrings name public objects without the package, as in
    ``Response.wait``.
    """
    if node.get("refdomain") != "py":
        return None
    target = node["reftarget"]
    short = re.sub(r"^wirecall\.(_\w+\.)?", "", target)
    domain = env.get_domain("py")
    for name in (target, f"wirecall.{short}"):
        if name in domain.objects:
            node["reftarget"] = name
            return domain.resolve_xref(
                env, node["refdoc"], app.builder, "obj", name, node, content
            )
    return None


def setup(app) -> dict:
    """Connect the handlers."""
    app.connect("autodoc-process-signature", process_signature)
    app.connect("missing-reference", resolve_name)
    return {"version": "1", "parallel_read_safe": True}
