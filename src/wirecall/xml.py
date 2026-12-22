# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Juan Domingo Martín
"""Typed XML bodies, results and errors.

Nothing else of the library loads this module, and it needs only the standard
library.
"""

from ._xml import (
    Xml,
    XmlAttribute,
    XmlBody,
    XmlElement,
    XmlFlag,
    XmlRest,
    XmlText,
    dump_xml,
    load_xml,
    xml_model,
)

__all__ = [
    "Xml",
    "XmlAttribute",
    "XmlBody",
    "XmlElement",
    "XmlFlag",
    "XmlRest",
    "XmlText",
    "dump_xml",
    "load_xml",
    "xml_model",
]
