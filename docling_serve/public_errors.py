import builtins
import gc
import logging
import traceback
from collections import ChainMap, UserDict, UserList, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from importlib.metadata import PackageNotFoundError
from itertools import chain, islice
from types import MappingProxyType, MemberDescriptorType
from urllib.parse import quote

from fastapi.exceptions import ValidationException
from pydantic import ValidationError
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_log = logging.getLogger(__name__)

_WITHHELD = "<text withheld: linked to a validation error>"
_NOTES_WITHHELD = "<notes withheld: linked to a validation error>"
_STR_FAILED = "<exception str() failed>"
_NOTES_FAILED = "<exception notes failed>"
_GROUP_TOO_DEEP = "<group not shown: nested too deep>"
# The interpreter prints groups to this depth.
_MAX_GROUP_DEPTH = 10
# Cap object-graph inspection so huge or self-generating wrappers fail closed quickly.
_MAX_WALK_OBJECTS = 50_000
_VALIDATION_ERRORS = (ValidationError, ValidationException)
# The interpreter reads these from an error to print it: from any error, and
# from an error of one of these classes.
_PRINTED_FROM = frozenset(
    {
        "__getattribute__",
        "__class__",
        "__cause__",
        "__context__",
        "__suppress_context__",
        "__traceback__",
        "__notes__",
    }
)
_PRINTED_FROM_CLASS: tuple[tuple[type[BaseException], frozenset[str]], ...] = (
    (BaseExceptionGroup, frozenset({"exceptions"})),
    (
        SyntaxError,
        frozenset(
            {
                "msg",
                "filename",
                "lineno",
                "end_lineno",
                "text",
                "offset",
                "end_offset",
                "_metadata",
            }
        ),
    ),
    (ImportError, frozenset({"name", "name_from"})),
    (NameError, frozenset({"name"})),
    (AttributeError, frozenset({"name", "obj"})),
)
_LEAF_TYPES = frozenset({str, int, float, bool, bytes, type(None)})

# A metaclass can replace both of these.
_CLASS_DICT = vars(type)["__dict__"].__get__
_CLASS_MRO = vars(type)["__mro__"].__get__
_EXC_ARGS = vars(BaseException)["args"].__get__
_EXC_CAUSE = vars(BaseException)["__cause__"].__get__
_EXC_CONTEXT = vars(BaseException)["__context__"].__get__
_EXC_DICT = vars(BaseException)["__dict__"].__get__
_EXC_TRACEBACK = vars(BaseException)["__traceback__"].__get__
_EXC_SUPPRESS = vars(BaseException)["__suppress_context__"].__get__
_GROUP_EXCEPTIONS = vars(BaseExceptionGroup)["exceptions"].__get__


def public_error_text(exc: BaseException) -> str:
    """Return the text of ``exc`` without the input it rejected.

    ``str(ValidationError)`` quotes the input, which can hold credentials. The
    text here has the location, message and type of each error, which are the
    parts the REST validation handler returns.

    Another error can copy that text or the input, in a form that no search
    finds. If a validation error is a cause, a context, a group member, an
    argument, a note or an attribute of ``exc``, the text of ``exc`` is withheld.
    This function does not raise.
    """
    if isinstance(exc, ValidationError):
        return _validation_text(exc)
    if has_validation_error(exc):
        return _WITHHELD
    return _text(str, exc)


def public_traceback(exc: BaseException) -> str:
    """Format ``exc``, its causes and its group members without rejected input.

    If a validation error is one of them, the text and the notes of the other
    errors are withheld: only their type and frames are printed. The source
    line of a frame still shows a message that is a literal in the code.
    """
    return _format_chain(exc, set(), has_validation_error(exc))


def format_withheld_traceback(exc: BaseException) -> str:
    """Format ``exc`` with non-validation error text and notes already withheld."""
    return _format_chain(exc, set(), True)


def public_exception_details(exc: BaseException) -> tuple[str, str]:
    """Return ``(text, stacktrace)`` for ``exc`` with a single validation walk."""
    linked = has_validation_error(exc)
    if isinstance(exc, ValidationError):
        text = _validation_text(exc)
    elif linked:
        text = _WITHHELD
    else:
        text = _text(str, exc)
    if linked:
        stacktrace = _format_chain(exc, set(), True)
    else:
        stacktrace = "".join(traceback.format_exception(exc))
    return text, stacktrace


def has_validation_error(exc: BaseException) -> bool:
    """Tell whether ``exc`` is or holds a validation error of Pydantic or FastAPI.

    A context is included when ``raise ... from None`` hides it: the text of
    the new error can still quote it. The arguments, attributes and notes are
    included, also inside standard containers: an error can print them. An error
    that cannot be read, that exceeds the walk budget, or whose class replaces
    what is printed counts as holding one.
    """
    seen: dict[int, object] = {}  # Keeps each object, so that no id is used again.
    pending: list[object] = [exc]
    budget = _MAX_WALK_OBJECTS
    leaf_types = _LEAF_TYPES
    validation_errors = _VALIDATION_ERRORS
    try:
        while pending:
            current = pending.pop()
            if type(current) in leaf_types:
                continue
            if isinstance(current, validation_errors):
                return True
            if isinstance(current, BaseException) and _replaces_what_is_printed(
                type(current)
            ):
                return True
            obj_id = id(current)
            if obj_id not in seen:
                seen[obj_id] = current
                # Count what is collected, not what is checked: an iterator can
                # be endless, and a container can make new containers.
                before = len(pending)
                pending.extend(islice(_held_by(current), budget + 1))
                budget -= len(pending) - before
                if budget < 0:
                    return True
    except Exception:
        return True
    return False


