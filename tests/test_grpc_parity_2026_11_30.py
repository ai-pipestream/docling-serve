"""Parity coverage for the 2026-11-30 sync (serve v1.40.0+, docling-slim 2.155.0).

Every case is protobuf only: requests are built as proto messages, encoded,
sent through a real grpc.aio server (FakeOrchestrator records the typed
Pydantic options the server enqueues) or decoded with ParseFromString.

Covers PdfBackendOptions (gRParse #502), TesseractCliOcrOptions
.embed_render_dpi (#503), DocLang options and Granite Docling v2 presets
(#504), EngineModelConfig.min_engine_version and ApiModelConfig timeout and
concurrency (#505), and the callback admission settings (#501).
"""

from dataclasses import replace

import grpc
import pytest
from fastapi import HTTPException

from docling.datamodel.backend_options import PdfBackendOptions
from docling.datamodel.pipeline_options import (
    DocLangOptions,
    TesseractCliOcrOptions,
    VlmConvertOptions,
)
from docling.datamodel.stage_model_specs import ApiModelConfig, EngineModelConfig
from docling.datamodel.vlm_prompts import DocLangTask
from docling.models.inference_engines.vlm.base import VlmEngineType
from docling_jobkit.convert.manager import (
    DoclingConverterManager,
    DoclingConverterManagerConfig,
    _hash_pdf_format_option,
)
from docling_jobkit.datamodel.task_meta import TaskStatus
from docling_jobkit.orchestrators.local.orchestrator import (
    LocalOrchestrator,
    LocalOrchestratorConfig,
)

from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2,
    docling_serve_types_pb2,
)
from docling_serve.grpc.mapping import (
    _DOCLANG_TASK_FROM_PROTO,
    _preset_from_proto,
    _to_api_model_config,
    _to_engine_model_config,
    _to_vlm_convert_options,
)
from docling_serve.policy import build_service_policy, validate_callbacks
from docling_serve.settings import DoclingServeSettings, docling_serve_settings
from tests.test_grpc_service_fake import (
    FakeOrchestrator,
    _batch_request,
    _dummy_hybrid_request,
    _file_convert_request,
    _server_with,
)

pb = docling_serve_types_pb2


def _wire(message):
    """Encode and decode, so every assertion sees what a client puts on the wire."""
    again = type(message)()
    again.ParseFromString(message.SerializeToString())
    return again


def _policy(**changes):
    return replace(build_service_policy(docling_serve_settings), **changes)


async def _convert_task(options: pb.ConvertDocumentOptions, policy=None):
    """Send ConvertSource with options; return the enqueued Task."""
    orchestrator = FakeOrchestrator()
    request = _file_convert_request()
    request.request.options.CopyFrom(options)
    request = _wire(request)
    async with _server_with(policy=policy, orchestrator=orchestrator) as stub:
        await stub.ConvertSource(request)
    assert len(orchestrator.enqueue_kwargs) == 1
    return orchestrator.tasks["task-1"]


async def _convert(options: pb.ConvertDocumentOptions, policy=None):
    """Send ConvertSource with options; return the enqueued Pydantic options."""
    return (await _convert_task(options, policy=policy)).convert_options


async def _convert_rejected(options: pb.ConvertDocumentOptions, policy=None) -> str:
    request = _file_convert_request()
    request.request.options.CopyFrom(options)
    request = _wire(request)
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSource(request)
    assert exc_info.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    return exc_info.value.details()


# ---------------------------------------------------------------------------
# Field numbers and enum shape
# ---------------------------------------------------------------------------


def test_field_numbers_follow_the_report():
    def number(message, field):
        return message.DESCRIPTOR.fields_by_name[field].number

    assert number(pb.ConvertDocumentOptions, "pdf_backend_options") == 71
    assert number(pb.PdfBackendOptions, "password") == 1
    assert number(pb.PdfBackendOptions, "enforce_same_font") == 2
    assert number(pb.PdfBackendOptions, "do_char_normalization") == 3
    assert number(pb.TesseractCliOcrOptions, "embed_render_dpi") == 5
    assert number(pb.VlmConvertOptions, "doclang") == 8
    assert number(pb.DocLangOptions, "doclang_tasks") == 1
    assert number(pb.DocLangTaskSelection, "values") == 1
    assert number(pb.DocLangTaskSelection, "values_raw") == 2
    assert number(pb.EngineModelConfig, "min_engine_version") == 6
    assert number(pb.ApiModelConfig, "timeout") == 2
    assert number(pb.ApiModelConfig, "concurrency") == 3
    assert pb.VLM_PIPELINE_PRESET_GRANITE_DOCLING_V2_500M == 29
    assert pb.VLM_PIPELINE_PRESET_GRANITE_DOCLING_V2_2B == 30


