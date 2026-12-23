"""An unknown enum tag in a gRPC request is an error, not a silent default.

A client built from a newer proto can send a tag this build does not name.
The request mapping must reject the tag and name the field. It must not run
the request with a default the client did not ask for.
"""

from __future__ import annotations

import asyncio

import grpc
import pytest

from docling.datamodel.base_models import InputFormat, OutputFormat
from docling.datamodel.pipeline_options import PdfBackend
from docling_jobkit.datamodel.task import Task

import docling_serve.grpc.mapping as mapping_mod
from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2 as svc,
    docling_serve_pb2_grpc as svc_grpc,
    docling_serve_stream_pb2 as stream,
    docling_serve_stream_pb2_grpc as stream_grpc,
    docling_serve_types_pb2 as pb,
)
from docling_serve.grpc.mapping import (
    requested_output_formats,
    to_convert_options,
    to_pdf_backend_options,
)
from docling_serve.grpc.server import DoclingServeGrpcService, PublicErrorInterceptor
from docling_serve.grpc.streaming import DoclingStreamingGrpcService
from docling_serve.policy import build_service_policy
from docling_serve.settings import AsyncEngine, DoclingServeSettings

pytestmark = pytest.mark.unit

UNKNOWN = 999

# Optional enum fields of ConvertDocumentOptions, with the mapper each one uses
# and a tag the proto defines.
SCALAR_FIELDS = {
    "image_export_mode": ("_map_image_ref_mode", pb.IMAGE_REF_MODE_EMBEDDED),
    "ocr_engine": ("_map_ocr_engine", pb.OCR_ENGINE_EASYOCR),
    "pdf_backend": ("_map_pdf_backend", pb.PDF_BACKEND_PYPDFIUM2),
    "pipeline": ("_map_pipeline", pb.PROCESSING_PIPELINE_STANDARD),
    "table_mode": ("_map_table_mode", pb.TABLE_FORMER_MODE_FAST),
    "vlm_pipeline_model": ("_map_vlm_model_type", pb.VLM_MODEL_TYPE_SMOLDOCLING),
}
REPEATED_FIELDS = {
    "from_formats": ("_map_input_format", pb.INPUT_FORMAT_PDF),
    "to_formats": ("_map_output_format", pb.OUTPUT_FORMAT_MARKDOWN),
}
VLM_LOCAL_FIELDS = {
    "inference_framework": (
        "_map_inference_framework",
        pb.INFERENCE_FRAMEWORK_TRANSFORMERS,
    ),
    "transformers_model_type": (
        "_map_transformers_model_type",
        pb.TRANSFORMERS_MODEL_TYPE_AUTOMODEL,
    ),
}


def _scalar_options(field: str, tag: int) -> pb.ConvertDocumentOptions:
    options = pb.ConvertDocumentOptions()
    setattr(options, field, tag)
    return options


def _repeated_options(field: str, *tags: int) -> pb.ConvertDocumentOptions:
    options = pb.ConvertDocumentOptions()
    getattr(options, field).extend(tags)
    return options


def _vlm_local_options(field: str, tag: int) -> pb.ConvertDocumentOptions:
    options = pb.ConvertDocumentOptions()
    local = options.vlm_pipeline_model_local
    local.repo_id = "org/model"
    local.response_format = pb.RESPONSE_FORMAT_MARKDOWN
    local.inference_framework = pb.INFERENCE_FRAMEWORK_TRANSFORMERS
    setattr(local, field, tag)
    return options


LABEL_PARENTS = (
    "picture_description_local",
    "picture_description_api",
    "picture_description_custom_config",
)
LABEL_LISTS = ("classification_allow", "classification_deny")


