"""Request values must not reach gRPC error details or the server log.

A Pydantic ``ValidationError`` quotes the input it rejects. Source, target,
callback and VLM API configs can hold passwords, tokens and headers.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import weakref
from collections import ChainMap, UserDict, UserList, deque
from collections.abc import Sequence
from email.message import Message
from types import MappingProxyType
from urllib.error import HTTPError

import grpc
import pytest
from fastapi import HTTPException
from fastapi.exceptions import ResponseValidationError
from pydantic import BaseModel, ValidationError

from docling.models.inference_engines.vlm.base import VlmEngineType
from docling_jobkit.datamodel.task import Task

from docling_serve import logging_config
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
    _replaces_what_is_printed,
    build_public_http_detail,
    has_validation_error,
    log_public_error,
    public_error_text,
    public_exception_details,
    public_traceback,
)
from docling_serve.settings import (
    AsyncEngine,
    DoclingServeSettings,
    docling_serve_settings,
)

pytestmark = pytest.mark.unit

SECRET = "hunter2-SECRET"
WITHHELD = "<text withheld: linked to a validation error>"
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
    # Still enough to debug: both errors, the field and the raising frame. The
    # text of the wrapping error is withheld; its source line has the literal.
    assert f"RuntimeError: {WITHHELD}" in text
    assert 'raise RuntimeError("enqueue failed") from exc' in text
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
    assert f"RuntimeError: {WITHHELD}" in _log_text(caplog)
    assert 'raise RuntimeError("enqueue failed") from exc' in _log_text(caplog)


def test_traceback_keeps_grouped_errors_without_input():
    """Text and notes can copy the input, so only the validation error has text."""
    error = _validation_error()
    error.add_note(f"while reading {SECRET}")
    try:
        raise KeyError(SECRET)
    except KeyError as member:
        group = ExceptionGroup(f"batch failed for {SECRET}", [error, member])
    text = public_traceback(group)
    assert SECRET not in text
    assert f"ExceptionGroup: {WITHHELD}" in text
    assert "Group member 1:" in text
    assert "1 validation error for _Model\ncount\n" in text
    assert "<notes withheld: linked to a validation error>" in text
    assert "Group member 2:\nTraceback (most recent call last):\n  File" in text
    assert f"KeyError: {WITHHELD}" in text


def test_traceback_without_a_validation_error_is_unchanged():
    error = KeyError("k")
    error.add_note("while reading page 3")
    text = public_traceback(ExceptionGroup("batch failed", [error]))
    assert "ExceptionGroup: batch failed (1 sub-exception)" in text
    assert "KeyError: 'k'\nwhile reading page 3" in text
    assert public_error_text(RuntimeError(f"queue {SECRET}")) == f"queue {SECRET}"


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


def _linked(link: str, text: str) -> BaseException:
    """An error with ``text`` that has a validation error as ``link``."""
    error = _validation_error()
    try:
        try:
            raise error
        except ValidationError as exc:
            message = text.format(exc=exc, errors=exc.errors(), json=exc.json())
            if link == "cause":
                raise RuntimeError(message) from exc
            if link == "context":
                raise RuntimeError(message)
            if link == "hidden_context":
                raise RuntimeError(message) from None
            raise ExceptionGroup(message, [KeyError(message), exc]) from None
    except Exception as wrapper:
        wrapper.add_note(message)
        return wrapper


# A search for the copy cannot find every form: escaped, shortened, as bytes.
COPIES = [
    "bad request: {exc}",
    "bad request: {errors}",
    "bad request: {json}",
    "bad request: {json!r}",
    "bad request: " + SECRET[:-3],
    "bad request: hunter2-SECRET",
    "bad request: " + repr(SECRET.encode()),
    "bad request: " + SECRET.encode().hex(),
]


@pytest.mark.parametrize("link", ["cause", "context", "hidden_context", "group"])
@pytest.mark.parametrize("text", COPIES)
def test_text_linked_to_a_validation_error_is_withheld(link, text):
    wrapper = _linked(link, text)
    log = public_traceback(wrapper)
    detail = build_public_http_detail(
        exc=wrapper, debug_enabled=True, fallback_message="x"
    )
    assert SECRET[:-3] not in log
    assert SECRET.encode().hex() not in log
    assert detail == WITHHELD
    # The type, the frames and the note marker stay.
    assert f"{type(wrapper).__name__}: {WITHHELD}" in log
    assert "in _linked" in log
    assert "<notes withheld: linked to a validation error>" in log
    assert "bad request" not in log.replace('"bad request', "")


class _OwnArgs(Exception):
    """An error whose ``args`` hides what its text still prints."""

    @property
    def args(self):
        raise ValueError("no args")


class _HidingList(list):
    def __iter__(self):
        return iter(["safe"])


class _HidingTuple(tuple):
    def __iter__(self):
        return iter(["safe"])


class _YieldingSet(set):
    def __init__(self, item):
        super().__init__(["safe"])
        self._item = item

    def __iter__(self):
        yield self._item


class _YieldingFrozenset(frozenset):
    def __new__(cls, item):
        obj = super().__new__(cls, ["safe"])
        obj._item = item
        return obj

    def __iter__(self):
        yield self._item


class _YieldingDeque(deque):
    def __init__(self, item):
        super().__init__(["safe"])
        self._item = item

    def __iter__(self):
        yield self._item


class _HidingSet(set):
    def __iter__(self):
        return iter(["safe"])


class _HidingFrozenset(frozenset):
    def __iter__(self):
        return iter(["safe"])


class _HidingDeque(deque):
    def __iter__(self):
        return iter(["safe"])


class _HidingDict(dict):
    def keys(self):
        return {}.keys()

    def values(self):
        return {}.values()


class _SlotError(Exception):
    __slots__ = ("detail", "unset")

    def __str__(self):
        return str(self.detail)


class _ClassNotesError(Exception):
    __notes__ = (_validation_error(),)

    def __str__(self):
        return str(self.__notes__[0])


def _assigned(error, name, value):
    setattr(error, name, value)
    return error


class _EmptyLookingDict(dict):
    def __len__(self):
        return 0


class _DetailError(Exception):
    def __str__(self):
        return str(self.detail)


class _NoteSequence(Sequence):
    def __init__(self, *notes):
        self._notes = notes

    def __getitem__(self, index):
        return self._notes[index]

    def __len__(self):
        return len(self._notes)


def _raise_validation_error(self):
    raise _validation_error()


class _NotesRaiseError(Exception):
    __notes__ = property(_raise_validation_error)


class _CauseRaisesError(Exception):
    __cause__ = property(_raise_validation_error)


class _CausePropertyError(Exception):
    __cause__ = property(lambda self: _validation_error())


class _ContextPropertyError(Exception):
    __context__ = property(lambda self: _validation_error())


class _MembersPropertyError(ExceptionGroup):
    exceptions = property(lambda self: (_validation_error(),))


class _GetattributeError(ExceptionGroup):
    """Gives a validation error for one name, without a property."""

    def __new__(cls, name):
        return super().__new__(cls, "failed", [KeyError()])

    def __init__(self, name):
        self.name = name

    def __getattribute__(self, name):
        if name == object.__getattribute__(self, "name"):
            error = _validation_error()
            return (error,) if name == "exceptions" else error
        return super().__getattribute__(name)


def _raise_attribute_error(self):
    raise AttributeError(_validation_error())


class _CauseRaisesAttributeError(Exception):
    __cause__ = property(_raise_attribute_error)


class _TracebackRaisesError(Exception):
    __traceback__ = property(_raise_validation_error)


class _SuppressRaisesError(Exception):
    __suppress_context__ = property(_raise_validation_error)


class _SecondReadError(Exception):
    """Has no notes at first, and a validation error in them later."""

    reads = 0

    @property
    def __notes__(self):
        self.reads += 1
        return [] if self.reads == 1 else [_validation_error()]


class _GivesNotesError(Exception):
    """Gives notes that are not in its ``__dict__``."""

    def __getattr__(self, name):
        if name == "__notes__":
            return [_validation_error()]
        raise AttributeError(name)


class _TextPropertyError(SyntaxError):
    text = property(lambda self: f"value = {SECRET}")


class _SaysItIsAGroupError(Exception):
    __class__ = property(lambda self: ExceptionGroup)
    exceptions = property(lambda self: (_validation_error(),))


class _NotesConstantError(Exception):
    __notes__ = f"value = {SECRET}"


class _EmptyClassDict(type):
    def __getattribute__(cls, name):
        if name == "__dict__":
            return {}
        return (cls,) if name == "__mro__" else super().__getattribute__(name)


class _HiddenPropertyError(Exception, metaclass=_EmptyClassDict):
    __cause__ = property(lambda self: _validation_error())


class _ConstantCauseError(Exception):
    __cause__ = None


class _HiddenAttributesError(_DetailError):
    __dict__ = property(lambda self: {})


class _NoAttributesError(Exception):
    __dict__ = property(lambda self: None)


class _FalseIterator:
    """An iterator that is false in a condition although it has items."""

    def __init__(self, items):
        self._items = iter(items)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._items)

    def __bool__(self):
        return False


class _FalseIteratorDeque(deque):
    def __iter__(self):
        return _FalseIterator(deque.__iter__(self))


class _HidingOSError(OSError):
    filename = "safe"
    filename2 = "safe2"


class _RaisingList(list):
    def __iter__(self):
        raise RuntimeError("no items")


def _holders():
    """Errors that print a validation error they are not linked to."""
    error = _validation_error()
    cyclic: list = [error]
    cyclic.insert(0, cyclic)
    yield "argument", RuntimeError(error)
    yield "second_argument", RuntimeError("enqueue failed", error)
    yield "list", RuntimeError([error])
    yield "tuple_in_dict", RuntimeError({"errors": ("a", error)})
    yield "dict_key", RuntimeError({error: 1})
    yield "set", RuntimeError({error})
    yield "cyclic_list", RuntimeError(cyclic)
    yield "wrapped_argument", RuntimeError(ValueError(error))
    yield "overridden_args", _OwnArgs(error)
    yield "list_hiding_its_items", RuntimeError(_HidingList([error]))
    yield "tuple_hiding_its_items", RuntimeError(_HidingTuple([error]))
    yield "deque_yielding_error", RuntimeError(_YieldingDeque(error))
    yield "deque_with_false_iterator", RuntimeError(_FalseIteratorDeque([error]))
    yield "user_list", RuntimeError(UserList([error]))
    yield "user_dict", RuntimeError(UserDict(a=error))
    yield "chain_map", RuntimeError(ChainMap({}, {"a": error}))
    yield "mapping_proxy", RuntimeError(MappingProxyType({"a": error}))
    yield "http_detail", HTTPException(status_code=500, detail=error)  # type: ignore[arg-type]
    yield "os_error_filename", OSError(5, "failed", error)
    yield (
        "proxy_of_hiding_dict",
        RuntimeError(MappingProxyType(_HidingDict({"a": error}))),
    )
    yield "slot", _assigned(_SlotError("failed"), "detail", error)
    yield (
        "attributes_that_look_empty",
        _assigned(_DetailError("failed"), "__dict__", _EmptyLookingDict(detail=error)),
    )
    yield (
        "attributes_hidden_by_a_property",
        _assigned(_HiddenAttributesError("failed"), "detail", error),
    )
    yield "class_notes", _ClassNotesError("failed")
    yield "os_error_strerror", _assigned(OSError(5, "failed"), "strerror", error)
    yield "os_error_errno", _assigned(OSError(5, "failed"), "errno", error)
    yield "syntax_error_msg", _assigned(SyntaxError("failed"), "msg", error)
    yield (
        "unicode_error_reason",
        _assigned(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), "reason", error),
    )
    yield "os_error_overridden_filename", _HidingOSError(5, "failed", error)
    yield "os_error_overridden_filename2", _HidingOSError(5, "failed", "a", None, error)
    yield "group_member", ExceptionGroup("batch", [RuntimeError(error)])


@pytest.mark.parametrize(
    "error", [pytest.param(error, id=name) for name, error in _holders()]
)
def test_validation_error_in_an_argument_is_withheld(error, caplog):
    """``RuntimeError(validation_error)`` prints it, with no cause or context."""
    if not isinstance(error, ExceptionGroup):
        assert SECRET in str(error)
    assert public_error_text(error) == WITHHELD
    assert SECRET not in public_traceback(error)
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1, "failed", (), (type(error), error, None)
    )
    for formatter in (JSONLogFormatter(), ColoredLogFormatter("%(message)s")):
        assert SECRET not in formatter.format(record)


@pytest.mark.parametrize(
    "holder",
    [
        pytest.param(_HidingSet([_validation_error()]), id="set_stored"),
        pytest.param(_HidingFrozenset([_validation_error()]), id="frozenset_stored"),
        pytest.param(_HidingDeque([_validation_error()]), id="deque_stored"),
        pytest.param(_YieldingSet(_validation_error()), id="set_iterated"),
        pytest.param(_YieldingFrozenset(_validation_error()), id="frozenset_iterated"),
    ],
)
def test_validation_error_stored_or_iterated_is_withheld(holder):
    """Python 3.13 prints the stored items of a set, 3.12 the iterated ones.

    Both count on every version, so this has no check that ``str`` shows the
    input.
    """
    error = RuntimeError(holder)
    assert public_error_text(error) == WITHHELD
    assert SECRET not in public_traceback(error)


def _noted(note):
    error = RuntimeError("queue is down")
    error.__notes__ = note
    return error


@pytest.mark.parametrize(
    "note",
    [
        pytest.param([_validation_error()], id="item"),
        pytest.param(_NoteSequence(_validation_error()), id="custom_sequence"),
        pytest.param(_validation_error(), id="not_a_list"),
        pytest.param([{"a": _validation_error()}], id="in_a_dict"),
    ],
)
def test_validation_error_in_a_note_is_withheld(note):
    text = public_traceback(_noted(note))
    assert SECRET not in text
    assert f"RuntimeError: {WITHHELD}\n<notes withheld" in text


class _Unreadable:
    """Raises when it is asked for its class, as a lazy proxy without a target does."""

    @property
    def __class__(self):
        raise RuntimeError("no target")


class _BadMapping(UserDict):
    def keys(self):
        raise RuntimeError("no keys")


class _BadCause(RuntimeError):
    @property
    def __cause__(self):
        raise RuntimeError("no cause")


def test_argument_that_cannot_be_read_is_withheld(caplog):
    for argument in (_Unreadable(), MappingProxyType(_BadMapping(a=1))):
        error = RuntimeError("queue is down", argument)
        assert public_error_text(error) == WITHHELD
        assert f"RuntimeError: {WITHHELD}" in public_traceback(error)
        log_public_error(logging.getLogger("test"), "failed", error)
    assert _log_text(caplog).count("failed\nTraceback") == 2


def test_error_with_its_own_cause_attribute_is_withheld():
    """Whatever the attribute does: it can do something else when printed."""
    error = _BadCause("queue is down")
    assert public_error_text(error) == WITHHELD
    assert "queue is down" not in public_traceback(error)


def test_list_that_raises_does_not_hide_the_text():
    """The interpreter prints it too: it does not call the override."""
    error = RuntimeError(_RaisingList(["queue is down"]))
    assert "queue is down" in public_error_text(error)
    assert "queue is down" in public_traceback(error)


def test_argument_without_a_validation_error_is_printed():
    error = RuntimeError("queue is down", {"queue": ["convert"]}, ValueError("full"))
    assert public_error_text(error) == str(error)


def test_unbounded_container_walk_stops_and_withholds():
    """A container whose wrapper property generates fresh objects must not loop."""

    class _WalkDidNotStop(BaseException):
        pass

    reads = 0

    class _GrowingUserList(UserList):
        def __init__(self):
            pass

        @property
        def data(self):
            nonlocal reads
            reads += 1
            if reads > 60_000:
                raise _WalkDidNotStop("walk did not bound visited objects")
            return [_GrowingUserList()]

    assert public_error_text(RuntimeError(_GrowingUserList())) == WITHHELD


@pytest.mark.parametrize("base", [set, frozenset, deque])
def test_endless_iterator_stops_and_withholds(base):
    """The limit must count the items as they are read, not after the last."""

    class _WalkDidNotStop(BaseException):
        pass

    class _Endless(base):
        def __iter__(self):
            yield from range(200_000)
            raise _WalkDidNotStop("walk read past its limit")

    assert public_error_text(RuntimeError(_Endless([1]))) == WITHHELD


def test_containers_that_make_containers_stop_at_the_limit():
    """Each container adds few items, but the walk must not collect them all."""

    class _WalkDidNotStop(BaseException):
        pass

    made = 0

    class _Growing(deque):
        def __iter__(self):
            nonlocal made
            for _ in range(1000):
                made += 1
                if made > 60_000:
                    raise _WalkDidNotStop("walk collected past its limit")
                yield _Growing()

    assert public_error_text(RuntimeError(_Growing())) == WITHHELD


def test_endless_keys_of_a_mapping_proxy_stop_at_the_limit():
    class _WalkDidNotStop(BaseException):
        pass

    class _EndlessKeys(dict):
        def keys(self):
            yield from range(60_000)
            raise _WalkDidNotStop("walk read past its limit")

    error = RuntimeError(MappingProxyType(_EndlessKeys()))
    assert public_error_text(error) == WITHHELD


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(_NotesRaiseError("failed"), id="notes_raise"),
        pytest.param(_CauseRaisesError("failed"), id="cause_raises"),
        pytest.param(_CausePropertyError("failed"), id="cause"),
        pytest.param(_ContextPropertyError("failed"), id="context"),
        pytest.param(_MembersPropertyError("failed", [KeyError()]), id="members"),
        pytest.param(_GetattributeError("__cause__"), id="getattribute_cause"),
        pytest.param(_GetattributeError("__context__"), id="getattribute_context"),
        pytest.param(_GetattributeError("exceptions"), id="getattribute_members"),
        pytest.param(_CauseRaisesAttributeError("failed"), id="attribute_error"),
        pytest.param(_TracebackRaisesError("failed"), id="traceback_raises"),
        pytest.param(_SuppressRaisesError("failed"), id="suppress_raises"),
        pytest.param(_SecondReadError("failed"), id="second_read"),
        pytest.param(_GivesNotesError("failed"), id="getattr_notes"),
        pytest.param(_TextPropertyError("failed"), id="syntax_error_text"),
        pytest.param(_SaysItIsAGroupError("failed"), id="other_class"),
        pytest.param(_NotesConstantError("failed"), id="notes_constant"),
        pytest.param(_HiddenPropertyError("failed"), id="hidden_by_metaclass"),
    ],
)
def test_validation_error_from_a_property_is_withheld(error):
    """The interpreter prints what these return, and an error that they raise."""
    text, stacktrace = public_exception_details(error)
    assert text == WITHHELD
    assert SECRET not in stacktrace
    record = logging.LogRecord(
        "test", logging.ERROR, __file__, 1, "failed", (), (type(error), error, None)
    )
    for formatter in (JSONLogFormatter(), ColoredLogFormatter("%(message)s")):
        assert SECRET not in formatter.format(record)


def _error_classes():
    found = set()
    pending = [BaseException]
    while pending:
        cls = pending.pop()
        if cls not in found and cls.__module__ != __name__:
            found.add(cls)
            pending += type.__subclasses__(cls)
    return found


def test_no_imported_error_class_is_withheld_for_its_attributes():
    classes = _error_classes()
    assert len(classes) > 200
    withheld = {
        f"{cls.__module__}.{cls.__qualname__}"
        for cls in classes
        if _replaces_what_is_printed(cls)
    }
    assert withheld == set()


@pytest.mark.parametrize("cls", [_NoAttributesError, _ConstantCauseError])
def test_harmless_attribute_of_a_class_keeps_the_text(cls):
    assert public_error_text(cls("disk full")) == "disk full"


def test_http_error_of_the_standard_library_keeps_its_text():
    error = HTTPError("http://example.test/", 404, "Not Found", Message(), None)
    assert public_error_text(error) == "HTTP Error 404: Not Found"


def test_ray_error_keeps_its_text_without_a_validation_error():
    """Ray makes a class for each error, and passes on what the error has."""
    ray_errors = pytest.importorskip("ray.exceptions")
    cause = ConnectionError("Connection refused")
    cause.add_note("redis.internal:6379")
    error = ray_errors.RayTaskError("health", "remote traceback", cause)
    text, stacktrace = public_exception_details(error.as_instanceof_cause())
    assert "remote traceback" in text
    assert "redis.internal:6379" in stacktrace

    cause.__cause__ = _validation_error()
    text, stacktrace = public_exception_details(error.as_instanceof_cause())
    assert text == WITHHELD
    assert SECRET not in stacktrace


def test_error_whose_notes_cannot_be_read_keeps_its_text():
    class _NotesFail(Exception):
        def __getattr__(self, name):
            raise KeyError(name)

    assert public_error_text(_NotesFail("disk full")) == "disk full"


def test_error_class_is_not_kept_after_the_check():
    error_class = type("_ForOneError", (Exception,), {"__slots__": ("detail",)})
    assert public_error_text(error_class("disk full")) == "disk full"
    kept = weakref.ref(error_class)
    del error_class
    gc.collect()
    assert kept() is None


def test_object_of_an_attribute_error_is_not_searched():
    """``AttributeError.obj`` is not printed, and it can be large."""
    with pytest.raises(AttributeError) as caught:
        list(range(60_000)).missing  # type: ignore[attr-defined]
    assert public_error_text(caught.value) == str(caught.value)


def test_plain_error_of_a_json_record_is_checked_once(monkeypatch):
    checks = []

    def counted(exc):
        checks.append(exc)
        return has_validation_error(exc)

    monkeypatch.setattr(logging_config, "has_validation_error", counted)
    error = RuntimeError("queue down")
    record = logging.LogRecord(
        "name", logging.ERROR, "path", 1, "failed", (), (RuntimeError, error, None)
    )
    entry = json.loads(JSONLogFormatter().format(record))
    assert entry["exception"] == "RuntimeError: queue down"
    assert checks == [error]


def test_response_validation_error_of_fastapi_is_withheld():
    """It is not a Pydantic error, and its text quotes the rejected response."""
    error = ResponseValidationError(
        [{"type": "int_parsing", "loc": ("response",), "msg": "m", "input": SECRET}]
    )
    assert SECRET in str(error)
    assert public_error_text(error) == WITHHELD
    assert SECRET not in public_traceback(error)


@pytest.mark.parametrize("levels", [10, 11, 3000])
def test_nested_groups_are_cut_as_the_interpreter_cuts_them(levels):
    error: Exception = _validation_error()
    for _ in range(levels):
        error = ExceptionGroup("batch", [error])
    text = public_traceback(error)
    assert SECRET not in text
    assert text.count("ExceptionGroup") == min(levels, 11)
    assert ("<group not shown: nested too deep>" in text) == (levels > 10)


def test_escaped_input_in_a_copy_is_withheld():
    """An input with a backslash has another form in ``errors()`` text."""
    with pytest.raises(ValidationError) as info:
        _Model.model_validate({"count": f"dom\\{SECRET}\n"})
    try:
        raise RuntimeError(f"rejected: {info.value.errors()}") from info.value
    except RuntimeError as wrapper:
        text = public_traceback(wrapper)
    assert SECRET not in text
    assert "[type=int_parsing]" in text


def test_deep_input_does_not_fail():
    """The input is not read, so its depth has no effect."""
    deep: list = []
    for _ in range(900):
        deep = [deep]
    with pytest.raises(ValidationError) as info:
        _Model.model_validate({"count": deep})
    try:
        raise RuntimeError("enqueue failed") from info.value
    except RuntimeError as wrapper:
        assert f"RuntimeError: {WITHHELD}" in public_traceback(wrapper)


def test_short_inputs_do_not_change_the_text_size():
    """The text is not searched, so the input cannot make the output grow."""
    pieces = ["in", "pu", "re", "mo", "ve", "d", "<", ">", "e", "t"] * 4
    with pytest.raises(ValidationError) as info:
        _Model.model_validate({"count": pieces})
    try:
        raise RuntimeError("enqueue failed for this input") from info.value
    except RuntimeError as wrapper:
        assert public_error_text(wrapper) == WITHHELD
        assert len(public_traceback(wrapper)) < 2000


class _BadStr(Exception):
    def __str__(self) -> str:
        raise ValueError("no text")


class _BadNoteList(list):
    def __iter__(self):
        raise ValueError("no notes")


class _BadNotes(Exception):
    @property
    def __notes__(self):
        raise ValueError("no notes")


def _bad_errors():
    """Chains and notes that the formatting code must not fail on."""
    plain = _BadStr()
    yield "str", plain
    linked = _BadStr()
    linked.__cause__ = _validation_error()
    yield "str_linked", linked
    yield "notes_raise", _BadNotes("queue is down")
    for name, notes in [
        ("note_type", [_BadStr(), 5]),
        ("notes_type", 5),
        ("notes_iteration", _BadNoteList(["a"])),
    ]:
        noted = RuntimeError("queue is down")
        noted.__notes__ = notes  # type: ignore[assignment]
        yield name, noted
    cycle = RuntimeError("a")
    cycle.__cause__ = RuntimeError("b")
    cycle.__cause__.__context__ = cycle
    yield "cycle", cycle


@pytest.mark.parametrize(
    "error",
    [pytest.param(error, id=name) for name, error in _bad_errors()],
)
def test_public_text_does_not_raise_for_a_bad_error(error, caplog):
    assert isinstance(public_error_text(error), str)
    text = public_traceback(error)
    assert type(error).__name__ in text
    log_public_error(logging.getLogger("test"), "failed", error)
    assert _log_text(caplog).startswith("failed\nTraceback")


def test_bad_str_prints_as_the_interpreter_does():
    assert public_error_text(_BadStr()) == "<exception str() failed>"
    noted = RuntimeError("queue is down")
    noted.__notes__ = [_BadStr(), 5]  # type: ignore[list-item]
    assert public_traceback(noted).endswith(
        "RuntimeError: queue is down\n<exception str() failed>\n5"
    )


def test_validation_error_that_cannot_list_its_errors(monkeypatch):
    error = _validation_error()
    monkeypatch.setattr(
        ValidationError, "title", property(lambda self: 1 / 0), raising=False
    )
    assert public_error_text(error) == "<exception str() failed>"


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
    assert error.details() == WITHHELD
    assert SECRET not in _log_text(caplog)
    assert f"RuntimeError: {WITHHELD}" in _log_text(caplog)
    assert "1 validation error for _Model" in _log_text(caplog)


def test_unhandled_error_log_has_the_exception_field(caplog):
    """The JSON log keeps a separate ``exception`` field; the text log prints once."""
    _rejection("ConvertSource", _requests()["ConvertSource"], _FailingOrchestrator())
    (record,) = [r for r in caplog.records if r.name == "docling_serve.grpc.server"]
    entry = json.loads(JSONLogFormatter().format(record))
    assert SECRET not in json.dumps(entry)
    assert entry["message"] == (
        "Unhandled error in /ai.docling.serve.v1.DoclingServeService/ConvertSource"
    )
    assert f"RuntimeError: {WITHHELD}" in entry["exception"]
    assert "count" in entry["exception"]
    assert "in enqueue" in entry["exception"]
    for formatter in (logging.Formatter(), ColoredLogFormatter("%(message)s")):
        text = formatter.format(record)
        assert SECRET not in text
        assert text.count(f"RuntimeError: {WITHHELD}") == 1
