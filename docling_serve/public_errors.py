import traceback

from pydantic import ValidationError


def public_error_text(exc: BaseException) -> str:
    """Return the text of ``exc`` without the input it rejected.

    ``str(ValidationError)`` quotes the input, which can hold credentials. The
    text here has the location, message and type of each error, which are the
    parts the REST validation handler returns.
    """
    if not isinstance(exc, ValidationError):
        return str(exc)
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    plural = "" if len(errors) == 1 else "s"
    lines = [f"{len(errors)} validation error{plural} for {exc.title}"]
    for error in errors:
        if error["loc"]:
            lines.append(".".join(str(part) for part in error["loc"]))
        lines.append(f"  {error['msg']} [type={error['type']}]")
    return "\n".join(lines)


def public_traceback(exc: BaseException) -> str:
    """Format ``exc``, its causes and its group members without rejected input."""
    return _format_chain(exc, set())


def _format_chain(exc: BaseException, seen: set[int]) -> str:
    chain: list[str] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = "".join(traceback.format_tb(current.__traceback__))
        lines = [
            f"Traceback (most recent call last):\n{frames}"
            f"{type(current).__name__}: {public_error_text(current)}",
            *getattr(current, "__notes__", ()),
        ]
        if isinstance(current, BaseExceptionGroup):
            for index, member in enumerate(current.exceptions, start=1):
                lines.append(f"Group member {index}:\n{_format_chain(member, seen)}")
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
