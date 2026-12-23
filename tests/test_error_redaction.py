"""Request values must not reach REST errors, logs or spans.

A Pydantic ``ValidationError`` quotes the input it rejects. A task holds
sources, targets and callbacks, which can hold passwords, tokens and headers.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import uvicorn
from httpx import AsyncClient
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from pydantic import BaseModel, ValidationError

from docling_jobkit.datamodel.task import Task

from docling_serve import (
    app as app_module,
    public_errors,
    rq_job_wrapper,
    rq_worker_instrumented,
)
from docling_serve.logging_config import (
    MESSAGE_WITHHELD,
    ColoredLogFormatter,
    JSONLogFormatter,
)
from docling_serve.public_errors import PublicErrorMiddleware
from docling_serve.rq_instrumentation import instrument_rq_job
from docling_serve.rq_worker_instrumented import InstrumentedRQWorker

pytestmark = pytest.mark.unit

SECRET = "hunter2-SECRET"
BAD_URL = f"http://user:{SECRET}@bad host/x"
HEADERS = {"Authorization": f"Bearer {SECRET}"}
SOURCE = {"kind": "http", "url": "https://example.com/a.pdf"}
FORMATTERS = [JSONLogFormatter(), ColoredLogFormatter("%(message)s")]
TASK_DATA = {"task_id": "t", "sources": [{**SOURCE, "headers": HEADERS}]}


class _Model(BaseModel):
    count: int


def _validation_error() -> ValidationError:
    with pytest.raises(ValidationError) as info:
        _Model.model_validate({"count": SECRET})
    return info.value


def _copying_error() -> RuntimeError:
    """An error with a validation error as its cause, and a copy of its text."""
    with pytest.raises(RuntimeError) as info:
        try:
            raise _validation_error()
        except ValidationError as exc:
            raise RuntimeError(f"enqueue failed: {exc}") from exc
    return info.value


ERRORS = pytest.mark.parametrize(
    "make_error", [_validation_error, _copying_error], ids=["direct", "copied"]
)


def _raise(error: BaseException):
    raise error


def _exc_info(error: BaseException):
    return (type(error), error, error.__traceback__)


def _record(error: BaseException, extra: dict | None = None) -> logging.LogRecord:
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1, "Job failed: %s", (error,), _exc_info(error)
    )
    record.__dict__.update(extra or {})
    return record


def _logged(records) -> str:
    return "\n".join(
        formatter.format(record) for formatter in FORMATTERS for record in records
    )


@pytest.fixture
def spans(monkeypatch):
    """Collect the spans of the code under test."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", lambda name: provider.get_tracer(name))
    exporter.provider = provider
    return exporter


def _span_text(exporter) -> str:
    finished = exporter.get_finished_spans()
    assert finished
    return "\n".join(span.to_json() for span in finished)


# Log formatters


@ERRORS
@pytest.mark.parametrize("formatter", FORMATTERS, ids=["json", "text"])
def test_log_formatters_hide_rejected_input(formatter, make_error):
    """A record with ``exc_info`` can come from any library, such as uvicorn."""
    record = _record(make_error())
    # Another handler with a standard formatter stores the raw traceback.
    assert SECRET in logging.Formatter().format(record)
    text = formatter.format(record)
    assert SECRET not in text
    # The arguments can be the error, so the message is its template.
    assert "Job failed: %s" in text
    # Still enough to debug: the error, the field, the reason and the frame.
    assert "validation error for _Model" in text
    assert "count" in text
    assert "int_parsing" in text
    assert "in _validation_error" in text


@ERRORS
@pytest.mark.parametrize("formatter", FORMATTERS, ids=["json", "text"])
def test_log_formatters_withhold_a_message_without_arguments(formatter, make_error):
    """An f-string message cannot be told from fixed text."""
    error = make_error()
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1, f"Job failed: {error}", (), _exc_info(error)
    )
    text = formatter.format(record)
    assert SECRET not in text
    assert MESSAGE_WITHHELD in text
    assert "int_parsing" in text
    # The record itself is not changed for other handlers.
    assert record.msg == f"Job failed: {error}"