def _label_options(parent: str, name: str, *tags: int) -> pb.ConvertDocumentOptions:
    options = pb.ConvertDocumentOptions()
    message = getattr(options, parent)
    if parent == "picture_description_local":
        message.repo_id = "org/model"
    elif parent == "picture_description_api":
        message.url = "https://example.com/v1/chat/completions"
    else:
        message.engine_options.engine_type = pb.VLM_ENGINE_TYPE_TRANSFORMERS
        message.model_spec.name = "model"
        message.model_spec.default_repo_id = "org/model"
        message.model_spec.prompt = "Describe the picture."
        message.model_spec.response_format = pb.RESPONSE_FORMAT_MARKDOWN
    getattr(message, name).extend(tags)
    return options


def _label_cases(*extra: int):
    known = pb.PICTURE_CLASSIFICATION_LABEL_BAR_CHART
    for parent in LABEL_PARENTS:
        for name in LABEL_LISTS:
            yield pytest.param(
                f"{parent}.{name}",
                _label_options(parent, name, known, *extra),
                id=f"{parent}.{name}",
            )


def _unknown_tag_cases():
    yield from _label_cases(UNKNOWN)
    for field in SCALAR_FIELDS:
        yield pytest.param(field, _scalar_options(field, UNKNOWN), id=field)
    for field, (_, known) in REPEATED_FIELDS.items():
        yield pytest.param(field, _repeated_options(field, known, UNKNOWN), id=field)
    for field in VLM_LOCAL_FIELDS:
        yield pytest.param(
            f"vlm_pipeline_model_local.{field}",
            _vlm_local_options(field, UNKNOWN),
            id=f"vlm_local_{field}",
        )


def _unsupported_tag_cases():
    """A tag the proto defines, mapped by a mapper that does not know it."""
    for field, (mapper, known) in SCALAR_FIELDS.items():
        yield pytest.param(mapper, _scalar_options(field, known), field, id=field)
    for field, (mapper, known) in REPEATED_FIELDS.items():
        yield pytest.param(mapper, _repeated_options(field, known), field, id=field)
    for field, (mapper, known) in VLM_LOCAL_FIELDS.items():
        yield pytest.param(
            mapper, _vlm_local_options(field, known), field, id=f"vlm_local_{field}"
        )
    for case in _label_cases():
        field, options = case.values
        yield pytest.param(
            "_map_picture_classification_label", options, field, id=case.id
        )


# -------------------- mapper --------------------


@pytest.mark.parametrize(("field", "options"), list(_unknown_tag_cases()))
def test_unknown_tag_is_rejected_with_field_and_tag(field, options):
    with pytest.raises(ValueError) as info:
        to_convert_options(options)
    assert field in str(info.value)
    assert str(UNKNOWN) in str(info.value)


@pytest.mark.parametrize(("mapper", "options", "field"), list(_unsupported_tag_cases()))
def test_tag_the_installed_docling_lacks_is_rejected(
    monkeypatch, mapper, options, field
):
    monkeypatch.setattr(mapping_mod, mapper, lambda value: None)
    with pytest.raises(ValueError) as info:
        to_convert_options(options)
    assert field in str(info.value)
    assert "not supported by the installed docling" in str(info.value)


@pytest.mark.parametrize("field", SCALAR_FIELDS)
def test_explicit_unspecified_scalar_keeps_the_default(field):
    options = _scalar_options(field, 0)
    assert options.HasField(field)
    mapped = to_convert_options(options)
    assert field not in mapped.model_fields_set
    assert getattr(mapped, field) == getattr(to_convert_options(None), field)


def test_explicit_unspecified_vlm_local_field_is_the_same_as_omitted():
    mapped = to_convert_options(_vlm_local_options("transformers_model_type", 0))
    local = mapped.vlm_pipeline_model_local
    assert "transformers_model_type" not in local.model_fields_set
    # inference_framework has no model default: 0 and omitted are both "missing".
    with pytest.raises(ValueError, match="Field required"):
        to_convert_options(_vlm_local_options("inference_framework", 0))


@pytest.mark.parametrize("field", REPEATED_FIELDS)
def test_unspecified_in_a_repeated_field_is_rejected(field):
    known = REPEATED_FIELDS[field][1]
    with pytest.raises(ValueError) as info:
        to_convert_options(_repeated_options(field, known, 0))
    assert field in str(info.value)
    assert "UNSPECIFIED" in str(info.value)