def test_optional_fields_track_presence():
    for message, field in (
        (pb.PdfBackendOptions, "password"),
        (pb.PdfBackendOptions, "enforce_same_font"),
        (pb.PdfBackendOptions, "do_char_normalization"),
        (pb.TesseractCliOcrOptions, "embed_render_dpi"),
        (pb.VlmConvertOptions, "doclang"),
        (pb.DocLangOptions, "doclang_tasks"),
        (pb.EngineModelConfig, "min_engine_version"),
        (pb.ApiModelConfig, "timeout"),
        (pb.ApiModelConfig, "concurrency"),
        (pb.ConvertDocumentOptions, "pdf_backend_options"),
    ):
        assert message.DESCRIPTOR.fields_by_name[field].has_presence, field


def test_doclang_task_enum_matches_docling_in_order():
    names = [v.name for v in pb.DocLangTask.DESCRIPTOR.values]
    assert names[0] == "DOC_LANG_TASK_UNSPECIFIED"
    assert names[1:] == [f"DOC_LANG_TASK_{member.name}" for member in DocLangTask]
    assert [v.number for v in pb.DocLangTask.DESCRIPTOR.values] == list(
        range(len(DocLangTask) + 1)
    )
    assert list(_DOCLANG_TASK_FROM_PROTO.values()) == list(DocLangTask)


def test_vlm_preset_enum_matches_docling_registry():
    proto_ids = {
        name.removeprefix("VLM_PIPELINE_PRESET_").lower()
        for name, number in pb.VlmPipelinePreset.items()
        if number != 0
    }
    assert proto_ids == set(VlmConvertOptions.list_preset_ids())
    assert {"granite_docling_v2_500m", "granite_docling_v2_2b"} <= proto_ids


# ---------------------------------------------------------------------------
# Optional bools: omitted, true and false through the wire
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["enforce_same_font", "do_char_normalization"])
def test_pdf_backend_bool_presence_on_the_wire(field):
    omitted = _wire(pb.PdfBackendOptions())
    assert not omitted.HasField(field)
    false = _wire(pb.PdfBackendOptions(**{field: False}))
    assert false.HasField(field)
    assert getattr(false, field) is False
    true = _wire(pb.PdfBackendOptions(**{field: True}))
    assert true.HasField(field)
    assert getattr(true, field) is True


def test_embed_render_dpi_presence_on_the_wire():
    assert not _wire(pb.TesseractCliOcrOptions()).HasField("embed_render_dpi")
    false = _wire(pb.TesseractCliOcrOptions(embed_render_dpi=False))
    assert false.HasField("embed_render_dpi")
    assert false.embed_render_dpi is False


@pytest.mark.asyncio
async def test_pdf_backend_options_omitted_or_empty_leaves_task_none():
    omitted_task = await _convert_task(pb.ConvertDocumentOptions())
    assert "pdf_backend_options" not in type(omitted_task.convert_options).model_fields
    assert omitted_task.pdf_backend_options is None
    assert PdfBackendOptions().do_char_normalization is True
    assert PdfBackendOptions().enforce_same_font is True

    empty_task = await _convert_task(
        pb.ConvertDocumentOptions(pdf_backend_options=pb.PdfBackendOptions())
    )
    assert empty_task.pdf_backend_options is None