@pytest.mark.parametrize("formatter", FORMATTERS, ids=["json", "text"])
def test_log_formatters_keep_other_tracebacks(formatter):
    with pytest.raises(RuntimeError) as info:
        _raise(RuntimeError(f"no validation error: {SECRET}"))
    exc_info = _exc_info(info.value)
    assert formatter.formatException(exc_info) == logging.Formatter().formatException(
        exc_info
    )
    assert f"Job failed: no validation error: {SECRET}" in formatter.format(
        _record(info.value)
    )


# REST


class _Orchestrator:
    def __init__(self, error: BaseException | None = None):
        self.error = error

    async def enqueue(self, **kwargs):
        if self.error is not None:
            raise self.error
        return Task(task_id="t", task_type=kwargs["task_type"])

    async def get_queue_position(self, task_id):
        return 0


def _app(monkeypatch, orchestrator):
    monkeypatch.setattr(app_module, "get_async_orchestrator", lambda: orchestrator)
    with patch.object(app_module, "setup_otel_instrumentation"):
        return app_module.create_app()


async def _serve(app, send, caplog):
    """Run the app in uvicorn on loopback, with request spans, then send."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="off")
    )
    # The uvicorn loggers do not propagate after ``setup_logging``.
    uvicorn_log = logging.getLogger("uvicorn.error")
    uvicorn_log.addHandler(caplog.handler)
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            response = await send(client)
    finally:
        server.should_exit = True
        await serving
        uvicorn_log.removeHandler(caplog.handler)
        FastAPIInstrumentor.uninstrument_app(app)
    return response, _span_text(exporter)


def _post(path, **request):
    async def send(client):
        return await client.post(path, **request)

    return send


@ERRORS
def test_rest_unhandled_error_hides_input(make_error, monkeypatch, caplog):
    """The task that ``enqueue`` validates holds the request values."""
    app = _app(monkeypatch, _Orchestrator(make_error()))
    send = _post("/v1/convert/source/async", json={"sources": [SOURCE]})
    response, span_text = asyncio.run(_serve(app, send, caplog))
    log_text = _logged(caplog.records)
    assert SECRET not in log_text
    assert SECRET not in span_text
    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert "Unhandled error in POST /v1/convert/source/async" in log_text
    assert log_text.count("Unhandled error in POST") == len(FORMATTERS)
    assert "validation error for _Model" in log_text
    assert "in enqueue" in log_text


def test_rest_unhandled_error_after_response_start_hides_input(caplog):
    error = _copying_error()

    async def failing_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise error

    async def send(message):
        return None

    scope = {"type": "http", "method": "GET", "path": "/v1/result/t"}
    with pytest.raises(RuntimeError) as info:
        asyncio.run(PublicErrorMiddleware(failing_app)(scope, None, send))
    # The server logs this error and closes the connection.
    assert info.value is not error
    assert info.value.__context__ is None
    assert SECRET not in _logged(caplog.records)
    assert "Unhandled error in GET /v1/result/t" in _logged(caplog.records)


def test_rest_unhandled_error_log_escapes_the_path(caplog):
    """The server decodes the path, so a client can put a line break in it."""

    async def failing_app(scope, receive, send):
        raise _validation_error()

    async def send(message):
        return None

    scope = {"type": "http", "method": "GET", "path": "/v1/result/t\nERROR: forged"}
    asyncio.run(PublicErrorMiddleware(failing_app)(scope, None, send))
    text = _logged(caplog.records)
    assert "Unhandled error in GET /v1/result/t%0AERROR%3A%20forged" in text
    assert "\nERROR: forged" not in text


def test_rest_unhandled_error_log_handles_surrogate_in_path(caplog):
    """A lone surrogate in the ASGI path must not drop the public traceback."""

    async def failing_app(scope, receive, send):
        raise _validation_error()

    async def send(message):
        return None

    scope = {"type": "http", "method": "GET", "path": "/v1/result/\udcc3"}
    asyncio.run(PublicErrorMiddleware(failing_app)(scope, None, send))
    text = _logged(caplog.records)
    assert SECRET not in text
    assert "it could not be logged" not in text
    assert "Unhandled error in GET /v1/result/%3F" in text
    assert "validation error for _Model" in text


@pytest.mark.parametrize("started", [False, True], ids=["before", "after_start"])
def test_rest_unhandled_error_is_answered_when_the_log_fails(
    started, monkeypatch, caplog
):
    """An error from the log call would carry the first error as its context."""
    error = _copying_error()
    sent = []
    monkeypatch.setattr(public_errors, "log_public_error", lambda *a, **k: 1 / 0)

    async def failing_app(scope, receive, send):
        if started:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        raise error

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "/v1/result/t"}
    call = PublicErrorMiddleware(failing_app)(scope, None, send)
    if started:
        with pytest.raises(RuntimeError) as info:
            asyncio.run(call)
        assert info.value.__context__ is None
        assert info.value.__cause__ is None
    else:
        asyncio.run(call)
        assert sent[0]["status"] == 500
        assert sent[1]["body"] == b"Internal Server Error"
    assert SECRET not in _logged(caplog.records)
    assert "it could not be logged" in _logged(caplog.records)


def test_rest_other_unhandled_error_passes_through(monkeypatch, caplog):
    app = _app(monkeypatch, _Orchestrator(RuntimeError("queue is down")))
    send = _post("/v1/convert/source/async", json={"sources": [SOURCE]})
    response, _ = asyncio.run(_serve(app, send, caplog))
    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert "RuntimeError: queue is down" in _logged(caplog.records)


_FILES = {"files": ("a.pdf", b"%PDF-1.4", "application/pdf")}


@pytest.mark.parametrize(
    ("path", "request_parts"),
    [
        (
            "/v1/convert/source/async",
            {"json": {"sources": [{"kind": "http", "url": BAD_URL}]}},
        ),
        (
            "/v1/convert/source/async",
            {"json": {"sources": [{"kind": "s3", "secret_key": SECRET}]}},
        ),
        (
            "/v1/convert/source/batch",
            {"json": {"sources": [SOURCE], "target": {"kind": "put", "url": BAD_URL}}},
        ),
        (
            "/v1/chunk/hybrid/source/async",
            {
                "json": {
                    "sources": [SOURCE],
                    "callbacks": [{"url": BAD_URL, "headers": HEADERS}],
                }
            },
        ),
        (
            "/v1/extract/source/async",
            {"json": {"sources": [{**SOURCE, "headers": {"Authorization": [SECRET]}}]}},
        ),
        (
            "/v1/convert/file/async",
            {
                "files": _FILES,
                "data": {
                    "picture_description_api": json.dumps(
                        {"url": BAD_URL, "headers": HEADERS}
                    )
                },
            },
        ),
        (
            "/v1/convert/file/async",
            {
                "files": _FILES,
                "data": {"callbacks": json.dumps({"url": BAD_URL, "headers": HEADERS})},
            },
        ),
        ("/v1/convert/file/async", {"files": _FILES, "data": {"callbacks": BAD_URL}}),
        (
            "/v1/convert/file/async",
            {"files": _FILES, "data": {"vlm_pipeline_model_api": "{" + SECRET}},
        ),
        (
            "/v1/chunk/hybrid/file/async",
            {"files": _FILES, "data": {"convert_picture_description_api": BAD_URL}},
        ),
    ],
    ids=[
        "source_url",
        "source_s3",
        "batch_target",
        "chunk_callback",
        "extract_source_headers",
        "form_api_options",
        "form_callback_json",
        "form_callback_url",
        "form_bad_json",
        "form_chunk_options",
    ],
)
def test_rest_rejected_request_hides_input(path, request_parts, monkeypatch, caplog):
    """A 422 has the location, message and type of each error, not the input."""
    app = _app(monkeypatch, _Orchestrator())
    response, span_text = asyncio.run(_serve(app, _post(path, **request_parts), caplog))
    assert response.status_code == 422
    assert SECRET not in response.text
    assert SECRET not in _logged(caplog.records)
    assert SECRET not in span_text


# RQ worker


class _BadStr(Exception):
    def __str__(self) -> str:
        raise ValueError("no text")


def _bad_str_error() -> _BadStr:
    with pytest.raises(_BadStr) as info:
        _raise(_BadStr())
    return info.value


ANY_ERROR = pytest.mark.parametrize(
    "make_error",
    [_validation_error, _copying_error, _bad_str_error],
    ids=["direct", "copied", "bad_str"],
)


def _job(perform=None):
    return SimpleNamespace(
        id="job-1",
        func_name="docling_task",
        origin="convert",
        meta={},
        enqueued_at=None,
        timeout=None,
        failure_callback_timeout=60,
        args=(),
        kwargs={"task_data": TASK_DATA},
        perform=perform,
        execute_failure_callback=lambda *args: None,
    )


def _worker(**attributes) -> InstrumentedRQWorker:
    worker = object.__new__(InstrumentedRQWorker)
    worker.name = "w"
    worker.log = logging.getLogger("rq.worker")
    worker._exc_handlers = []
    for name, value in attributes.items():
        setattr(worker, name, value)
    return worker


@ANY_ERROR
def test_worker_task_failure_hides_input(make_error, monkeypatch, caplog, spans):
    error = make_error()

    def run(task, *args, phase_cm, on_failure, **hooks):
        with phase_cm("prepare_sources"):
            try:
                raise error
            except Exception as exc:
                on_failure(task, exc, [])
                raise

    monkeypatch.setattr(rq_job_wrapper, "get_current_job", _job)
    monkeypatch.setattr(rq_job_wrapper, "_run_docling_task", run)
    config = SimpleNamespace(allow_external_plugins=False)
    with pytest.raises(type(error)) as info:
        rq_job_wrapper.instrumented_docling_task(TASK_DATA, None, config, None)
    assert info.value is error

    log_text = _logged(caplog.records)
    span_text = _span_text(spans)
    assert SECRET not in log_text
    assert SECRET not in span_text
    assert "Docling task t failed: " in log_text
    for text in (log_text, span_text):
        assert "in run" in text
        if isinstance(error, _BadStr):
            assert "<exception str() failed>" in text
        else:
            assert "validation error for _Model" in text
            assert "int_parsing" in text
    names = {span.name for span in spans.get_finished_spans()}
    assert names == {"rq.job.docling_task", "prepare_sources"}
    for span in spans.get_finished_spans():
        assert span.status.status_code == trace.StatusCode.ERROR
        assert [event.name for event in span.events] == ["exception"]


@ERRORS
def test_worker_job_failure_log_hides_input_and_task(make_error, caplog):
    """RQ logs the traceback, and adds the job arguments to the record."""
    error = make_error()
    seen = []
    worker = _worker(_exc_handlers=[lambda job, *exc_info: seen.append(exc_info[1])])
    with caplog.at_level(logging.DEBUG, logger="rq.worker"):
        worker.handle_exception(_job(), *_exc_info(error))

    log_text = _logged(caplog.records)
    assert SECRET not in log_text
    assert "job job-1: exception raised while executing (docling_task)" in log_text
    assert "validation error for _Model" in log_text
    assert "in _validation_error" in log_text
    assert seen == [error]


def test_worker_job_failure_log_hides_task_of_any_error(caplog):
    """The job arguments hold the task, also when no validation error is raised."""
    with pytest.raises(RuntimeError) as info:
        _raise(RuntimeError("queue is down"))
    _worker().handle_exception(_job(), *_exc_info(info.value))

    (record,) = caplog.records
    entry = json.loads(JSONLogFormatter().format(record))
    assert SECRET not in json.dumps(entry)
    assert "RuntimeError: queue is down" in entry["exception"]
    assert "in _raise" in entry["exception"]
    # The fields that RQ adds and that hold no request value stay.
    assert entry["job_id"] == "job-1"
    assert entry["queue"] == "convert"
    assert "kwargs" not in entry
    assert "arguments" not in entry


class _NoTimeout:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _perform_failing_job(monkeypatch, error, **attributes):
    """Run a failing job through the ``perform_job`` of RQ, without Redis."""
    failures = []
    worker = _worker(
        tracer=trace.get_tracer("test"),
        conversion_manager=None,
        orchestrator_config=None,
        scratch_dir=None,
        queues=[object()],
        death_penalty_class=_NoTimeout,
        _heartbeat_loop=lambda job_id, stop_event: None,
        prepare_job_execution=lambda job, remove: None,
        handle_execution_ended=lambda job, queue, timeout: None,
        handle_job_failure=lambda **kwargs: failures.append(kwargs),
        **attributes,
    )
    queue = SimpleNamespace(name="convert", started_job_registry=object())
    result = worker.perform_job(_job(perform=lambda: _raise(error)), queue)
    return result, failures


@ANY_ERROR
def test_worker_handles_the_failure_of_any_job(make_error, monkeypatch, caplog, spans):
    """RQ marks the job as failed after it logs the error."""
    result, failures = _perform_failing_job(monkeypatch, make_error())
    assert result is False
    assert len(failures) == 1
    log_text = _logged(caplog.records)
    assert SECRET not in log_text
    assert "job job-1: exception raised while executing (docling_task)" in log_text
    # RQ does not raise for a failed job, so the span has no exception event.
    assert SECRET not in _span_text(spans)


def test_worker_handles_the_failure_when_the_log_fails(monkeypatch, caplog, spans):
    monkeypatch.setattr(
        rq_worker_instrumented, "log_public_error", lambda *a, **k: 1 / 0
    )
    result, failures = _perform_failing_job(monkeypatch, RuntimeError("queue is down"))
    assert result is False
    assert len(failures) == 1
    assert "job job-1: the exception could not be logged" in _logged(caplog.records)


@ANY_ERROR
def test_worker_perform_job_failure_hides_input(make_error, monkeypatch, caplog, spans):
    """This path runs when the ``perform_job`` of RQ itself raises."""
    error = make_error()
    monkeypatch.setattr(
        rq_worker_instrumented.CustomRQWorker,
        "perform_job",
        lambda self, job, queue: _raise(error),
    )
    worker = _worker(
        tracer=trace.get_tracer("test"),
        conversion_manager=None,
        orchestrator_config=None,
        scratch_dir=None,
    )
    with pytest.raises(type(error)) as info:
        worker.perform_job(_job(), SimpleNamespace(name="convert"))
    assert info.value is error

    assert SECRET not in _logged(caplog.records)
    assert SECRET not in _span_text(spans)
    assert "Job job-1 failed: " in _logged(caplog.records)
    assert "in _raise" in _span_text(spans)


@ANY_ERROR
def test_instrumented_job_span_hides_input(make_error, monkeypatch, spans):
    error = make_error()
    monkeypatch.setattr(
        "docling_serve.rq_instrumentation._tracer", trace.get_tracer("test")
    )
    with pytest.raises(type(error)) as info:
        instrument_rq_job(_raise)(error)
    assert info.value is error
    assert SECRET not in _span_text(spans)
    assert "in _raise" in _span_text(spans)


def test_span_keeps_other_errors(monkeypatch, spans):
    """Without a validation error, the event is the one the SDK records."""
    monkeypatch.setattr(
        "docling_serve.rq_instrumentation._tracer", trace.get_tracer("test")
    )
    with pytest.raises(RuntimeError) as info:
        instrument_rq_job(_raise)(RuntimeError("queue is down"))
    (span,) = spans.get_finished_spans()
    (event,) = span.events
    reference = spans.provider.get_tracer("reference").start_span("reference")
    reference.record_exception(info.value)
    expected = dict(reference.events[0].attributes)
    attributes = dict(event.attributes)
    # The reference has more frames: the error passed them after the span.
    end = "in _raise\n    raise error\nRuntimeError: queue is down\n"
    for stacktrace in (
        expected.pop("exception.stacktrace"),
        attributes.pop("exception.stacktrace"),
    ):
        assert stacktrace.startswith("Traceback (most recent call last):\n")
        assert stacktrace.endswith(end)
    assert attributes == expected
    assert span.status.description == "queue is down"
