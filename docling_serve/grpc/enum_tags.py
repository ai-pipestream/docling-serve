"""Enum tags of a gRPC request. A tag never becomes a default without an error."""

from collections.abc import Callable
from typing import Any, Optional, TypeVar

T = TypeVar("T")


def optional_enum(
    message: Any,
    field: str,
    mapper: Callable[[int], Optional[T]],
    parent: str = "",
) -> Optional[T]:
    """Map an optional enum field, or raise ``ValueError``.

    An omitted field and UNSPECIFIED (0) give None, so the default stays.
    ``parent`` is the path of ``message`` in the request, for the error text.
    """
    if not message.HasField(field):
        return None
    tag = getattr(message, field)
    if tag == 0:
        return None
    return _known_tag(message, field, tag, mapper, parent)


def repeated_enum(
    message: Any,
    field: str,
    mapper: Callable[[int], Optional[T]],
    parent: str = "",
) -> list[T]:
    """Map a repeated enum field, or raise ``ValueError``. No entry is skipped.

    UNSPECIFIED is an error here: the list has no default for one entry.
    """
    mapped = []
    for tag in getattr(message, field):
        if tag == 0:
            raise ValueError(f"{_path(parent, field)} contains UNSPECIFIED")
        mapped.append(_known_tag(message, field, tag, mapper, parent))
    return mapped


def _known_tag(
    message: Any,
    field: str,
    tag: int,
    mapper: Callable[[int], Optional[T]],
    parent: str,
) -> T:
    """Map a non-zero tag.

    A number the proto does not name is unknown. A tag the proto names but
    the installed docling does not have is unsupported. Both are errors.
    """
    mapped = mapper(tag)
    if mapped is not None:
        return mapped
    path = _path(parent, field)
    named = message.DESCRIPTOR.fields_by_name[field].enum_type.values_by_number.get(tag)
    if named is None:
        raise ValueError(f"{path} tag {tag} is unknown")
    raise ValueError(
        f"{path} {named.name} is not supported by the installed docling engine"
    )


def _path(parent: str, field: str) -> str:
    return f"{parent}.{field}" if parent else field
