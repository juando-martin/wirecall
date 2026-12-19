# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""The version of the library."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("wirecall")
except PackageNotFoundError:
    __version__ = "0"
