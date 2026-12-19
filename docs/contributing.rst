Contributing
============

Set the project up with `uv <https://docs.astral.sh/uv/>`_, and run every check:

.. code-block:: shell

   uv sync --all-extras
   uv run python tools/check.py

``--all-pythons`` runs the tests on each supported version of Python.
``--petstore`` adds the tests against the real Petstore server, which need Podman or
Docker.

Releases
--------

Set the version in ``pyproject.toml``, run ``uv lock``, and date the entry in
``CHANGES.md``. Then push a tag such as ``v0.1.1``. GitHub Actions runs every
check, and publishes to PyPI if the tag matches the version. Then it creates the
release page on GitHub from the entry in ``CHANGES.md``.

Documentation
-------------

.. code-block:: shell

   uv run python tools/docs.py build
   uv run python tools/docs.py serve --port 8000

Each push to ``main`` publishes the pages on Read the Docs, as set up in
``.readthedocs.yaml``.

The build fails on any warning, and works without a network. The reference comes
from the docstrings, which follow the Google style. Types belong in the signature,
not in the text.

The Python examples in the guides are run by the tests. Code that prepares them
goes into a ``.. setup`` comment, which is not shown.

To refresh the list of links to the Python documentation, replace
``docs/_inventories/python.inv`` with https://docs.python.org/3/objects.inv.
