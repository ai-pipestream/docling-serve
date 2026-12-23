import logging
import traceback
from collections.abc import Iterator, Mapping

from pydantic import BaseModel, ValidationError
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_log = logging.getLogger(__name__)

_REMOVED = "<input removed>"


def public_error_text(exc: BaseException) -> str:
    """Return the text of ``exc`` without the input it rejected.

    ``str(ValidationError)`` quotes the input, which can hold credentials. The
    text here has the location, message and type of each error, which are the
    parts the REST validation handler returns.

    Another error can copy that text or the input. If the validation error is a
    cause, a context or a group member of ``exc``, the copy is removed too.
    """
    if isinstance(exc, ValidationError):
        return _validation_text(exc)
    return _hide_copies(str(exc), _copies(exc))


def public_traceback(exc: BaseException) -> str:
    """Format ``exc``, its causes and its group members without rejected input."""
    return _format_chain(exc, set(), _copies(exc))


def has_validation_error(exc: BaseException) -> bool:
    """Tell whether the text or the traceback of ``exc`` can show rejected input."""
    return bool(_validation_errors(exc))


def hide_copied_input(text: str, exc: BaseException) -> str:
    """Return ``text`` without what it copies from a validation error in ``exc``."""
    return _hide_copies(text, _copies(exc))


def log_public_error(logger: logging.Logger, message: str, exc: BaseException) -> None:
    """Log ``message`` as an error, with the public traceback of ``exc``.

    The record has no ``exc_info``, so that no formatter or handler can print
    the rejected input. The traceback is in ``exc_text``, which a formatter
    appends to the message once.
    """
    if not logger.isEnabledFor(logging.ERROR):
        return
    filename, line, function, _ = logger.findCaller(stacklevel=2)
    record = logger.makeRecord(
        logger.name, logging.ERROR, filename, line, message, (), None, function
    )
    record.exc_text = public_traceback(exc)
    logger.handle(record)


def _validation_text(exc: ValidationError) -> str:
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    plural = "" if len(errors) == 1 else "s"
    lines = [f"{len(errors)} validation error{plural} for {exc.title}"]
    for error in errors:
        if error["loc"]:
            lines.append(".".join(str(part) for part in error["loc"]))
        lines.append(f"  {error['msg']} [type={error['type']}]")
    return "\n".join(lines)


def _validation_errors(exc: BaseException) -> list[ValidationError]:
    """Find the validation errors that ``exc`` can copy from.

    A context is included when ``raise ... from None`` hides it: the text of
    the new error can still quote it.
    """
    found: list[ValidationError] = []
    seen: set[int] = set()
    pending: list[BaseException | None] = [exc]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ValidationError):
            found.append(current)
        pending += [current.__cause__, current.__context__]
        if isinstance(current, BaseExceptionGroup):
            pending += current.exceptions
    return found


def _copies(exc: BaseException) -> list[tuple[str, str]]:
    """Return the text to look for in other errors, and what replaces it.

    Each entry comes from a validation error under ``exc`` and is compared
    exactly: its full text, each of its lines that has input, and each string in
    the input. Long text is replaced first, so that a short string cannot split
    it. A short input can also match text that is not a copy.
    """
    texts: list[tuple[str, str]] = []
    lines: list[tuple[str, str]] = []
    values: set[str] = set()
    for error in _validation_errors(exc):
        public = _validation_text(error)
        texts.append((str(error), public))
        details = error.errors(include_context=False)
        known = [line.strip() for line in public.splitlines()]
        visible = [
            *known,
            *(f"For further information visit {d.get('url')}" for d in details),
        ]
        for line in str(error).splitlines():
            line = line.strip()
            if line and line not in visible:
                lines.append((line, _public_line(line, known)))
        for detail in details:
            values.update(_input_strings(detail.get("input"), set()))
    longest_first = sorted(values, key=str.__len__, reverse=True)
    return [*texts, *lines, *((value, _REMOVED) for value in longest_first)]


def _public_line(line: str, known: list[str]) -> str:
    """Return the public form of a line that shows input, if it has one."""
    for public in known:
        if line.startswith(f"{public.removesuffix(']')}, "):
            return public
    return _REMOVED


def _input_strings(value: object, seen: set[int]) -> Iterator[str]:
    """Yield the strings in a rejected input. Dictionary keys are not included."""
    if isinstance(value, str):
        if value.strip():
            yield value
    elif value is None or isinstance(value, bool | int | float | bytes):
        return
    elif id(value) not in seen:
        seen.add(id(value))
        if isinstance(value, BaseModel):
            value = dict(value)
        if isinstance(value, Mapping):
            value = list(value.values())
        if isinstance(value, list | tuple | set | frozenset):
            for item in value:
                yield from _input_strings(item, seen)
        else:
            yield from _input_strings(str(value), seen)


def _hide_copies(text: str, copies: list[tuple[str, str]]) -> str:
    for copied, public in copies:
        text = text.replace(copied, public)
    return text


def _format_chain(
    exc: BaseException, seen: set[int], copies: list[tuple[str, str]]
) -> str:
    chain: list[str] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = "".join(traceback.format_tb(current.__traceback__))
        if isinstance(current, ValidationError):
            text = _validation_text(current)
        else:
            text = _hide_copies(str(current), copies)
        lines = [
            f"Traceback (most recent call last):\n{frames}"
            f"{type(current).__name__}: {text}",
            *(_hide_copies(note, copies) for note in getattr(current, "__notes__", ())),
        ]
        if isinstance(current, BaseExceptionGroup):
            for index, member in enumerate(current.exceptions, start=1):
                lines.append(
                    f"Group member {index}:\n{_format_chain(member, seen, copies)}"
                )
        chain.append("\n".join(lines))
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            current = None
        else:
            current = current.__context__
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

        try:
            await self.app(scope, receive, send_and_note)
            return
        except Exception as exc:
            if not has_validation_error(exc):
                raise
            log_public_error(
                _log, f"Unhandled error in {scope['method']} {scope['path']}", exc
            )
        if started:
            # The status is sent, so the server must close the connection. This
            # error is raised outside the handler: it has no link to the first.
            raise RuntimeError("Unhandled error after the response started.")
        response = PlainTextResponse("Internal Server Error", status_code=500)
        await response(scope, receive, send)
