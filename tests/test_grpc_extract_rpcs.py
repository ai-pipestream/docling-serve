"""gRPC ExtractSourceAsync / GetExtractResult (serve v1.43 /v1/extract/source/async)."""

from __future__ import annotations

import asyncio

import grpc
import pytest

from docling.datamodel.extraction import DocumentScope, ExtractionItem
from docling.datamodel.service.responses import (
    ExtractDocumentResponse,
    ExtractionDocumentResult,
    ExtractionTaskResult,
)
from docling_jobkit.datamodel.result import DoclingTaskResult
from docling_jobkit.datamodel.stored_outcome import StoredSuccessOutcome
from docling_jobkit.datamodel.task import Task
from docling_jobkit.datamodel.task_meta import TaskStatus, TaskType

from docling_serve.grpc.extraction_mapping import (
    extract_document_response_from_proto,
    extract_options_from_proto,
    extract_sources_request_from_proto,
    extraction_spec_from_proto,
    extraction_spec_to_proto,
    extraction_vlm_options_from_proto,
    json_object_to_proto,
)
from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2 as svc,
    docling_serve_types_pb2 as pb,
)
from docling_serve.grpc.server import DoclingServeGrpcService
from docling_serve.policy import build_service_policy
from docling_serve.settings import AsyncEngine, DoclingServeSettings

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}}


class _Aborted(Exception):
    def __init__(self, code, details):
        super().__init__(details)
        self.code = code
        self.details = details


class _Ctx:
    def invocation_metadata(self):
        return ()

    async def abort(self, code, details):
        raise _Aborted(code, details)

    def set_trailing_metadata(self, *_args, **_kwargs):
        return None


class _FakeOrchestrator:
    def __init__(self, outcome=None):
        self.enqueued: list[dict] = []
        self.outcome = outcome

    async def enqueue(self, **kwargs):
        self.enqueued.append(kwargs)
        return Task(task_id="extract-1", task_type=kwargs["task_type"])

    async def get_queue_position(self, task_id):
        return 0

    async def task_outcome(self, task_id):
        return self.outcome

    async def task_status(self, task_id):
        return Task(task_id=task_id, task_status=TaskStatus.SUCCESS)

    async def delete_task(self, task_id):
        return None


def _service(engine: AsyncEngine, outcome=None, **settings_kw):
    settings = DoclingServeSettings(eng_kind=AsyncEngine.LOCAL, **settings_kw)
    # The fake orchestrator stands in for Ray; skip Ray connection settings.
    settings.eng_kind = engine
    orch = _FakeOrchestrator(outcome)
    service = DoclingServeGrpcService(
        orchestrator=orch,
        policy=build_service_policy(settings),
        settings=settings,
        versions={},
    )

    async def _noop():
        return None

    service._ensure_queue_started = _noop  # type: ignore[method-assign]
    return service, orch


def _request(**target) -> pb.ExtractDocumentRequest:
    req = pb.ExtractDocumentRequest(
        extraction_spec=pb.ExtractionSpec(
            json_schema=json_object_to_proto(SCHEMA), instructions="Get the title"
        ),
        sources=[pb.Source(http=pb.HttpSource(url="https://example.com/a.pdf"))],
        options=pb.ExtractDocumentsOptions(
            extraction_output_mode=pb.EXTRACTION_OUTPUT_MODE_PROMPT_ONLY,
            extraction_preset=pb.EXTRACTION_PRESET_NUEXTRACT_3,
            extraction_input_channels=pb.EXTRACTION_CHANNEL_SELECTION_IMAGE_AND_TEXT,
            extraction_raw_text=pb.EXTRACTION_RAW_TEXT_POLICY_ALWAYS,
        ),
    )
    req.options.page_range.start = 2
    req.options.page_range.end = 5
    if target:
        req.target.CopyFrom(pb.Target(**target))
    return req


def _run(coro):
    return asyncio.run(coro)


# -------------------- mapping --------------------


def test_extraction_spec_round_trip_keeps_presence():
    from docling.datamodel.extraction import ExtractionSpec

    for spec in (
        ExtractionSpec(json_schema=SCHEMA),
        ExtractionSpec(native_template={"title": "verbatim-string"}, instructions="x"),
    ):
        wire = pb.ExtractionSpec.FromString(
            extraction_spec_to_proto(spec).SerializeToString()
        )
        assert extraction_spec_from_proto(wire) == spec
    assert not extraction_spec_to_proto(ExtractionSpec(json_schema=SCHEMA)).HasField(
        "native_template"
    )


