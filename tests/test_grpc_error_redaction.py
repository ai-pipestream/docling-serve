"""Request values must not reach gRPC error details or the server log.

A Pydantic ``ValidationError`` quotes the input it rejects. Source, target,
callback and VLM API configs can hold passwords, tokens and headers.
"""

from __future__ import annotations

import asyncio
import json
import logging

import grpc
import pytest
from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from docling.models.inference_engines.vlm.base import VlmEngineType
from docling_jobkit.datamodel.task import Task

from docling_serve.grpc.extraction_mapping import (
    extract_sources_request_from_proto,
    json_object_to_proto,
)
from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2 as svc,
    docling_serve_pb2_grpc as svc_grpc,
    docling_serve_stream_pb2 as stream,
    docling_serve_stream_pb2_grpc as stream_grpc,
    docling_serve_types_pb2 as pb,
)
from docling_serve.grpc.mapping import _to_vlm_model_spec, to_convert_options
from docling_serve.grpc.server import DoclingServeGrpcService, PublicErrorInterceptor
from docling_serve.grpc.streaming import DoclingStreamingGrpcService
from docling_serve.logging_config import ColoredLogFormatter, JSONLogFormatter
from docling_serve.policy import build_service_policy, validate_extract_request
from docling_serve.public_errors import (
    build_public_http_detail,
    public_error_text,
    public_traceback,
)
from docling_serve.settings import (
    AsyncEngine,
    DoclingServeSettings,
    docling_serve_settings,
)

pytestmark = pytest.mark.unit

SECRET = "hunter2-SECRET"
BAD_URL = f"http://user:{SECRET}@bad host/x"
GOOD_SOURCE = pb.Source(http=pb.HttpSource(url="https://example.com/a.pdf"))
DRIVE_CREDENTIALS = pb.GoogleDriveCredentials(
    client_id="c", client_secret=SECRET, auth_uri=SECRET
)

SOURCES = {
    "http_url": pb.Source(http=pb.HttpSource(url=BAD_URL)),
    "google_drive": pb.Source(
        google_drive=pb.GoogleDriveSource(path_id="p", credentials=DRIVE_CREDENTIALS)
    ),
}
TARGETS = {
    "put_url": pb.Target(put=pb.PutTarget(url=BAD_URL)),
    "google_drive": pb.Target(
        google_drive=pb.GoogleDriveTarget(path_id="p", credentials=DRIVE_CREDENTIALS)
    ),
}


class _FakeOrchestrator:
    async def enqueue(self, **kwargs):
        return Task(task_id="t", task_type=kwargs["task_type"])

    async def get_queue_position(self, task_id):
        return 0


def _extract_body() -> pb.ExtractDocumentRequest:
    body = pb.ExtractDocumentRequest()
    schema = json_object_to_proto(
        {"type": "object", "properties": {"title": {"type": "string"}}}
    )
    body.extraction_spec.json_schema.CopyFrom(schema)
    return body


def _body_cases():
    for name, source in SOURCES.items():
        yield pytest.param({"source": source}, id=f"source_{name}")
    for name, target in TARGETS.items():
        yield pytest.param({"target": target}, id=f"target_{name}")
    yield pytest.param({"callback": pb.CallbackSpec(url=BAD_URL)}, id="callback_url")


def _fill(body, source=GOOD_SOURCE, target=None, callback=None):
    del body.sources[:]
    body.sources.append(source)
    if target is not None:
        body.target.CopyFrom(target)
    if callback is not None:
        body.callbacks.append(callback)
    return body