@pytest.mark.parametrize(("field", "options"), list(_label_cases(0)))
def test_unspecified_label_is_rejected(field, options):
    with pytest.raises(ValueError) as info:
        to_convert_options(options)
    assert field in str(info.value)
    assert "UNSPECIFIED" in str(info.value)


def test_allow_list_of_unknown_labels_does_not_become_no_filter():
    """An empty allow list is no filter in docling: every picture is described."""
    options = _label_options("picture_description_api", "classification_allow", UNKNOWN)
    with pytest.raises(ValueError, match="classification_allow"):
        to_convert_options(options)


@pytest.mark.parametrize("parent", LABEL_PARENTS)
def test_known_and_omitted_labels_are_unchanged(parent):
    from docling_core.types.doc import PictureClassificationLabel

    known = pb.PICTURE_CLASSIFICATION_LABEL_BAR_CHART
    mapped = getattr(
        to_convert_options(_label_options(parent, "classification_allow", known)),
        parent,
    )
    assert mapped.classification_allow == [PictureClassificationLabel.BAR_CHART]
    assert "classification_deny" not in mapped.model_fields_set
    omitted = getattr(
        to_convert_options(_label_options(parent, "classification_allow")), parent
    )
    assert "classification_allow" not in omitted.model_fields_set


def test_negative_pipeline_tag_is_rejected():
    options = pb.ConvertDocumentOptions()
    options.pipeline = -1
    with pytest.raises(ValueError, match="pipeline tag -1 is unknown"):
        to_convert_options(options)


def test_typed_ocr_enum_says_an_empty_raw_companion_is_empty():
    options = pb.ConvertDocumentOptions()
    options.rapidocr.backend = UNKNOWN
    options.rapidocr.backend_raw = ""
    with pytest.raises(ValueError) as info:
        to_convert_options(options)
    assert "backend_raw is empty" in str(info.value)
    assert "absent" not in str(info.value)


def test_omitted_fields_keep_the_defaults():
    mapped = to_convert_options(pb.ConvertDocumentOptions())
    assert mapped.model_fields_set == set()


def test_known_tags_still_map():
    options = pb.ConvertDocumentOptions(
        from_formats=[pb.INPUT_FORMAT_PDF, pb.INPUT_FORMAT_DOCX],
        to_formats=[pb.OUTPUT_FORMAT_MARKDOWN],
        pdf_backend=pb.PDF_BACKEND_PYPDFIUM2,
    )
    mapped = to_convert_options(options)
    assert mapped.from_formats == [InputFormat.PDF, InputFormat.DOCX]
    assert mapped.to_formats == [OutputFormat.MARKDOWN]
    assert mapped.pdf_backend == PdfBackend.PYPDFIUM2
    assert requested_output_formats(options) == {OutputFormat.MARKDOWN}


@pytest.mark.parametrize("tags", [(UNKNOWN,), (pb.OUTPUT_FORMAT_JSON, UNKNOWN), (0,)])
def test_requested_output_formats_rejects_a_bad_tag(tags):
    with pytest.raises(ValueError, match="to_formats"):
        requested_output_formats(_repeated_options("to_formats", *tags))


def test_pdf_backend_options_reject_an_unknown_backend_tag():
    options = _scalar_options("pdf_backend", UNKNOWN)
    options.pdf_backend_options.enforce_same_font = True
    with pytest.raises(ValueError, match=f"pdf_backend tag {UNKNOWN}"):
        to_pdf_backend_options(options)


def test_typed_ocr_enum_names_the_unknown_tag():
    options = pb.ConvertDocumentOptions()
    options.rapidocr.backend = UNKNOWN
    with pytest.raises(ValueError) as info:
        to_convert_options(options)
    assert "backend" in str(info.value)
    assert str(UNKNOWN) in str(info.value)