def test_extract_options_every_field_maps():
    opts = extract_options_from_proto(_request().options)
    assert opts.extraction_output_mode == "prompt_only"
    assert opts.extraction_preset == "nuextract_3"
    assert opts.extraction_input_channels.value == "image_and_text"
    assert opts.extraction_raw_text == "always"
    assert opts.page_range == (2, 5)
    defaults = extract_options_from_proto(pb.ExtractDocumentsOptions())
    from docling.datamodel.service.options import ExtractDocumentsOptions

    assert defaults == ExtractDocumentsOptions()


def test_extraction_preset_enum_covers_upstream_ids_and_raw():
    from docling.datamodel.extraction_options import ExtractionVlmOptions

    names = {
        v.name.removeprefix("EXTRACTION_PRESET_").lower()
        for v in pb.ExtractionPreset.DESCRIPTOR.values
        if v.number
    }
    assert names == set(ExtractionVlmOptions.list_preset_ids())
    raw = extract_options_from_proto(
        pb.ExtractDocumentsOptions(extraction_preset_raw="future_preset")
    )
    assert raw.extraction_preset == "future_preset"
    with pytest.raises(ValueError, match="disagree"):
        extract_options_from_proto(
            pb.ExtractDocumentsOptions(
                extraction_preset=pb.EXTRACTION_PRESET_LIFT,
                extraction_preset_raw="nuextract_3",
            )
        )


def test_closed_enums_match_upstream_values():
    from docling.datamodel.extraction_options import (
        ChannelSelection,
        ExtractionPromptStyle,
    )

    chans = {
        v.name.removeprefix("EXTRACTION_CHANNEL_SELECTION_").lower()
        for v in pb.ExtractionChannelSelection.DESCRIPTOR.values
        if v.number
    }
    assert chans == {c.value for c in ChannelSelection}
    styles = {
        v.name.removeprefix("EXTRACTION_PROMPT_STYLE_").lower()
        for v in pb.ExtractionPromptStyle.DESCRIPTOR.values
        if v.number
    }
    assert styles == {s.value for s in ExtractionPromptStyle}
    with pytest.raises(ValueError, match="unspecified"):
        extract_options_from_proto(
            pb.ExtractDocumentsOptions(
                extraction_output_mode=pb.EXTRACTION_OUTPUT_MODE_UNSPECIFIED
            )
        )


