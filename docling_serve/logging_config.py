"""
Logging configuration module for docling-serve.

Provides JSON logging formatter and request context management for
propagating HTTP headers into log records.
"""

import contextvars
import copy
import json
import logging
import time
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from docling_serve.public_errors import (
    format_withheld_traceback,
    has_validation_error,
)

# Context variable to store request-scoped log data
_log_context: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "log_context", default={}
)

# Headers carrying credentials or session data are never copied into the log
# context, regardless of the configured prefix.
EXCLUDED_LOG_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
    }
)


MESSAGE_WITHHELD = "<message withheld: linked to a validation error>"


class PublicExceptionFormatter(logging.Formatter):
    """Formatter that does not print the input a validation error rejected.

    A record with ``exc_info`` comes from ``logger.exception`` in this service
    or in a library, such as the server's log of an unhandled error.
    """

    def formatException(self, ei) -> str:
        exc = ei[1]
        if exc is None or not has_validation_error(exc):
            return super().formatException(ei)
        return format_withheld_traceback(exc)

    def public_record(self, record: logging.LogRecord) -> logging.LogRecord:
        """Return a record that is safe to format.

        If ``exc_info`` holds a validation error, the message can quote it. A
        message with arguments is replaced by its template, which is the text in
        the logging call. A message without arguments can be an f-string, so it
        is withheld. The traceback is formatted once and stored on the copy so
        ``format`` does not walk the exception graph again.
        """
        exc = record.exc_info[1] if record.exc_info else None
        if exc is None or not has_validation_error(exc):
            return record
        public = copy.copy(record)
        if not (isinstance(record.msg, str) and record.args):
            public.msg = MESSAGE_WITHHELD
        public.args = ()
        public.exc_text = format_withheld_traceback(exc)
        public.exc_info = None
        return public

    def format(self, record: logging.LogRecord) -> str:
        if not record.exc_info:
            return super().format(record)
        public = self.public_record(record)
        if public is record and not record.exc_text:
            record.exc_text = super().formatException(record.exc_info)
        return super().format(public)


class ColoredLogFormatter(PublicExceptionFormatter):
    """Colored formatter for text log output."""

    COLOR_CODES = {
        logging.DEBUG: "\033[94m",  # Blue
        logging.INFO: "\033[92m",  # Green
        logging.WARNING: "\033[93m",  # Yellow
        logging.ERROR: "\033[91m",  # Red
        logging.CRITICAL: "\033[95m",  # Magenta
    }
    RESET_CODE = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLOR_CODES.get(record.levelno, "")
        record.levelname = f"{color}{record.levelname}{self.RESET_CODE}"
        return super().format(record)


def get_log_context() -> dict[str, Any]:
    """Get the current log context."""
    return _log_context.get()


def set_log_context(context: dict[str, Any]) -> None:
    """Set the log context."""
    _log_context.set(context)


def clear_log_context() -> None:
    """Clear the log context."""
    _log_context.set({})


class JSONLogFormatter(PublicExceptionFormatter):
    """
    JSON log formatter that includes context data from request headers.

    Outputs structured JSON logs with timestamp, level, logger name, message,
    and any additional context fields from request headers.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record as JSON."""
        if record.exc_info:
            record = self.public_record(record)
        # Build base log entry
        log_entry: dict[str, Any] = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add exception info if present. A record from log_public_error or
        # public_record has only the formatted text.
        if record.exc_info:
            # public_record checked it: it has no validation error.
            log_entry["exception"] = logging.Formatter.formatException(
                self, record.exc_info
            )
        elif record.exc_text:
            log_entry["exception"] = record.exc_text

        # Add stack info if present
        if record.stack_info:
            log_entry["stack_info"] = self.formatStack(record.stack_info)

        # Add context data from request headers
        context = get_log_context()
        if context:
            log_entry.update(context)

        # Add any extra fields from the log record
        # (fields added via logger.info("msg", extra={"key": "value"}))
        for key, value in record.__dict__.items():
            if key not in [
                "name",
                "msg",
                "args",
                "created",
                "filename",
                "funcName",
                "levelname",
                "levelno",
                "lineno",
                "module",
                "msecs",
                "message",
                "pathname",
                "process",
                "processName",
                "relativeCreated",
                "thread",
                "threadName",
                "exc_info",
                "exc_text",
                "stack_info",
                "taskName",
            ]:
                log_entry[key] = value

        return json.dumps(log_entry, default=str)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        """Format timestamp in ISO 8601 format."""
        ct = self.converter(record.created)
        if datefmt:
            s = time.strftime(datefmt, ct)
        else:
            # ISO 8601 format with milliseconds
            s = time.strftime("%Y-%m-%dT%H:%M:%S", ct)
            s = f"{s}.{int(record.msecs):03d}Z"
        return s


class LogContextMiddleware(BaseHTTPMiddleware):
    """
    Middleware to extract request headers and store them in log context.

    Headers matching the configured prefix are extracted and made available
    to all loggers during the request lifecycle.
    """

    def __init__(self, app, header_prefix: str = "X-Docling-Log-"):
        """
        Initialize the middleware.

        Args:
            app: The ASGI application
            header_prefix: Prefix for headers to extract (case-insensitive).
                An empty prefix disables header extraction.
        """
        super().__init__(app)
        self.header_prefix = header_prefix.strip().lower()

    async def dispatch(self, request: Request, call_next) -> Response:
        """Process the request and extract headers into log context."""
        # Extract headers matching the prefix
        context: dict[str, Any] = {}

        for header_name, header_value in request.headers.items():
            name = header_name.lower()
            if (
                self.header_prefix
                and name.startswith(self.header_prefix)
                and name not in EXCLUDED_LOG_HEADERS
            ):
                # Remove prefix from header name for cleaner log field names
                # e.g., "X-Docling-Log-RequestID" -> "RequestID"
                field_name = header_name[len(self.header_prefix) :]
                context[field_name] = header_value

        # Set the context for this request. The contextvar lives only in
        # this task, so it dies with the task when the request finishes —
        # we deliberately do NOT clear it here, so that uvicorn.access logs
        # (which fire after the middleware stack returns) still see it.
        set_log_context(context)

        return await call_next(request)


def setup_logging(
    log_format: str = "text",
    log_level: str = "INFO",
    header_prefix: str = "X-Docling-Log-",
) -> None:
    """
    Configure logging for the application.

    Args:
        log_format: "text" or "json"
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        header_prefix: Prefix for request headers to include in logs
    """
    # Get the root logger
    root_logger = logging.getLogger()

    # Remove existing handlers
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Create new handler
    handler = logging.StreamHandler()

    # Set formatter based on format type
    formatter: logging.Formatter
    if log_format.lower() == "json":
        formatter = JSONLogFormatter()
    else:
        formatter = ColoredLogFormatter(
            "%(levelname)s:\t%(asctime)s - %(name)s - %(message)s",
            datefmt="%H:%M:%S",
        )

    handler.setFormatter(formatter)
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, log_level.upper()))

    # Configure uvicorn loggers to use the same formatter
    for logger_name in ["uvicorn", "uvicorn.access", "uvicorn.error"]:
        logger = logging.getLogger(logger_name)
        logger.handlers.clear()
        logger.addHandler(handler)
        logger.setLevel(getattr(logging, log_level.upper()))
        logger.propagate = False