@pytest.mark.asyncio
async def test_pdf_backend_options_set_to_library_default_forwards_values():
    task = await _convert_task(
        pb.ConvertDocumentOptions(
            pdf_backend_options=pb.PdfBackendOptions(
                enforce_same_font=True, do_char_normalization=True
            )
        )
    )
    assert task.pdf_backend_options is not None
    assert task.pdf_backend_options.password is None
    assert task.pdf_backend_options.enforce_same_font is True
    assert task.pdf_backend_options.do_char_normalization is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend",
    [
        None,
        pb.PDF_BACKEND_DOCLING_PARSE,
        pb.PDF_BACKEND_THREADED_DOCLING_PARSE,
        pb.PDF_BACKEND_PYPDFIUM2,
    ],
)
async def test_pdf_backend_options_password_roundtrips_through_grpc_and_masks_repr(
    backend,
):
    opts_kwargs: dict = {"pdf_backend_options": pb.PdfBackendOptions(password="s3cret")}
    if backend is not None:
        opts_kwargs["pdf_backend"] = backend
    task = await _convert_task(pb.ConvertDocumentOptions(**opts_kwargs))
    assert task.pdf_backend_options is not None
    assert task.pdf_backend_options.password is not None
    assert task.pdf_backend_options.password.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(task.pdf_backend_options)
    assert "s3cret" not in str(task.pdf_backend_options)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend_fields",
    [
        {"enforce_same_font": False},
        {"do_char_normalization": False},
        {
            "password": "s3cret",
            "enforce_same_font": False,
            "do_char_normalization": False,
        },
    ],
)
async def test_pdf_backend_options_non_default_roundtrips_to_format_option_and_hash(
    backend_fields,
):
    task = await _convert_task(
        pb.ConvertDocumentOptions(
            pdf_backend_options=pb.PdfBackendOptions(**backend_fields)
        )
    )
    assert task.pdf_backend_options is not None
    for field, expected in backend_fields.items():
        value = getattr(task.pdf_backend_options, field)
        if field == "password":
            assert value is not None and value.get_secret_value() == expected
        else:
            assert value is expected

    manager = DoclingConverterManager(DoclingConverterManagerConfig())
    default_fmt = manager.get_pdf_pipeline_opts(task.convert_options)
    configured_fmt = manager.get_pdf_pipeline_opts(
        task.convert_options,
        pdf_backend_options=task.pdf_backend_options,
    )
    assert configured_fmt.backend_options == task.pdf_backend_options
    assert _hash_pdf_format_option(configured_fmt) != _hash_pdf_format_option(
        default_fmt
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["enforce_same_font", "do_char_normalization"])
@pytest.mark.parametrize("value", [True, False])
async def test_pdf_backend_options_docling_parse_fields_rejected_on_pypdfium2(
    field, value
):
    options = pb.ConvertDocumentOptions(
        pdf_backend=pb.PDF_BACKEND_PYPDFIUM2,
        pdf_backend_options=pb.PdfBackendOptions(**{field: value}),
    )
    detail = await _convert_rejected(options)
    assert (
        f"pdf_backend_options.{field} applies only to docling-parse backends, not pypdfium2"
        in detail
    )


@pytest.mark.asyncio
async def test_pdf_backend_options_chunk_and_batch_forward_to_task():
    backend_proto = pb.PdfBackendOptions(
        password="s3cret",
        enforce_same_font=False,
        do_char_normalization=False,
    )

    hybrid_orchestrator = FakeOrchestrator()
    hybrid_body = _dummy_hybrid_request()
    hybrid_body.convert_options.pdf_backend_options.CopyFrom(backend_proto)
    hybrid_req = docling_serve_pb2.ChunkHybridSourceAsyncRequest(request=hybrid_body)
    async with _server_with(orchestrator=hybrid_orchestrator) as stub:
        await stub.ChunkHybridSourceAsync(_wire(hybrid_req))
    hybrid_task = hybrid_orchestrator.tasks["task-1"]
    assert hybrid_task.pdf_backend_options is not None
    assert hybrid_task.pdf_backend_options.password.get_secret_value() == "s3cret"
    assert hybrid_task.pdf_backend_options.enforce_same_font is False
    assert hybrid_task.pdf_backend_options.do_char_normalization is False

    hier_orchestrator = FakeOrchestrator()
    hier_req = docling_serve_pb2.ChunkHierarchicalSourceAsyncRequest(
        request=docling_serve_types_pb2.HierarchicalChunkRequest(
            sources=hybrid_body.sources,
            convert_options=pb.ConvertDocumentOptions(
                pdf_backend_options=backend_proto
            ),
        )
    )
    async with _server_with(orchestrator=hier_orchestrator) as stub:
        await stub.ChunkHierarchicalSourceAsync(_wire(hier_req))
    hier_task = hier_orchestrator.tasks["task-1"]
    assert hier_task.pdf_backend_options is not None
    assert hier_task.pdf_backend_options.enforce_same_font is False
    assert hier_task.pdf_backend_options.do_char_normalization is False

    batch_orchestrator = FakeOrchestrator()
    batch_req = _batch_request(
        options=pb.ConvertDocumentOptions(pdf_backend_options=backend_proto)
    )
    async with _server_with(orchestrator=batch_orchestrator) as stub:
        await stub.ConvertSourceBatch(_wire(batch_req))
    batch_task = batch_orchestrator.tasks["task-1"]
    assert batch_task.pdf_backend_options is not None
    assert batch_task.pdf_backend_options.password.get_secret_value() == "s3cret"
    assert batch_task.pdf_backend_options.enforce_same_font is False
    assert batch_task.pdf_backend_options.do_char_normalization is False