def _fields_of(cls: type) -> tuple[Callable[[object], object], ...]:
    """Return readers for the C fields and ``__slots__`` that ``cls`` itself adds.

    Examples are ``OSError.strerror``, ``SyntaxError.msg`` and
    ``UnicodeError.reason``. They are in neither ``args`` nor ``__dict__``.
    ``AttributeError.obj`` is left out: it is not printed, and it can be large.
    """
    return tuple(
        field.__get__
        for field in _CLASS_DICT(cls).values()
        if isinstance(field, MemberDescriptorType)
        and not (cls is AttributeError and field.__name__ == "obj")
    )


# Only the built-in classes: a library can make a class for each error, and a
# reader keeps its class in memory.
_BUILTIN_FIELDS: dict[type, tuple[Callable[[object], object], ...]] = {
    object: (),
    BaseException: (),  # Its fields are read by name.
    **{
        cls: _fields_of(cls)
        for cls in vars(builtins).values()
        if isinstance(cls, type)
        and issubclass(cls, BaseException)
        and cls is not BaseException
    },
}


def _replaces_what_is_printed(cls: type[BaseException]) -> bool:
    """Tell whether ``cls`` defines an attribute that the interpreter prints from.

    Such a class can return or raise anything when its error is printed, and
    something else when it is checked. ``None``, ``True`` and ``False`` are
    safe, such as ``__cause__ = None``.

    ``__getattr__`` does not count, although it can give notes: Ray's errors
    and ``urllib.error.HTTPError`` use it to pass on what they wrap. The notes
    it gives are checked like any others.
    """
    names = _PRINTED_FROM.union(
        *(more for base, more in _PRINTED_FROM_CLASS if issubclass(cls, base))
    )
    for base in _CLASS_MRO(cls):
        # The name of a ``PackageNotFoundError`` is its argument.
        if base in _BUILTIN_FIELDS or base is PackageNotFoundError:
            continue
        attributes = _CLASS_DICT(base)
        for name in names & attributes.keys():
            if attributes[name] is not None and type(attributes[name]) is not bool:
                return True
    return False


def _held_by_exception(value: BaseException) -> Iterable[object]:
    attributes = _EXC_DICT(value)
    notes: object
    try:
        notes = getattr(value, "__notes__", None)
    except Exception as error:
        notes = error  # From ``__getattr__``. The interpreter prints it.
    held: list[object] = [
        _EXC_ARGS(value) or None,
        _EXC_CAUSE(value),
        _EXC_CONTEXT(value),
        # A subclass of dict can say that it is empty.
        attributes if dict.__len__(attributes) else None,
        notes,
    ]
    for base in _CLASS_MRO(type(value)):
        fields = _BUILTIN_FIELDS.get(base)
        for read in _fields_of(base) if fields is None else fields:
            try:
                held.append(read(value))
            except AttributeError:
                continue  # A slot without a value.
    items = (item for item in held if item is not None)
    if type(notes) in (list, tuple) or isinstance(notes, str | bytes):
        return items
    # Notes in any other sequence are printed from its iterator.
    return chain(items, notes) if isinstance(notes, Sequence) else items


def _held_by(value: object) -> Iterable[object]:
    """Return what an error or a container holds; nothing for another object.

    Built-in exception slots, ``list``, ``tuple`` and ``dict`` are read from
    their underlying storage, matching CPython's formatting. A subclass of
    ``set``, ``frozenset`` or ``deque`` can have its own iterator. Python 3.12
    prints a set from that iterator, and 3.13 prints what is stored, so both
    are returned.
    """
    if isinstance(value, BaseException):
        return _held_by_exception(value)
    if isinstance(value, dict):
        return chain(dict.keys(value), dict.values(value))
    if isinstance(value, list):
        return list.__iter__(value)
    if isinstance(value, tuple):
        return tuple.__iter__(value)
    if isinstance(value, set):
        return chain(set.__iter__(value), _own_items(value, set))
    if isinstance(value, frozenset):
        return chain(frozenset.__iter__(value), _own_items(value, frozenset))
    if isinstance(value, deque):
        return chain(deque.__iter__(value), _own_items(value, deque))
    if isinstance(value, MappingProxyType):
        # A proxy prints the mapping behind it, which can hide its items. Only
        # the garbage collector gives access to that mapping.
        return chain(gc.get_referents(value), value.keys(), value.values())
    if isinstance(value, UserDict | UserList):
        return [value.data]
    if isinstance(value, ChainMap):
        return value.maps
    return ()