def test_extraction_custom_config_maps_typed():
    cfg = pb.ExtractionVlmOptions(
        engine_options=pb.BaseVlmEngineOptions(
            engine_type=pb.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=pb.ExtractionVlmModelSpec(
            base=pb.VlmModelSpec(
                name="nuextract",
                default_repo_id="numind/NuExtract-3",
                prompt="p",
                response_format=pb.RESPONSE_FORMAT_MARKDOWN,
            ),
            prompt_style=pb.EXTRACTION_PROMPT_STYLE_GRANITE_VISION,
            accepts_image=True,
            accepts_text=False,
            requires_output_schema=True,
            max_input_tokens=4096,
        ),
        output_mode=pb.EXTRACTION_OUTPUT_MODE_PROMPT_ONLY,
        scale=1.5,
        max_size=1024,
    )
    mapped = extraction_vlm_options_from_proto(cfg)
    assert mapped.model_spec.name == "nuextract"
    assert mapped.model_spec.default_repo_id == "numind/NuExtract-3"
    assert mapped.model_spec.prompt_style.value == "granite_vision"
    assert mapped.model_spec.accepts_image is True
    assert mapped.model_spec.accepts_text is False
    assert mapped.model_spec.requires_output_schema is True
    assert mapped.model_spec.max_input_tokens == 4096
    assert mapped.output_mode == "prompt_only"
    # Upstream validators still run: schema_constrained needs the vLLM API engine.
    cfg.output_mode = pb.EXTRACTION_OUTPUT_MODE_SCHEMA_CONSTRAINED
    with pytest.raises(ValueError, match="vLLM API engine"):
        extraction_vlm_options_from_proto(cfg)
    assert mapped.scale == 1.5
    assert mapped.max_size == 1024
    assert type(mapped.engine_options).__name__ == "TransformersVlmEngineOptions"
    with pytest.raises(ValueError, match="engine_type is required"):
        extraction_vlm_options_from_proto(pb.ExtractionVlmOptions())


def test_extract_request_maps_sources_and_spec():
    req = extract_sources_request_from_proto(_request())
    assert req.extraction_spec.json_schema == SCHEMA
    assert req.extraction_spec.instructions == "Get the title"
    assert len(req.sources) == 1
    assert str(req.sources[0].url) == "https://example.com/a.pdf"
    with pytest.raises(ValueError, match="extraction_spec is required"):
        extract_sources_request_from_proto(pb.ExtractDocumentRequest())


# -------------------- server --------------------


def test_extract_source_async_unimplemented_off_ray():
    service, orch = _service(AsyncEngine.LOCAL)
    req = svc.ExtractSourceAsyncRequest(request=_request())
    with pytest.raises(_Aborted) as info:
        _run(service.ExtractSourceAsync(req, _Ctx()))
    assert info.value.code == grpc.StatusCode.UNIMPLEMENTED
    assert orch.enqueued == []


def test_extract_source_async_enqueues_extract_task():
    service, orch = _service(AsyncEngine.RAY)
    req = svc.ExtractSourceAsyncRequest(request=_request())
    resp = _run(service.ExtractSourceAsync(req, _Ctx()))
    assert resp.response.task_id == "extract-1"
    assert len(orch.enqueued) == 1
    kw = orch.enqueued[0]
    assert kw["task_type"] == TaskType.EXTRACT
    assert kw["extract_spec"].json_schema == SCHEMA
    assert kw["extract_options"].extraction_preset == "nuextract_3"
    assert kw["extract_options"].page_range == (2, 5)
    assert len(kw["targets"]) == 1
    assert kw["target_extraction_version"] is None


def test_extract_source_async_rejects_bad_accept_version():
    service, orch = _service(AsyncEngine.RAY)
    req = svc.ExtractSourceAsyncRequest(
        request=_request(), accept_extraction_version="not-a-version"
    )
    with pytest.raises(_Aborted) as info:
        _run(service.ExtractSourceAsync(req, _Ctx()))
    assert info.value.code == grpc.StatusCode.INVALID_ARGUMENT
    assert orch.enqueued == []


@pytest.mark.parametrize("allow", [False, True])
def test_extract_source_async_server_identity(allow: bool):
    service, orch = _service(AsyncEngine.RAY, allow_server_identity_for_tasks=allow)
    req = svc.ExtractSourceAsyncRequest(
        request=_request(
            s3=pb.S3Target(endpoint="s3.example.com", bucket="server-artifacts")
        )
    )
    if allow:
        try:
            _run(service.ExtractSourceAsync(req, _Ctx()))
        except _Aborted as exc:
            assert "requires explicit credentials" not in exc.details
    else:
        with pytest.raises(_Aborted) as info:
            _run(service.ExtractSourceAsync(req, _Ctx()))
        assert info.value.code == grpc.StatusCode.INVALID_ARGUMENT
        assert "requires explicit credentials" in info.value.details
        assert orch.enqueued == []


def test_get_extract_result_in_body_round_trip():
    result = ExtractionTaskResult(
        documents=[
            ExtractionDocumentResult(
                source_index=0,
                source_uri="https://example.com/a.pdf",
                filename="a.pdf",
                status="success",
                items=[
                    ExtractionItem(scope=DocumentScope(), extracted_data={"title": "T"})
                ],
            )
        ]
    )
    outcome = StoredSuccessOutcome(
        result=DoclingTaskResult(
            result=result,
            processing_time=1.0,
            num_converted=1,
            num_succeeded=1,
            num_partially_succeeded=0,
            num_failed=0,
        )
    )
    service, _ = _service(AsyncEngine.RAY, outcome=outcome)
    resp = _run(
        service.GetExtractResult(
            svc.GetExtractResultRequest(request=pb.TaskResultRequest(task_id="t")),
            _Ctx(),
        )
    )
    assert resp.WhichOneof("result") == "response"
    envelope = extract_document_response_from_proto(resp.response)
    assert envelope == ExtractDocumentResponse(
        documents=result.documents,
        processing_time=1.0,
        num_converted=1,
        num_succeeded=1,
        num_partially_succeeded=0,
        num_failed=0,
    )
    assert resp.response.num_converted == 1
    assert resp.response.processing_time == 1.0
    assert resp.response.version == "1.0.0"


def test_get_extract_result_rejects_convert_result():
    from docling.datamodel.service.responses import ZipArchiveResult

    outcome = StoredSuccessOutcome(
        result=DoclingTaskResult(
            result=ZipArchiveResult(content=b"zz"),
            processing_time=1.0,
            num_converted=1,
            num_succeeded=1,
            num_failed=0,
        )
    )
    service, _ = _service(AsyncEngine.RAY, outcome=outcome)
    with pytest.raises(_Aborted) as info:
        _run(
            service.GetExtractResult(
                svc.GetExtractResultRequest(request=pb.TaskResultRequest(task_id="t")),
                _Ctx(),
            )
        )
    assert info.value.code == grpc.StatusCode.FAILED_PRECONDITION