@pytest.mark.asyncio
async def test_pdf_backend_options_e2e_local_orchestrator_reaches_format_option(
    tmp_path, monkeypatch
):
    from docling.datamodel.base_models import ConversionStatus
    from docling_jobkit.datamodel.result import (
        DoclingTaskResult,
        ExportDocumentResponse,
        ExportResult,
    )

    manager = DoclingConverterManager(DoclingConverterManagerConfig())
    orchestrator = LocalOrchestrator(
        config=LocalOrchestratorConfig(
            num_workers=1,
            shared_models=True,
            scratch_dir=tmp_path,
        ),
        converter_manager=manager,
    )
    captured_format_options = []

    def fake_convert_documents(
        sources, options, headers=None, pdf_backend_options=None
    ):
        del sources, headers
        captured_format_options.append(
            manager.get_pdf_pipeline_opts(
                options, pdf_backend_options=pdf_backend_options
            )
        )
        return iter([])

    monkeypatch.setattr(manager, "convert_documents", fake_convert_documents)

    def fake_process_exportable_results(**kwargs):
        del kwargs
        return DoclingTaskResult(
            result=ExportResult(
                content=ExportDocumentResponse(filename="doc.md", md_content="ok"),
                status=ConversionStatus.SUCCESS,
            ),
            processing_time=0.01,
            num_converted=1,
            num_succeeded=1,
            num_failed=0,
        )

    monkeypatch.setattr(
        "docling_jobkit.orchestrators.local.worker.process_exportable_results",
        fake_process_exportable_results,
    )
    monkeypatch.setattr(docling_serve_settings, "single_use_results", False)
    monkeypatch.setattr(docling_serve_settings, "sync_poll_interval", 0.01)

    req = _file_convert_request()
    req.request.options.CopyFrom(
        pb.ConvertDocumentOptions(
            pdf_backend_options=pb.PdfBackendOptions(
                password="s3cret",
                enforce_same_font=False,
                do_char_normalization=False,
            )
        )
    )
    async with _server_with(orchestrator=orchestrator) as stub:
        response = await stub.ConvertSource(_wire(req))

    assert response.response.HasField("document")
    assert len(captured_format_options) == 1
    backend_opts = captured_format_options[0].backend_options
    assert backend_opts is not None
    assert backend_opts.password is not None
    assert backend_opts.password.get_secret_value() == "s3cret"
    assert backend_opts.enforce_same_font is False
    assert backend_opts.do_char_normalization is False


def _tesseract_cli_options(**fields) -> pb.ConvertDocumentOptions:
    return pb.ConvertDocumentOptions(
        do_ocr=True, tesseract_cli=pb.TesseractCliOcrOptions(**fields)
    )


def _typed_tesseract_cli(options) -> TesseractCliOcrOptions:
    config = dict(options.ocr_custom_config)
    assert config.pop("kind") == "tesseract"
    return TesseractCliOcrOptions.model_validate(config)


def _ocr_policy():
    return build_service_policy(DoclingServeSettings(allow_custom_ocr_config=True))


@pytest.mark.asyncio
async def test_embed_render_dpi_omitted_stays_omitted_through_grpc():
    options = await _convert(_tesseract_cli_options(psm=6), _ocr_policy())
    assert "embed_render_dpi" not in options.ocr_custom_config
    typed = _typed_tesseract_cli(options)
    assert typed.psm == 6
    assert typed.embed_render_dpi is True  # library default, not set by serve


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [False, True])
async def test_embed_render_dpi_explicit_value_through_grpc(value):
    options = await _convert(
        _tesseract_cli_options(embed_render_dpi=value), _ocr_policy()
    )
    assert options.ocr_custom_config["embed_render_dpi"] is value
    assert _typed_tesseract_cli(options).embed_render_dpi is value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proto_fields", "expected_dpi"),
    [
        ({}, (216.0, 216.0)),
        ({"embed_render_dpi": True}, (216.0, 216.0)),
        ({"embed_render_dpi": False}, None),
    ],
)
async def test_embed_render_dpi_model_save_uses_mapped_flag(
    monkeypatch, proto_fields, expected_dpi
):
    from types import SimpleNamespace

    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import BoundingBox, Page, Size
    from docling.models.stages.ocr import tesseract_ocr_cli_model as cli_mod

    options = await _convert(_tesseract_cli_options(**proto_fields), _ocr_policy())
    typed = _typed_tesseract_cli(options)

    saved_dpis: list[object] = []

    class _SpyImage:
        def save(self, target, dpi=None):
            del target
            saved_dpis.append(dpi)

    class _FakePageBackend:
        def is_valid(self) -> bool:
            return True

        def get_page_image(self, scale: float, cropbox: BoundingBox):
            del scale, cropbox
            return _SpyImage()

    def _fake_set_languages(self):
        self._tesseract_vocabulary = ["eng", "fra", "deu", "spa", "osd"]

    monkeypatch.setattr(
        cli_mod.TesseractOcrCliModel, "_get_name_and_version", lambda self: None
    )
    monkeypatch.setattr(
        cli_mod.TesseractOcrCliModel, "_set_languages", _fake_set_languages
    )
    monkeypatch.setattr(
        cli_mod.TesseractOcrCliModel,
        "get_ocr_rects",
        lambda self, page: [BoundingBox(l=0, t=0, r=10, b=10)],
    )
    monkeypatch.setattr(
        cli_mod.TesseractOcrCliModel,
        "_perform_osd",
        lambda self, ifilename: cli_mod.pd.DataFrame(
            [{"key": "Orientation in degrees", "value": "0"}]
        ),
    )
    monkeypatch.setattr(
        cli_mod.TesseractOcrCliModel,
        "_run_tesseract",
        lambda self, ifilename, osd: cli_mod.pd.DataFrame(
            columns=["text", "left", "top", "width", "height", "conf"]
        ),
    )

    model = cli_mod.TesseractOcrCliModel(
        enabled=True,
        artifacts_path=None,
        options=typed,
        accelerator_options=AcceleratorOptions(),
    )
    conv_res = SimpleNamespace(input=SimpleNamespace(file="test.pdf"), timings={})
    page = Page(page_no=0, size=Size(width=100, height=100))
    page._backend = _FakePageBackend()
    list(model(conv_res, [page]))

    assert saved_dpis == [expected_dpi]