def _own_items(
    value: Iterable[object], base: type[Iterable[object]]
) -> Iterable[object]:
    """Return the items from the iterator of a subclass that replaced it."""
    return () if type(value).__iter__ is base.__iter__ else iter(value)


def _members(group: BaseExceptionGroup) -> tuple[BaseException, ...]:
    return _GROUP_EXCEPTIONS(group)


def log_public_error(
    logger: logging.Logger,
    message: str,
    exc: BaseException,
    extra: Mapping[str, object] | None = None,
) -> None:
    """Log ``message`` as an error, with the public traceback of ``exc``.

    The record has no ``exc_info``, so that no formatter or handler can print
    the rejected input. The traceback is in ``exc_text``, which a formatter
    appends to the message once. Build ``message`` from fixed text and
    ``public_error_text``, not from ``str(exc)``.
    """
    if not logger.isEnabledFor(logging.ERROR):
        return
    filename, line, function, _ = logger.findCaller(stacklevel=2)
    record = logger.makeRecord(
        logger.name, logging.ERROR, filename, line, message, (), None, function, extra
    )
    record.exc_text = public_traceback(exc)
    logger.handle(record)


def _text(render: Callable[[object], str], value: object) -> str:
    """Render ``value``; a ``__str__`` or ``__repr__`` that raises gives fixed text."""
    try:
        return render(value)
    except Exception:
        return _STR_FAILED


def _validation_text(exc: ValidationError) -> str:
    try:
        errors = exc.errors(
            include_url=False, include_context=False, include_input=False
        )
        plural = "" if len(errors) == 1 else "s"
        lines = [f"{len(errors)} validation error{plural} for {exc.title}"]
        for error in errors:
            if error["loc"]:
                lines.append(".".join(str(part) for part in error["loc"]))
            lines.append(f"  {error['msg']} [type={error['type']}]")
    except Exception:
        return _STR_FAILED
    return "\n".join(lines)


def _notes(exc: BaseException) -> list[str]:
    """Return the notes of ``exc`` as the interpreter prints them."""
    try:
        notes = getattr(exc, "__notes__", None)
        if notes is None:
            return []
        if isinstance(notes, str | bytes) or not isinstance(notes, Sequence):
            return [_text(repr, notes)]
        return [note if isinstance(note, str) else _text(str, note) for note in notes]
    except Exception:
        return [_NOTES_FAILED]


def _format_chain(
    exc: BaseException, seen: set[int], withhold: bool, depth: int = 0
) -> str:
    chain: list[str] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = "".join(traceback.format_tb(_EXC_TRACEBACK(current)))
        notes = _notes(current)
        if isinstance(current, ValidationError):
            text = _validation_text(current)
        else:
            text = _WITHHELD if withhold else _text(str, current)
        if withhold and notes:
            notes = [_NOTES_WITHHELD]
        lines = [
            f"Traceback (most recent call last):\n{frames}"
            f"{type(current).__name__}: {text}",
            *notes,
        ]
        # An error can claim another class with ``__class__``.
        if isinstance(current, BaseExceptionGroup) and issubclass(
            type(current), BaseExceptionGroup
        ):
            for index, member in enumerate(_members(current), start=1):
                text = (
                    _format_chain(member, seen, withhold, depth + 1)
                    if depth < _MAX_GROUP_DEPTH
                    else _GROUP_TOO_DEEP
                )
                lines.append(f"Group member {index}:\n{text}")
        chain.append("\n".join(lines))
        cause = _EXC_CAUSE(current)
        if cause is not None:
            current = cause
        elif _EXC_SUPPRESS(current):
            current = None
        else:
            current = _EXC_CONTEXT(current)
    return "\n\nThe exception above led to this one:\n\n".join(reversed(chain))


def build_public_http_detail(
    exc: BaseException,
    debug_enabled: bool,
    fallback_message: str,
) -> str:
    if not debug_enabled:
        return fallback_message

    detail = public_error_text(exc)
    return detail or fallback_message


class PublicErrorMiddleware:
    """Answer an unhandled error that holds a validation error.

    The server log and the request span would show the input that the
    validation error rejected. This logs the public traceback and gives the
    answer that the server gives for an unhandled error. Other unhandled errors
    pass through.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_and_note(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        logged = True
        try:
            await self.app(scope, receive, send_and_note)
            return
        except Exception as exc:
            if not has_validation_error(exc):
                raise
            try:
                # The path is decoded: a line break in it would start a log line.
                path = quote(scope["path"], errors="replace")
                log_public_error(
                    _log, f"Unhandled error in {scope['method']} {path}", exc
                )
            except Exception:
                # An error raised here would have the first one as its context.
                logged = False
        # From here on, no error has a link to the first one.
        if not logged:
            _log.error("Unhandled error in a request; it could not be logged")
        if started:
            # The status is sent, so the server must close the connection.
            raise RuntimeError("Unhandled error after the response started.")
        response = PlainTextResponse("Internal Server Error", status_code=500)
        await response(scope, receive, send)
