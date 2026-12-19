# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""A converter for authors who already use cattrs.

It needs the extra ``wirecall[cattrs]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Optional

import cattrs
from cattrs.preconf.json import make_converter

from ._converter import BaseConverter, StructureError


class CattrsConverter(BaseConverter):
    """Wraps a ``cattrs.Converter``, with all its hooks.

    Args:
        converter: The converter to use. By default it is the one that cattrs
            configures for JSON.
        field_name: Turns the Python names of parameters into the ones of the
            API. The names of model fields are up to cattrs.
    """

    def __init__(
        self,
        converter: Optional[cattrs.Converter] = None,
        field_name: Optional[Callable[[str], str]] = None,
    ) -> None:
        super().__init__(field_name)
        self.converter = converter if converter is not None else make_converter()

    def check(self, tp: Any) -> None:
        """Check that cattrs has a way to read a type.

        Raises:
            TypeError: It has none.
        """
        try:
            self.converter.get_structure_hook(tp)
        except cattrs.StructureHandlerNotFoundError as error:
            raise TypeError(str(error)) from error

    def unstructure(self, obj: Any, *, partial: bool = False) -> Any:
        """Turn a value into JSON data. cattrs does not know partial updates."""
        return self.converter.unstructure(obj)

    def structure(self, data: Any, tp: Any) -> Any:
        """Build an instance of a type.

        Raises:
            StructureError: The data does not fit.
        """
        try:
            return self.converter.structure(data, tp)
        except cattrs.BaseValidationError as error:
            raise StructureError("; ".join(cattrs.transform_error(error))) from error
        except (ValueError, TypeError, KeyError) as error:
            raise StructureError(f"{type(error).__name__}: {error}") from error