# ---------------------------------------------------------------------------
# DocLang options
# ---------------------------------------------------------------------------


def _doclang_vlm_config(doclang=None, response_format=pb.RESPONSE_FORMAT_DOCLANG):
    config = pb.VlmConvertOptions(
        engine_options=pb.BaseVlmEngineOptions(
            engine_type=pb.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=pb.VlmModelSpec(
            name="Granite-Docling-v2-500M",
            default_repo_id="ibm-granite/granite-docling-v2-500m",
            prompt="",
            response_format=response_format,
        ),
    )
    if doclang is not None:
        config.doclang.CopyFrom(doclang)
    return config


def _vlm_options(config: pb.VlmConvertOptions) -> pb.ConvertDocumentOptions:
    return pb.ConvertDocumentOptions(
        pipeline=pb.PROCESSING_PIPELINE_VLM, vlm_pipeline_custom_config=config
    )


def _vlm_policy():
    return build_service_policy(DoclingServeSettings(allow_custom_vlm_config=True))


@pytest.mark.asyncio
async def test_doclang_omitted_means_full_page_through_grpc():
    options = await _convert(_vlm_options(_doclang_vlm_config()), _vlm_policy())
    assert options.vlm_pipeline_custom_config.doclang.tasks is None


@pytest.mark.asyncio
async def test_doclang_without_selection_means_full_page_through_grpc():
    config = _doclang_vlm_config(pb.DocLangOptions())
    assert config.HasField("doclang")
    options = await _convert(_vlm_options(config), _vlm_policy())
    assert options.vlm_pipeline_custom_config.doclang.tasks is None


@pytest.mark.asyncio
async def test_doclang_typed_values_through_grpc():
    selection = pb.DocLangTaskSelection(
        values=[
            pb.DOC_LANG_TASK_TABLE,
            pb.DOC_LANG_TASK_LAYOUT,
            pb.DOC_LANG_TASK_TABLE,
            pb.DOC_LANG_TASK_DESCRIPTION,
        ]
    )
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    options = await _convert(_vlm_options(config), _vlm_policy())
    # docling collapses duplicates and keeps first-seen order.
    assert options.vlm_pipeline_custom_config.doclang.tasks == [
        DocLangTask.TABLE,
        DocLangTask.LAYOUT,
        DocLangTask.DESCRIPTION,
    ]


@pytest.mark.asyncio
async def test_doclang_every_task_value_maps_through_grpc():
    selection = pb.DocLangTaskSelection(values=list(_DOCLANG_TASK_FROM_PROTO))
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    options = await _convert(_vlm_options(config), _vlm_policy())
    assert options.vlm_pipeline_custom_config.doclang.tasks == list(DocLangTask)


@pytest.mark.asyncio
async def test_doclang_raw_names_known_to_docling_are_accepted():
    selection = pb.DocLangTaskSelection(values_raw=["smiles", "ocr"])
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    options = await _convert(_vlm_options(config), _vlm_policy())
    assert options.vlm_pipeline_custom_config.doclang.tasks == [
        DocLangTask.SMILES,
        DocLangTask.OCR,
    ]


@pytest.mark.asyncio
async def test_doclang_present_empty_selection_is_rejected():
    config = _doclang_vlm_config(
        pb.DocLangOptions(doclang_tasks=pb.DocLangTaskSelection())
    )
    wired = _wire(config)
    assert wired.doclang.HasField("doclang_tasks")
    detail = await _convert_rejected(_vlm_options(config), _vlm_policy())
    assert "doclang_tasks must name at least one task" in detail


@pytest.mark.asyncio
async def test_doclang_values_and_raw_are_mutually_exclusive():
    selection = pb.DocLangTaskSelection(
        values=[pb.DOC_LANG_TASK_OCR], values_raw=["table"]
    )
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    detail = await _convert_rejected(_vlm_options(config), _vlm_policy())
    assert "mutually exclusive" in detail


@pytest.mark.asyncio
async def test_doclang_unknown_raw_name_is_rejected_not_dropped():
    selection = pb.DocLangTaskSelection(values_raw=["ocr", "hologram"])
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    detail = await _convert_rejected(_vlm_options(config), _vlm_policy())
    assert "'hologram' is not a known DocLangTask" in detail


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", [pb.DOC_LANG_TASK_UNSPECIFIED, 99])
async def test_doclang_unspecified_or_unknown_tag_is_rejected(tag):
    selection = pb.DocLangTaskSelection()
    selection.values.append(tag)
    config = _doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection))
    wired = _wire(config)
    assert list(wired.doclang.doclang_tasks.values) == [tag]
    detail = await _convert_rejected(_vlm_options(config), _vlm_policy())
    assert f"tag {tag} is not a known task" in detail


