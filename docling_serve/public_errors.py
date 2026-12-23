import logging
import traceback
from collections import ChainMap, UserDict, UserList, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any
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


def has_validation_error(exc: BaseException) -> bool:
    """Tell whether ``exc`` is or holds a validation error of Pydantic or FastAPI.

    A context is included when ``raise ... from None`` hides it: the text of
    the new error can still quote it. The arguments, attributes and notes are
    included, also inside standard containers: an error can print them. An error
    that cannot be read counts as one that holds a validation error.
    """
    seen: dict[int, object] = {}  # Keeps each object, so that no id is used again.
    pending: list[object] = [exc]
    try:
        while pending:
            current = pending.pop()
            if isinstance(current, ValidationError | ValidationException):
                return True
            if id(current) not in seen:
                seen[id(current)] = current
                pending += _held_by(current)
    except Exception:
        return True
    return False


def _held_by(value: object) -> Iterable[object]:
    """Return what an error or a container holds; nothing for another object.

    The stored items are read as the interpreter reads them to print the value,
    past any override in a subclass.
    """
    if isinstance(value, BaseException):
        held = [
            _field(value, "args"),
            _field(value, "__cause__"),
            _field(value, "__context__"),
            vars(value),
        ]
        if isinstance(value, BaseExceptionGroup):
            held.append(_members(value))
        if isinstance(value, OSError):
            held += [value.filename, value.filename2]
        return held
    if isinstance(value, dict):
        return [*dict.keys(value), *dict.values(value)]
    if isinstance(value, list):
        return list.__iter__(value)
    if isinstance(value, tuple):
        return tuple.__iter__(value)
    if isinstance(value, set):
        return set.__iter__(value)
    if isinstance(value, frozenset):
        return frozenset.__iter__(value)
    if isinstance(value, deque):
        return deque.__iter__(value)
    if isinstance(value, UserDict | UserList):
        return [value.data]
    if isinstance(value, ChainMap):
        return value.maps
    if isinstance(value, MappingProxyType):
        return [*value.keys(), *value.values()]
    return []


def _field(exc: BaseException, name: str) -> Any:
    return vars(BaseException)[name].__get__(exc)


def _members(group: BaseExceptionGroup) -> tuple[BaseException, ...]:
    return vars(BaseExceptionGroup)["exceptions"].__get__(group)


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
        frames = "".join(traceback.format_tb(_field(current, "__traceback__")))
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
        if isinstance(current, BaseExceptionGroup):
            for index, member in enumerate(_members(current), start=1):
                text = (
                    _format_chain(member, seen, withhold, depth + 1)
                    if depth < _MAX_GROUP_DEPTH
                    else _GROUP_TOO_DEEP
                )
                lines.append(f"Group member {index}:\n{text}")
        chain.append("\n".join(lines))
        cause = _field(current, "__cause__")
        if cause is not None:
            current = cause
        elif _field(current, "__suppress_context__"):
            current = None
        else:
            current = _field(current, "__context__")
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
                path = quote(scope["path"])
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
