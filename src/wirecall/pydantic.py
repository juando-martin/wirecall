# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
"""A converter for clients whose models are all pydantic.

It needs the extra ``wirecall[pydantic]``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Optional

import pydantic

from ._converter import BaseConverter
from ._pydantic import exclusions, validate_json
from ._sentinels import UNSET


class PydanticConverter(BaseConverter):
    """Leaves all conversion to ``pydantic.TypeAdapter``.

    Values are read with pydantic's rules, so ``"5"`` is accepted for an
    ``int`` unless the model is strict. The default `Converter` supports
    pydantic models too, with its own strict rules for everything else.

    Args:
        field_name: Turns the Python names of parameters into the ones of the
            API. The names of model fields come from their aliases.
        exclude_none: Whether to leave out every field that is ``None``.
    """

    def __init__(
        self,
        field_name: Optional[Callable[[str], str]] = None,
        *,
        exclude_none: bool = False,
    ) -> None:
        super().__init__(field_name)
        self.exclude_none = exclude_none
        self._adapters: dict[Any, pydantic.TypeAdapter[Any]] = {}

    def _adapter(self, tp: Any) -> pydantic.TypeAdapter[Any]:
        """Return the adapter of a type, built only once."""
        adapter = self._adapters.get(tp)
        if adapter is None:
            adapter = self._adapters[tp] = pydantic.TypeAdapter(tp)
        return adapter

    def check(self, tp: Any) -> None:
        """Check that pydantic can read a type.

        Raises:
            TypeError: It cannot.
        """
        try:
            self._adapter(tp)
        except pydantic.PydanticSchemaGenerationError as error:
            raise TypeError(str(error).splitlines()[0]) from error

    def unstructure(self, obj: Any, *, partial: bool = False) -> Any:
        """Dump a value as JSON data; a partial one without its unset fields."""
        if obj is UNSET:
            return None
        return self._adapter(type(obj)).dump_python(
            obj,
            exclude=exclusions(obj, False) or None,
            mode="json",
            by_alias=True,
            exclude_unset=partial,
            exclude_none=self.exclude_none and not partial,
        )

    def structure(self, data: Any, tp: Any) -> Any:
        """Validate JSON data as a type.

        Raises:
            StructureError: The data does not fit.
        """
        return validate_json(self._adapter(tp).validate_json, data, tp)