@pytest.mark.asyncio
async def test_doclang_tasks_on_non_doclang_model_are_rejected():
    selection = pb.DocLangTaskSelection(values=[pb.DOC_LANG_TASK_TABLE])
    config = _doclang_vlm_config(
        pb.DocLangOptions(doclang_tasks=selection),
        response_format=pb.RESPONSE_FORMAT_MARKDOWN,
    )
    detail = await _convert_rejected(_vlm_options(config), _vlm_policy())
    assert "doclang.tasks needs a model with the doclang response format" in detail


def test_doclang_mapping_returns_typed_docling_options():
    selection = pb.DocLangTaskSelection(values=[pb.DOC_LANG_TASK_CODE])
    mapped = _to_vlm_convert_options(
        _wire(_doclang_vlm_config(pb.DocLangOptions(doclang_tasks=selection)))
    )
    assert isinstance(mapped.doclang, DocLangOptions)
    assert mapped.doclang.tasks == [DocLangTask.CODE]


# ---------------------------------------------------------------------------
# Granite Docling v2 presets
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tag", "preset_id", "expected_repo_id"),
    [
        (
            pb.VLM_PIPELINE_PRESET_GRANITE_DOCLING_V2_500M,
            "granite_docling_v2_500m",
            "ibm-granite/granite-docling-v2-500m",
        ),
        (
            pb.VLM_PIPELINE_PRESET_GRANITE_DOCLING_V2_2B,
            "granite_docling_v2_2b",
            "ibm-granite/granite-docling-v2-2b",
        ),
    ],
)
async def test_granite_docling_v2_preset_through_grpc(tag, preset_id, expected_repo_id):
    from docling.datamodel.pipeline_options import ResponseFormat

    options = await _convert(
        pb.ConvertDocumentOptions(
            pipeline=pb.PROCESSING_PIPELINE_VLM, vlm_pipeline_preset=tag
        )
    )
    assert options.vlm_pipeline_preset == preset_id
    resolved = VlmConvertOptions.from_preset(preset_id)
    assert resolved.model_spec.default_repo_id == expected_repo_id
    assert resolved.model_spec.response_format == ResponseFormat.DOCLANG


def test_unknown_preset_tag_uses_the_raw_companion():
    options = pb.ConvertDocumentOptions(vlm_pipeline_preset_raw="granite_docling_v3")
    options.vlm_pipeline_preset = 31
    wired = _wire(options)
    assert wired.vlm_pipeline_preset == 31
    assert _preset_from_proto(wired, "vlm_pipeline_preset") == "granite_docling_v3"
    bare = pb.ConvertDocumentOptions()
    bare.vlm_pipeline_preset = 31
    with pytest.raises(ValueError, match="vlm_pipeline_preset_raw is absent"):
        _preset_from_proto(_wire(bare), "vlm_pipeline_preset")


# ---------------------------------------------------------------------------
# EngineModelConfig.min_engine_version, ApiModelConfig timeout and concurrency
# ---------------------------------------------------------------------------


def test_engine_model_config_min_engine_version():
    mapped = _to_engine_model_config(
        _wire(pb.EngineModelConfig(repo_id="org/m", min_engine_version="5.23.0"))
    )
    assert isinstance(mapped, EngineModelConfig)
    assert mapped.min_engine_version == "5.23.0"
    assert (
        _to_engine_model_config(_wire(pb.EngineModelConfig())).min_engine_version
        is None
    )


def test_api_model_config_timeout_and_concurrency():
    mapped = _to_api_model_config(_wire(pb.ApiModelConfig(timeout=90.0, concurrency=4)))
    assert isinstance(mapped, ApiModelConfig)
    assert mapped.timeout == 90.0
    assert mapped.concurrency == 4
    omitted = _to_api_model_config(_wire(pb.ApiModelConfig()))
    assert omitted.timeout is None
    assert omitted.concurrency is None