def test_raw_companion_still_carries_an_unknown_tag():
    ocr = pb.ConvertDocumentOptions()
    ocr.rapidocr.backend = UNKNOWN
    ocr.rapidocr.backend_raw = "future-backend"
    assert to_convert_options(ocr).ocr_custom_config["backend"] == "future-backend"

    preset = pb.ConvertDocumentOptions()
    preset.vlm_pipeline_preset = UNKNOWN
    preset.vlm_pipeline_preset_raw = "future-preset"
    assert to_convert_options(preset).vlm_pipeline_preset == "future-preset"


# -------------------- real servicer on loopback --------------------


class _RecordingOrchestrator:
    def __init__(self) -> None:
        self.enqueued = 0

    async def enqueue(self, **kwargs):
        self.enqueued += 1
        return Task(task_id="t", task_type=kwargs["task_type"])

    async def get_queue_position(self, task_id):
        return 0


async def _call(send, orchestrator):
    # The policy must not reject the request first: the mapping is under test.
    settings = DoclingServeSettings(
        eng_kind=AsyncEngine.LOCAL,
        enable_remote_services=True,
        allow_custom_picture_description_config=True,
    )
    service = DoclingServeGrpcService(
        orchestrator=orchestrator,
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


def _source() -> pb.Source:
    return pb.Source(http=pb.HttpSource(url="https://example.com/a.pdf"))


def _request(method: str, options: pb.ConvertDocumentOptions):
    if method == "ConvertSourceBatch":
        request = svc.ConvertSourceBatchRequest()
        request.request.target.presigned_url.SetInParent()
        request.request.options.CopyFrom(options)
    elif method.startswith("Chunk"):
        request = getattr(svc, f"{method}Request")()
        request.request.convert_options.CopyFrom(options)
    else:
        request = getattr(svc, f"{method}Request")()
        request.request.options.CopyFrom(options)
    request.request.sources.append(_source())
    return request


UNARY_METHODS = [
    "ConvertSource",
    "ConvertSourceAsync",
    "ConvertSourceBatch",
    "ChunkHierarchicalSource",
    "ChunkHybridSourceAsync",
]


@pytest.mark.parametrize("method", UNARY_METHODS)
@pytest.mark.parametrize(("field", "options"), list(_unknown_tag_cases()))
def test_servicer_rejects_unknown_tag_as_invalid_argument(method, field, options):
    orchestrator = _RecordingOrchestrator()

    async def send(channel):
        stub = svc_grpc.DoclingServeServiceStub(channel)
        with pytest.raises(grpc.aio.AioRpcError) as info:
            await getattr(stub, method)(_request(method, options))
        return info.value

    error = asyncio.run(_call(send, orchestrator))
    assert error.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert field in error.details()
    assert str(UNKNOWN) in error.details()
    assert orchestrator.enqueued == 0


@pytest.mark.parametrize(("field", "options"), list(_unknown_tag_cases()))
def test_stream_rejects_unknown_tag_as_invalid_argument(field, options):
    orchestrator = _RecordingOrchestrator()
    request = stream.StreamDocumentRequest()
    request.request.sources.append(_source())
    request.request.options.CopyFrom(options)

    async def send(channel):
        stub = stream_grpc.DoclingStreamingServiceStub(channel)
        return [item async for item in stub.StreamDocument(request)]

    last = asyncio.run(_call(send, orchestrator))[-1]
    assert last.error.code == stream.STREAM_ERROR_CODE_INVALID_ARGUMENT
    assert field in last.error.message
    assert str(UNKNOWN) in last.error.message
    assert orchestrator.enqueued == 0


@pytest.mark.parametrize(
    "options",
    [_scalar_options("pdf_backend", 0), _scalar_options("pipeline", 0)]
    + [case.values[1] for case in _label_cases()],
)
def test_servicer_accepts_unspecified_scalar_and_known_labels(options):
    orchestrator = _RecordingOrchestrator()

    async def send(channel):
        stub = svc_grpc.DoclingServeServiceStub(channel)
        return await stub.ConvertSourceAsync(_request("ConvertSourceAsync", options))

    asyncio.run(_call(send, orchestrator))
    assert orchestrator.enqueued == 1