async def _call(send, orchestrator=None):
    """Start the real servicers and interceptor on loopback, then send."""
    settings = DoclingServeSettings(eng_kind=AsyncEngine.LOCAL)
    # The fake orchestrator stands in for Ray; skip Ray connection settings.
    settings.eng_kind = AsyncEngine.RAY
    service = DoclingServeGrpcService(
        orchestrator=orchestrator or _FakeOrchestrator(),
        policy=build_service_policy(settings),
        settings=settings,
        versions={},
    )

    async def _noop():
        return None

    service._ensure_queue_started = _noop  # type: ignore[method-assign]
    server = grpc.aio.server(interceptors=[PublicErrorInterceptor()])
    svc_grpc.add_DoclingServeServiceServicer_to_server(service, server)
    stream_grpc.add_DoclingStreamingServiceServicer_to_server(
        DoclingStreamingGrpcService(service), server
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            return await send(channel)
    finally:
        await server.stop(0)


def _rejection(method, request, orchestrator=None) -> grpc.aio.AioRpcError:
    async def send(channel):
        with pytest.raises(grpc.aio.AioRpcError) as info:
            await getattr(svc_grpc.DoclingServeServiceStub(channel), method)(request)
        return info.value

    return asyncio.run(_call(send, orchestrator))


def _log_text(caplog) -> str:
    formatter = logging.Formatter()
    return "\n".join(formatter.format(record) for record in caplog.records)


def _requests(**parts):
    return {
        "ExtractSourceAsync": svc.ExtractSourceAsyncRequest(
            request=_fill(_extract_body(), **parts)
        ),
        "ConvertSource": svc.ConvertSourceRequest(
            request=_fill(pb.ConvertDocumentRequest(), **parts)
        ),
        "ConvertSourceBatch": svc.ConvertSourceBatchRequest(
            request=_fill(pb.BatchConvertDocumentRequest(), **parts)
        ),
        "ChunkHybridSource": svc.ChunkHybridSourceRequest(
            request=_fill(svc.ChunkHybridSourceRequest().request, **parts)
        ),
    }


@pytest.mark.parametrize(
    "method",
    ["ExtractSourceAsync", "ConvertSource", "ConvertSourceBatch", "ChunkHybridSource"],
)
@pytest.mark.parametrize("parts", _body_cases())
def test_rejected_request_hides_input(method, parts, caplog):
    caplog.set_level(logging.DEBUG)
    error = _rejection(method, _requests(**parts)[method])
    assert SECRET not in error.details()
    assert SECRET not in _log_text(caplog)
    assert error.code() == grpc.StatusCode.INVALID_ARGUMENT
    # The client still learns which field is wrong, and why.
    assert "Input should be a valid URL" in error.details()
    assert "input_value" not in error.details()


@pytest.mark.parametrize("method", ["ConvertSource", "ConvertSourceBatch"])
def test_rejected_vlm_api_options_hide_input(method, caplog):
    caplog.set_level(logging.DEBUG)
    request = _requests()[method]
    api = request.request.options.vlm_pipeline_model_api
    api.headers["Authorization"] = SECRET
    error = _rejection(method, request)
    assert error.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert "Field required" in error.details()
    assert SECRET not in error.details()
    assert SECRET not in _log_text(caplog)


@pytest.mark.parametrize("parts", _body_cases())
def test_rejected_stream_hides_input(parts, caplog):
    caplog.set_level(logging.DEBUG)
    request = stream.StreamDocumentRequest(
        request=_fill(pb.ConvertDocumentRequest(), **parts)
    )

    async def send(channel):
        stub = stream_grpc.DoclingStreamingServiceStub(channel)
        return [item async for item in stub.StreamDocument(request)]

    last = asyncio.run(_call(send))[-1]
    assert last.error.code == stream.STREAM_ERROR_CODE_INVALID_ARGUMENT
    assert "Input should be a valid URL" in last.error.message
    assert SECRET not in str(last)
    assert SECRET not in _log_text(caplog)


class _Model(BaseModel):
    count: int


def _validation_error() -> ValidationError:
    with pytest.raises(ValidationError) as info:
        _Model.model_validate({"count": SECRET})
    return info.value


class _FailingOrchestrator(_FakeOrchestrator):
    async def enqueue(self, **kwargs):
        try:
            raise _validation_error()
        except ValidationError as exc:
            raise RuntimeError("enqueue failed") from exc


def test_unhandled_validation_error_is_logged_without_input(caplog):
    error = _rejection(
        "ConvertSource", _requests()["ConvertSource"], _FailingOrchestrator()
    )
    assert error.code() == grpc.StatusCode.INTERNAL
    text = _log_text(caplog)
    assert SECRET not in text
    # Still enough to debug: both errors, the field and the raising frame.
    assert "RuntimeError: enqueue failed" in text
    assert "count" in text
    assert "in enqueue" in text


def test_unhandled_stream_error_is_logged_without_input(caplog):
    request = stream.StreamDocumentRequest(request=_fill(pb.ConvertDocumentRequest()))

    async def send(channel):
        stub = stream_grpc.DoclingStreamingServiceStub(channel)
        with pytest.raises(grpc.aio.AioRpcError) as info:
            async for _ in stub.StreamDocument(request):
                pass
        return info.value

    error = asyncio.run(_call(send, _FailingOrchestrator()))
    assert error.code() == grpc.StatusCode.INTERNAL
    assert SECRET not in _log_text(caplog)
    assert "RuntimeError: enqueue failed" in _log_text(caplog)


def test_traceback_keeps_notes_and_grouped_errors_without_input():
    error = _validation_error()
    error.add_note("while reading page 3")
    text = public_traceback(ExceptionGroup("batch failed", [error, KeyError("k")]))
    assert SECRET not in text
    assert "batch failed" in text
    assert "count" in text
    assert "while reading page 3" in text
    assert "KeyError: 'k'" in text


@pytest.mark.parametrize(
    "method",
    ["ExtractSourceAsync", "ConvertSource", "ConvertSourceBatch", "ChunkHybridSource"],
)
@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("kind", ["s3", "databricks_volumes"])
def test_bad_generic_connector_config_is_invalid_argument(method, role, kind, caplog):
    """The connector factory rejects these inside the policy checks."""
    caplog.set_level(logging.DEBUG)
    part = pb.Source() if role == "source" else pb.Target()
    part.generic.kind = kind
    part.generic.attributes["access_key"].string_value = SECRET
    error = _rejection(method, _requests(**{role: part})[method])
    assert error.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert error.details()
    assert SECRET not in error.details()
    assert SECRET not in _log_text(caplog)


def test_debug_detail_hides_input():
    detail = build_public_http_detail(
        exc=_validation_error(), debug_enabled=True, fallback_message="x"
    )
    assert SECRET not in detail
    assert "count" in detail


def test_extract_policy_rejection_hides_input(monkeypatch):
    """REST and gRPC share this 422 text; server presets can hold API headers."""
    policy = build_service_policy(DoclingServeSettings(eng_kind=AsyncEngine.LOCAL))

    def _reject(options):
        raise _validation_error()

    monkeypatch.setattr(policy.extraction_manager, "resolve_extraction_model", _reject)
    body = _fill(_extract_body())
    with pytest.raises(HTTPException) as info:
        validate_extract_request(extract_sources_request_from_proto(body), policy)
    assert info.value.status_code == 422
    assert SECRET not in str(info.value.detail)
    assert "count" in str(info.value.detail)


# -------------------- unknown engine tags --------------------


@pytest.mark.parametrize("tags", [[99], [pb.VLM_ENGINE_TYPE_API, 99], [0]])
def test_unknown_supported_engine_is_rejected(tags):
    """Dropping the tag would lift the restriction: no list means every engine."""
    spec = pb.VlmModelSpec(name="n", default_repo_id="o/m", prompt="p")
    spec.response_format = pb.RESPONSE_FORMAT_MARKDOWN
    spec.supported_engines.extend(tags)
    with pytest.raises(ValueError, match="supported_engines"):
        _to_vlm_model_spec(spec)


@pytest.mark.parametrize("field", ["engine_overrides", "api_overrides"])
@pytest.mark.parametrize("tag", [0, 99])
def test_unknown_override_engine_is_rejected(field, tag):
    spec = pb.VlmModelSpec(name="n", default_repo_id="o/m", prompt="p")
    spec.response_format = pb.RESPONSE_FORMAT_MARKDOWN
    getattr(spec, field).add().engine_type = tag
    with pytest.raises(ValueError, match=field):
        _to_vlm_model_spec(spec)


@pytest.mark.parametrize(
    "config",
    [
        "vlm_pipeline_custom_config",
        "picture_description_custom_config",
        "code_formula_custom_config",
    ],
)
def test_unknown_engine_type_is_rejected(config):
    """An unknown engine must not run as the transformers default."""
    options = pb.ConvertDocumentOptions()
    message = getattr(options, config)
    message.model_spec.name = "n"
    message.model_spec.default_repo_id = "o/m"
    message.model_spec.prompt = "p"
    message.model_spec.response_format = pb.RESPONSE_FORMAT_MARKDOWN
    message.engine_options.engine_type = 99
    with pytest.raises(ValueError, match="engine_type"):
        to_convert_options(options)
    # Omitted and UNSPECIFIED look the same on the wire: the default stays.
    message.engine_options.engine_type = 0
    mapped = getattr(to_convert_options(options), config)
    assert mapped.engine_options.engine_type == VlmEngineType.TRANSFORMERS


def _wrapped(text: str) -> RuntimeError:
    """An error that was raised while the validation error was handled."""
    try:
        try:
            raise _validation_error()
        except ValidationError as exc:
            raise RuntimeError(text.format(exc=exc, errors=exc.errors())) from None
    except RuntimeError as wrapper:
        return wrapper


@pytest.mark.parametrize(
    "text",
    [
        "bad request: {exc}",
        "bad request: {errors}",
        "bad request: hunter2-SECRET",
    ],
    ids=["text", "error_list", "input"],
)
def test_copied_validation_text_is_hidden(text):
    """Text that copies a validation error in the chain must not show the input."""
    wrapper = _wrapped(text)
    wrapper.add_note(f"note: {wrapper.__context__}")
    log = public_traceback(wrapper)
    detail = build_public_http_detail(
        exc=wrapper, debug_enabled=True, fallback_message="x"
    )
    assert SECRET not in log
    assert SECRET not in detail
    assert "RuntimeError: bad request: " in log
    assert detail.startswith("bad request: ")
    assert "note: " in log
    # The cause was hidden with ``from None``, so only the copy can name it.
    assert log.count("Traceback") == 1


def test_copied_validation_text_keeps_field_and_reason():
    wrapper = _wrapped("bad request: {exc}")
    detail = build_public_http_detail(
        exc=wrapper, debug_enabled=True, fallback_message="x"
    )
    assert "1 validation error for _Model" in detail
    assert "count" in detail
    assert "[type=int_parsing]" in detail


def test_copied_validation_lines_are_hidden():
    """A copy that changes the line layout still has the lines with the input."""
    error = _validation_error()
    flat = " | ".join(line.strip() for line in str(error).splitlines())
    text = public_traceback(ExceptionGroup("batch", [RuntimeError(flat), error]))
    assert SECRET not in text
    assert "RuntimeError: 1 validation error for _Model | count | " in text


class _Source(BaseModel):
    url: str
    headers: dict[str, str]
    retries: int


def test_copied_nested_and_shortened_input_is_hidden():
    """Pydantic shortens a long input, and a missing field shows its siblings."""
    long_url = f"https://user:{SECRET}@example.com/{'a' * 200}"
    with pytest.raises(ValidationError) as info:
        _Source.model_validate(
            {"url": [long_url], "headers": {"Authorization": f"Bearer {SECRET}"}}
        )
    error = info.value
    assert long_url not in str(error)
    flat = " | ".join(line.strip() for line in str(error).splitlines())
    wrapper = ExceptionGroup(
        "batch", [RuntimeError(flat), RuntimeError(str(error.errors())), error]
    )
    text = public_traceback(wrapper)
    assert SECRET not in text
    assert "RuntimeError: 2 validation errors for _Source | url | " in text
    assert "Field required [type=missing]" in text


def test_text_without_a_validation_error_is_unchanged():
    error = RuntimeError(f"no validation error here: {SECRET}")
    assert public_error_text(error) == str(error)


class _CopyingOrchestrator(_FakeOrchestrator):
    async def enqueue(self, **kwargs):
        try:
            raise _validation_error()
        except ValidationError as exc:
            raise RuntimeError(f"enqueue failed: {exc}") from exc


def test_unhandled_copy_is_hidden_from_debug_detail_and_log(caplog, monkeypatch):
    monkeypatch.setattr(docling_serve_settings, "debug_error_details", True)
    error = _rejection(
        "ConvertSource", _requests()["ConvertSource"], _CopyingOrchestrator()
    )
    assert error.code() == grpc.StatusCode.INTERNAL
    assert SECRET not in (error.details() or "")
    assert "enqueue failed: 1 validation error for _Model" in error.details()
    assert SECRET not in _log_text(caplog)
    assert "RuntimeError: enqueue failed: " in _log_text(caplog)


def test_unhandled_error_log_has_the_exception_field(caplog):
    """The JSON log keeps a separate ``exception`` field; the text log prints once."""
    _rejection("ConvertSource", _requests()["ConvertSource"], _FailingOrchestrator())
    (record,) = [r for r in caplog.records if r.name == "docling_serve.grpc.server"]
    entry = json.loads(JSONLogFormatter().format(record))
    assert SECRET not in json.dumps(entry)
    assert entry["message"] == (
        "Unhandled error in /ai.docling.serve.v1.DoclingServeService/ConvertSource"
    )
    assert "RuntimeError: enqueue failed" in entry["exception"]
    assert "count" in entry["exception"]
    assert "in enqueue" in entry["exception"]
    for formatter in (logging.Formatter(), ColoredLogFormatter("%(message)s")):
        text = formatter.format(record)
        assert SECRET not in text
        assert text.count("RuntimeError: enqueue failed") == 1