@pytest.mark.asyncio
async def test_model_config_fields_through_grpc():
    config = _doclang_vlm_config()
    config.model_spec.engine_overrides.append(
        pb.EngineModelConfigEntry(
            engine_type=pb.VLM_ENGINE_TYPE_TRANSFORMERS,
            config=pb.EngineModelConfig(min_engine_version="5.23.0"),
        )
    )
    config.model_spec.api_overrides.append(
        pb.ApiModelConfigEntry(
            engine_type=pb.VLM_ENGINE_TYPE_API,
            config=pb.ApiModelConfig(timeout=180.0, concurrency=4),
        )
    )
    options = await _convert(_vlm_options(config), _vlm_policy())
    spec = options.vlm_pipeline_custom_config.model_spec
    assert (
        spec.engine_overrides[VlmEngineType.TRANSFORMERS].min_engine_version == "5.23.0"
    )
    api = spec.api_overrides[VlmEngineType.API]
    assert api.timeout == 180.0
    assert api.concurrency == 4


# ---------------------------------------------------------------------------
# Callback admission (DOCLING_SERVE_ENABLE_CALLBACKS, MAX_CALLBACKS_PER_REQUEST)
# ---------------------------------------------------------------------------


def _callback(i: int) -> pb.CallbackSpec:
    return pb.CallbackSpec(url=f"https://hooks.example.com/done/{i}")


def _rest_detail(n: int, policy) -> str:
    """The REST detail for the same count, from the shared policy helper."""
    with pytest.raises(HTTPException) as exc_info:
        validate_callbacks([object()] * n, policy)
    return exc_info.value.detail


def test_default_settings_cap_is_five():
    policy = build_service_policy(DoclingServeSettings())
    assert policy.callbacks_enabled is True
    assert policy.max_callbacks_per_request == 5


@pytest.mark.asyncio
async def test_convert_sixth_callback_rejected_at_default_cap():
    policy = build_service_policy(DoclingServeSettings())
    request = _file_convert_request()
    request.request.callbacks.extend(_callback(i) for i in range(6))
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSource(_wire(request))
    assert exc_info.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert exc_info.value.details() == "Too many callbacks: 6 exceeds the maximum of 5."
    assert exc_info.value.details() == _rest_detail(6, policy)


@pytest.mark.asyncio
async def test_convert_five_callbacks_accepted_at_default_cap():
    policy = build_service_policy(DoclingServeSettings())
    orchestrator = FakeOrchestrator()
    request = _file_convert_request()
    request.request.callbacks.extend(_callback(i) for i in range(5))
    async with _server_with(policy=policy, orchestrator=orchestrator) as stub:
        await stub.ConvertSource(_wire(request))
    [call] = orchestrator.enqueue_kwargs
    assert len(call["callbacks"]) == 5


@pytest.mark.asyncio
async def test_convert_async_respects_configured_cap():
    policy = _policy(callbacks_enabled=True, max_callbacks_per_request=1)
    request = docling_serve_pb2.ConvertSourceAsyncRequest(
        request=_file_convert_request().request
    )
    request.request.callbacks.extend(_callback(i) for i in range(2))
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSourceAsync(_wire(request))
    assert exc_info.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert exc_info.value.details() == "Too many callbacks: 2 exceeds the maximum of 1."


@pytest.mark.asyncio
async def test_chunk_sixth_callback_rejected_at_default_cap():
    policy = build_service_policy(DoclingServeSettings())
    request = docling_serve_pb2.ChunkHybridSourceAsyncRequest(
        request=_dummy_hybrid_request()
    )
    request.request.callbacks.extend(_callback(i) for i in range(6))
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ChunkHybridSourceAsync(_wire(request))
    assert exc_info.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert exc_info.value.details() == _rest_detail(6, policy)


@pytest.mark.asyncio
async def test_chunk_callbacks_rejected_when_disabled():
    policy = _policy(callbacks_enabled=False)
    request = docling_serve_pb2.ChunkHybridSourceAsyncRequest(
        request=_dummy_hybrid_request()
    )
    request.request.callbacks.append(_callback(0))
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ChunkHybridSourceAsync(_wire(request))
    assert exc_info.value.details() == "Callbacks are disabled by server policy."


@pytest.mark.asyncio
async def test_disabled_wins_over_count_like_rest():
    policy = _policy(callbacks_enabled=False, max_callbacks_per_request=1)
    request = _file_convert_request()
    request.request.callbacks.extend(_callback(i) for i in range(3))
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSource(_wire(request))
    assert exc_info.value.details() == "Callbacks are disabled by server policy."
    assert exc_info.value.details() == _rest_detail(3, policy)


@pytest.mark.asyncio
async def test_batch_sixth_callback_rejected_at_default_cap():
    policy = build_service_policy(DoclingServeSettings())
    request = _batch_request(callbacks=[_callback(i) for i in range(6)])
    async with _server_with(policy=policy) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSourceBatch(_wire(request))
    assert exc_info.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert exc_info.value.details() == "Too many callbacks: 6 exceeds the maximum of 5."


@pytest.mark.asyncio
async def test_no_callbacks_is_never_rejected_when_disabled():
    policy = _policy(callbacks_enabled=False)
    orchestrator = FakeOrchestrator()
    async with _server_with(policy=policy, orchestrator=orchestrator) as stub:
        await stub.ConvertSource(_wire(_file_convert_request()))
    assert len(orchestrator.enqueue_kwargs) == 1


# ---------------------------------------------------------------------------
# Schema validator (failed on the first full run: pdf_backend_options has no
# field on ConvertDocumentsOptions)
# ---------------------------------------------------------------------------


def test_schema_validator_exempts_pdf_backend_options_by_name_only(caplog):
    import logging

    from docling.datamodel.service.options import ConvertDocumentsOptions

    from docling_serve.grpc import schema_validator

    assert "pdf_backend_options" not in ConvertDocumentsOptions.model_fields
    assert "pdf_backend_options" in schema_validator._PROTO_ONLY_FIELD_NAMES
    with caplog.at_level(logging.INFO):
        schema_validator.validate_serve_types_schema()
    assert "Serve fields in proto but not in Pydantic" not in caplog.text
    assert "Serve fields in Pydantic but not in proto" not in caplog.text


def test_schema_validator_walks_embed_render_dpi():
    """TesseractCliOcrOptions is a validated pair, so the new field is compared."""
    assert "embed_render_dpi" in TesseractCliOcrOptions.model_fields
    assert "embed_render_dpi" in pb.TesseractCliOcrOptions.DESCRIPTOR.fields_by_name


# ---------------------------------------------------------------------------
# Sync wait budget (test_convert_source_sync_ocr hit it on the first full run)
# ---------------------------------------------------------------------------


class _NeverCompletes(FakeOrchestrator):
    async def task_status(self, *, task_id: str, wait: float | None = None):
        task = await super().task_status(task_id=task_id, wait=wait)
        return task.model_copy(update={"task_status": TaskStatus.STARTED})


@pytest.mark.asyncio
async def test_sync_convert_past_max_sync_wait_is_deadline_exceeded(monkeypatch):
    monkeypatch.setattr(docling_serve_settings, "max_sync_wait", 1)
    monkeypatch.setattr(docling_serve_settings, "sync_poll_interval", 0.05)
    async with _server_with(orchestrator=_NeverCompletes()) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.ConvertSource(_wire(_file_convert_request()))
    assert exc_info.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
    assert exc_info.value.details() == (
        "Conversion is taking too long. Increase DOCLING_SERVE_MAX_SYNC_WAIT."
    )


@pytest.mark.asyncio
async def test_sync_convert_within_max_sync_wait_returns_document(monkeypatch):
    monkeypatch.setattr(docling_serve_settings, "max_sync_wait", 30)
    async with _server_with() as stub:
        response = await stub.ConvertSource(_wire(_file_convert_request()))
    assert response.response.HasField("document")


class _RestNeverCompletes:
    """REST orchestrator stub: the task is accepted and never finishes."""

    def __init__(self) -> None:
        self.task = None

    async def enqueue(self, **kwargs):
        from docling_jobkit.datamodel.task import Task

        self.task = Task.model_construct(
            task_id="task-slow",
            task_type=kwargs["task_type"],
            sources=kwargs["sources"],
            task_status=TaskStatus.STARTED,
        )
        return self.task

    async def task_status(self, *, task_id: str, wait: float | None = None):
        del task_id, wait
        return self.task

    async def get_queue_position(self, task_id: str):
        del task_id
        return 0


@pytest.mark.asyncio
async def test_rest_sync_convert_past_max_sync_wait_is_504(monkeypatch):
    """REST twin of the gRPC timeout test (test_2-*-all-outputs hit 504 under load)."""
    from unittest.mock import patch

    from httpx import ASGITransport, AsyncClient

    from docling_serve import app as app_module

    orchestrator = _RestNeverCompletes()
    monkeypatch.setattr(app_module.docling_serve_settings, "max_sync_wait", 1)
    monkeypatch.setattr(app_module.docling_serve_settings, "sync_poll_interval", 0.05)
    monkeypatch.setattr(app_module, "get_async_orchestrator", lambda: orchestrator)
    with patch.object(app_module, "setup_otel_instrumentation"):
        app = app_module.create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://app.io"
    ) as client:
        response = await client.post(
            "/v1/convert/source",
            json={"sources": [{"kind": "http", "url": "https://example.com/a.pdf"}]},
        )
    assert response.status_code == 504
    assert "DOCLING_SERVE_MAX_SYNC_WAIT=1" in response.json()["detail"]
