from datetime import UTC

import pytest

from docling.datamodel.base_models import InputFormat, OutputFormat
from docling.datamodel.pipeline_options import (
    PdfBackend,
    ProcessingPipeline,
    TableFormerMode,
)
from docling.datamodel.pipeline_options_vlm_model import (
    InferenceFramework,
    ResponseFormat,
    TransformersModelType,
)
from docling.datamodel.service.requests import (
    FileSourceRequest,
    HttpSourceRequest,
    S3SourceRequest,
)
from docling.datamodel.service.targets import (
    AzureBlobTarget,
    GoogleCloudStorageTarget,
    GoogleDriveTarget,
    InBodyTarget,
    PutTarget,
    S3Target,
    ZipTarget,
)
from docling.datamodel.vlm_model_specs import VlmModelType
from docling_core.types.doc import ImageRefMode
from docling_core.types.doc.labels import PictureClassificationLabel
from docling_jobkit.datamodel.chunking import HybridChunkerOptions

from docling_serve.grpc.gen.ai.docling.core.v1 import docling_document_pb2
from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2
from docling_serve.grpc.mapping import (
    _build_exports,
    _map_image_ref_mode,
    _map_inference_framework,
    _map_input_format,
    _map_ocr_engine,
    _map_output_format,
    _map_pdf_backend,
    _map_picture_classification_labels,
    _map_pipeline,
    _map_response_format,
    _map_table_mode,
    _map_transformers_model_type,
    _map_vlm_engine_type,
    _map_vlm_model_type,
    _scalar_map_to_dict,
    _scalar_value_to_python,
    _task_status_enum,
    requested_output_formats,
    to_convert_options,
    to_hybrid_chunk_options,
    to_task_sources,
    to_task_target,
    zip_result_to_proto,
)

pytestmark = pytest.mark.unit


def _scalar_map(**kwargs):
    out = {}
    for key, value in kwargs.items():
        msg = docling_serve_types_pb2.ScalarValue()
        if isinstance(value, bool):
            msg.bool_value = value
        elif isinstance(value, int):
            msg.int_value = value
        elif isinstance(value, float):
            msg.double_value = value
        else:
            msg.string_value = str(value)
        out[key] = msg
    return out


def _minimal_vlm_model_spec(name="spec", repo_id="repo/model"):
    return docling_serve_types_pb2.VlmModelSpec(
        name=name,
        default_repo_id=repo_id,
        prompt="p",
        response_format=docling_serve_types_pb2.RESPONSE_FORMAT_MARKDOWN,
    )


def _minimal_vlm_convert_options(repo_id="repo/model"):
    return docling_serve_types_pb2.VlmConvertOptions(
        engine_options=docling_serve_types_pb2.BaseVlmEngineOptions(
            engine_type=docling_serve_types_pb2.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=_minimal_vlm_model_spec(repo_id=repo_id),
    )


def _minimal_picture_description_custom(url_prompt="describe"):
    return docling_serve_types_pb2.PictureDescriptionVlmEngineOptions(
        engine_options=docling_serve_types_pb2.BaseVlmEngineOptions(
            engine_type=docling_serve_types_pb2.VLM_ENGINE_TYPE_API
        ),
        model_spec=_minimal_vlm_model_spec(name="pd", repo_id="pd/model"),
        prompt=url_prompt,
    )


def _minimal_code_formula_custom(temperature=0.0):
    spec = _minimal_vlm_model_spec(name="cf", repo_id="cf/model")
    spec.temperature = temperature
    return docling_serve_types_pb2.CodeFormulaVlmOptions(
        engine_options=docling_serve_types_pb2.BaseVlmEngineOptions(
            engine_type=docling_serve_types_pb2.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=spec,
    )


def test_enum_mappings():
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_PDF) == InputFormat.PDF
    )
    assert (
        _map_output_format(docling_serve_types_pb2.OUTPUT_FORMAT_MARKDOWN)
        == OutputFormat.MARKDOWN
    )
    assert (
        _map_image_ref_mode(docling_serve_types_pb2.IMAGE_REF_MODE_REFERENCED)
        == ImageRefMode.REFERENCED
    )
    assert _map_ocr_engine(docling_serve_types_pb2.OCR_ENGINE_TESSEROCR) == "tesserocr"
    assert _map_ocr_engine(docling_serve_types_pb2.OCR_ENGINE_TESSERACT) == "tesseract"
    assert (
        _map_pdf_backend(docling_serve_types_pb2.PDF_BACKEND_DLPARSE_V4)
        == PdfBackend.DLPARSE_V4
    )
    assert (
        _map_table_mode(docling_serve_types_pb2.TABLE_FORMER_MODE_FAST)
        == TableFormerMode.FAST
    )
    assert (
        _map_pipeline(docling_serve_types_pb2.PROCESSING_PIPELINE_VLM)
        == ProcessingPipeline.VLM
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_GOT_OCR_2)
        == VlmModelType.GOT_OCR_2
    )
    assert (
        _map_response_format(docling_serve_types_pb2.RESPONSE_FORMAT_PLAINTEXT)
        == ResponseFormat.PLAINTEXT
    )
    assert (
        _map_inference_framework(
            docling_serve_types_pb2.INFERENCE_FRAMEWORK_TRANSFORMERS
        )
        == InferenceFramework.TRANSFORMERS
    )
    assert (
        _map_transformers_model_type(
            docling_serve_types_pb2.TRANSFORMERS_MODEL_TYPE_AUTOMODEL_IMAGETEXTTOTEXT
        )
        == TransformersModelType.AUTOMODEL_IMAGETEXTTOTEXT
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_LATEX)
        == InputFormat.LATEX
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_IWORK_PAGES)
        == InputFormat.IWORK_PAGES
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_EBCDIC)
        == InputFormat.EBCDIC
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_RTF) == InputFormat.RTF
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_MHTML)
        == InputFormat.MHTML
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_AFP) == InputFormat.AFP
    )
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_IWORK_KEYNOTE)
        == InputFormat.IWORK_KEYNOTE
    )
    assert (
        _map_output_format(docling_serve_types_pb2.OUTPUT_FORMAT_YAML)
        == OutputFormat.YAML
    )
    assert (
        _map_output_format(docling_serve_types_pb2.OUTPUT_FORMAT_VTT)
        == OutputFormat.VTT
    )
    if hasattr(OutputFormat, "LATEX"):
        assert (
            _map_output_format(docling_serve_types_pb2.OUTPUT_FORMAT_LATEX)
            == OutputFormat.LATEX
        )
    assert (
        _map_pdf_backend(docling_serve_types_pb2.PDF_BACKEND_DOCLING_PARSE)
        == PdfBackend.DOCLING_PARSE
    )
    assert (
        _map_pdf_backend(docling_serve_types_pb2.PDF_BACKEND_THREADED_DOCLING_PARSE)
        == PdfBackend.THREADED_DOCLING_PARSE
    )
    assert (
        _map_pipeline(docling_serve_types_pb2.PROCESSING_PIPELINE_LEGACY)
        == ProcessingPipeline.LEGACY
    )
    if hasattr(ProcessingPipeline, "NATIVE"):
        assert (
            _map_pipeline(docling_serve_types_pb2.PROCESSING_PIPELINE_NATIVE)
            == ProcessingPipeline.NATIVE
        )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_GRANITEDOCLING)
        == VlmModelType.GRANITEDOCLING
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_GRANITEDOCLING_VLLM)
        == VlmModelType.GRANITEDOCLING_VLLM
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_DEEPSEEKOCR_OLLAMA)
        == VlmModelType.DEEPSEEKOCR_OLLAMA
    )
    # New VlmModelType values added upstream after the gRPC PR was opened.
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_NANONETS_OCR2)
        == VlmModelType.NANONETS_OCR2
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_NANONETS_OCR2_VLLM)
        == VlmModelType.NANONETS_OCR2_VLLM
    )
    assert (
        _map_vlm_model_type(
            docling_serve_types_pb2.VLM_MODEL_TYPE_NANONETS_OCR2_LMSTUDIO
        )
        == VlmModelType.NANONETS_OCR2_LMSTUDIO
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_GLMOCR)
        == VlmModelType.GLMOCR
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_GLMOCR_VLLM)
        == VlmModelType.GLMOCR_VLLM
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_LIGHTONOCR)
        == VlmModelType.LIGHTONOCR
    )
    assert (
        _map_vlm_model_type(docling_serve_types_pb2.VLM_MODEL_TYPE_LIGHTONOCR_VLLM)
        == VlmModelType.LIGHTONOCR_VLLM
    )

    assert _map_input_format(0) is None
    assert _map_output_format(0) is None


def test_vlm_model_type_proto_covers_pydantic():
    """Guard against future drift: every Pydantic VlmModelType value must be reachable
    via _map_vlm_model_type from at least one proto enum tag."""
    reachable: set[VlmModelType] = set()
    for value in docling_serve_types_pb2.VlmModelType.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_vlm_model_type(value.number)
        if mapped is not None:
            reachable.add(mapped)
    missing = set(VlmModelType) - reachable
    assert not missing, (
        f"Pydantic VlmModelType values not reachable from any proto tag: "
        f"{sorted(m.name for m in missing)}. "
        f"Add a proto tag in docling_serve_types.proto and a mapping entry."
    )


def test_pdf_backend_proto_covers_pydantic():
    """Guard against future drift: every Pydantic PdfBackend value must be reachable
    via _map_pdf_backend from at least one proto enum tag."""
    reachable: set[PdfBackend] = set()
    for value in docling_serve_types_pb2.PdfBackend.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_pdf_backend(value.number)
        if mapped is not None:
            reachable.add(mapped)
    missing = set(PdfBackend) - reachable
    assert not missing, (
        f"Pydantic PdfBackend values not reachable from any proto tag: "
        f"{sorted(m.name for m in missing)}. "
        f"Add a proto tag in docling_serve_types.proto and a mapping entry."
    )


def test_pdf_backend_rest_string_values_match_slim_2128():
    """slim 2.128 renamed REST strings; proto tags must still hit the same members."""
    assert PdfBackend.THREADED_DOCLING_PARSE.value == "docling_parse"
    assert PdfBackend.DOCLING_PARSE.value == "_docling_parse"
    assert (
        _map_pdf_backend(docling_serve_types_pb2.PDF_BACKEND_THREADED_DOCLING_PARSE)
        == PdfBackend.THREADED_DOCLING_PARSE
    )
    assert (
        _map_pdf_backend(docling_serve_types_pb2.PDF_BACKEND_DOCLING_PARSE)
        == PdfBackend.DOCLING_PARSE
    )


def test_to_convert_options_unsupported_pipeline_tag_rejected(monkeypatch):
    """A pipeline tag the proto defines but the installed engine lacks must raise
    rather than silently fall back to the default pipeline."""
    import docling_serve.grpc.mapping as mapping_mod

    monkeypatch.setattr(mapping_mod, "_map_pipeline", lambda value: None)
    opts = docling_serve_types_pb2.ConvertDocumentOptions(
        pipeline=docling_serve_types_pb2.PROCESSING_PIPELINE_NATIVE
    )
    with pytest.raises(ValueError, match="PROCESSING_PIPELINE_NATIVE"):
        to_convert_options(opts)


def test_to_convert_options_native_pipeline_maps():
    """PROCESSING_PIPELINE_NATIVE is live on docling-slim >= 2.126."""
    opts = docling_serve_types_pb2.ConvertDocumentOptions(
        pipeline=docling_serve_types_pb2.PROCESSING_PIPELINE_NATIVE
    )
    mapped = to_convert_options(opts)
    assert mapped.pipeline == ProcessingPipeline.NATIVE


def test_to_convert_options_unknown_pipeline_int_dropped():
    """A numeric tag this proto does not know (newer client) is ignored, matching
    the lenient handling of every other enum field."""
    opts = docling_serve_types_pb2.ConvertDocumentOptions()
    opts.pipeline = 999
    mapped = to_convert_options(opts)
    assert mapped.pipeline == to_convert_options(None).pipeline


def test_processing_pipeline_proto_covers_pydantic():
    """Guard against future drift: every Pydantic ProcessingPipeline value must be
    reachable via _map_pipeline from at least one proto enum tag."""
    reachable: set[ProcessingPipeline] = set()
    for value in docling_serve_types_pb2.ProcessingPipeline.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_pipeline(value.number)
        if mapped is not None:
            reachable.add(mapped)
    missing = set(ProcessingPipeline) - reachable
    assert not missing, (
        f"Pydantic ProcessingPipeline values not reachable from any proto tag: "
        f"{sorted(m.name for m in missing)}. "
        f"Add a proto tag in docling_serve_types.proto and a mapping entry."
    )


def test_input_format_proto_covers_pydantic():
    """Guard against future drift in InputFormat (proto vs Pydantic)."""
    reachable: set[InputFormat] = set()
    for value in docling_serve_types_pb2.InputFormat.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_input_format(value.number)
        if mapped is not None:
            reachable.add(mapped)
    missing = set(InputFormat) - reachable
    assert not missing, (
        f"InputFormat values not reachable from any proto tag: "
        f"{sorted(m.name for m in missing)}. "
        f"Add a proto tag in docling_serve_types.proto and a mapping entry."
    )


def test_output_format_proto_covers_pydantic():
    """Guard against future drift in OutputFormat (proto vs Pydantic)."""
    from docling.datamodel.base_models import OutputFormat as DoclingOutputFormat

    reachable: set[OutputFormat] = set()
    for value in docling_serve_types_pb2.OutputFormat.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_output_format(value.number)
        if mapped is not None:
            reachable.add(mapped)
    pyd = {
        OutputFormat[member.name]
        for member in DoclingOutputFormat
        if member.name in OutputFormat.__members__
    }
    missing = pyd - reachable
    assert not missing, (
        f"OutputFormat values not reachable from any proto tag: "
        f"{sorted(m.name for m in missing)}"
    )


def test_build_exports_doclang_and_latex():
    from types import SimpleNamespace

    from docling_core.types.doc.document import DoclingDocument

    requested = {OutputFormat.DOCLANG}
    if hasattr(OutputFormat, "LATEX"):
        requested.add(OutputFormat.LATEX)
    exports = _build_exports(
        SimpleNamespace(
            json_content=DoclingDocument(name="n"),
            md_content=None,
            html_content=None,
            text_content=None,
            doctags_content=None,
            doclang_content="<doc/>",
            latex_content=None,
        ),
        requested,
    )
    assert exports is not None
    assert exports.doclang == "<doc/>"
    if hasattr(OutputFormat, "LATEX"):
        assert exports.HasField("latex")


def test_build_exports_yaml_vtt_html_split_page():
    from types import SimpleNamespace

    from docling_core.types.doc.document import DoclingDocument

    doc = DoclingDocument(name="n")
    exports = _build_exports(
        SimpleNamespace(
            json_content=doc,
            md_content=None,
            html_content=None,
            text_content=None,
            doctags_content=None,
            doclang_content=None,
        ),
        {
            OutputFormat.YAML,
            OutputFormat.VTT,
            OutputFormat.HTML_SPLIT_PAGE,
        },
    )
    assert exports is not None
    assert exports.HasField("yaml")
    assert "name: n" in exports.yaml or "n" in exports.yaml
    assert exports.HasField("vtt")
    assert exports.vtt.startswith("WEBVTT")
    assert exports.HasField("html_split_page")
    assert "<html" in exports.html_split_page.lower()


def test_build_exports_dclx():
    from types import SimpleNamespace

    from docling_core.types.doc.document import DoclingDocument

    exports = _build_exports(
        SimpleNamespace(
            json_content=DoclingDocument(name="n"),
            md_content=None,
            html_content=None,
            text_content=None,
            doctags_content=None,
            doclang_content=None,
        ),
        {OutputFormat.DCLX},
    )
    assert exports is not None
    assert exports.HasField("dclx")
    assert exports.dclx[:4] == b"PK\x03\x04"


def test_to_task_sources_and_target():
    sources = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                file=docling_serve_types_pb2.FileSource(
                    base64_string="aGVsbG8=",
                    filename="test.pdf",
                )
            ),
            docling_serve_types_pb2.Source(
                http=docling_serve_types_pb2.HttpSource(
                    url="https://example.com/doc.pdf"
                )
            ),
            docling_serve_types_pb2.Source(
                s3=docling_serve_types_pb2.S3Source(
                    endpoint="s3.example.com",
                    access_key="a",
                    secret_key="b",
                    bucket="bucket",
                    key_prefix="prefix",
                    verify_ssl=True,
                    region="us-east-2",
                )
            ),
        ]
    )

    assert isinstance(sources[0], FileSourceRequest)
    assert isinstance(sources[1], HttpSourceRequest)
    assert isinstance(sources[2], S3SourceRequest)
    assert sources[2].region == "us-east-2"

    assert isinstance(to_task_target(None), InBodyTarget)
    assert isinstance(
        to_task_target(
            docling_serve_types_pb2.Target(zip=docling_serve_types_pb2.ZipTarget())
        ),
        ZipTarget,
    )
    assert isinstance(
        to_task_target(
            docling_serve_types_pb2.Target(
                put=docling_serve_types_pb2.PutTarget(url="https://example.com")
            )
        ),
        PutTarget,
    )
    s3_tgt = to_task_target(
        docling_serve_types_pb2.Target(
            s3=docling_serve_types_pb2.S3Target(
                endpoint="s3.example.com",
                access_key="a",
                secret_key="b",
                bucket="bucket",
                verify_ssl=True,
                region="eu-west-1",
            )
        )
    )
    assert isinstance(s3_tgt, S3Target)
    assert s3_tgt.region == "eu-west-1"
    presigned = to_task_target(
        docling_serve_types_pb2.Target(
            presigned_url=docling_serve_types_pb2.PreSignedUrlTarget()
        )
    )
    assert presigned.kind == "presigned_url"


def test_conversion_status_enum_and_raw():
    """Recognized statuses set only the enum; unknown values fall back to raw."""
    from docling.datamodel.base_models import ConversionStatus

    from docling_serve.grpc.mapping import _conversion_status_enum_and_raw

    enum_val, raw = _conversion_status_enum_and_raw(ConversionStatus.SUCCESS)
    assert enum_val == docling_serve_types_pb2.CONVERSION_STATUS_SUCCESS
    assert raw is None

    enum_val, raw = _conversion_status_enum_and_raw("partial_success")
    assert enum_val == docling_serve_types_pb2.CONVERSION_STATUS_PARTIAL_SUCCESS
    assert raw is None

    enum_val, raw = _conversion_status_enum_and_raw("some_future_status")
    assert enum_val == docling_serve_types_pb2.CONVERSION_STATUS_UNSPECIFIED
    assert raw == "some_future_status"


def test_error_item_component_type_enum_and_raw():
    """Known component types map to the enum; unknown ones use the raw fallback."""
    from docling.datamodel.base_models import ErrorItem

    from docling_serve.grpc.mapping import _error_item_to_proto

    known = _error_item_to_proto(
        ErrorItem(
            component_type="model",
            module_name="layout",
            error_message="boom",
        )
    )
    assert known.component_type == docling_serve_types_pb2.DOCLING_COMPONENT_TYPE_MODEL
    assert not known.HasField("component_type_raw")
    assert known.error_message == "boom"


def test_conversion_status_proto_covers_pydantic():
    """Guard against drift: every docling ConversionStatus maps to a proto tag."""
    from docling.datamodel.base_models import ConversionStatus

    from docling_serve.grpc.mapping import _conversion_status_enum_and_raw

    unspecified = docling_serve_types_pb2.CONVERSION_STATUS_UNSPECIFIED
    unmapped = []
    for member in ConversionStatus:
        enum_val, raw = _conversion_status_enum_and_raw(member)
        if enum_val == unspecified or raw is not None:
            unmapped.append(member.value)
    assert not unmapped, (
        f"ConversionStatus values falling back to raw (add proto tags): {unmapped}"
    )


def test_component_type_proto_covers_pydantic():
    """Guard against drift: every DoclingComponentType maps to a proto tag."""
    from docling.datamodel.base_models import DoclingComponentType, ErrorItem

    from docling_serve.grpc.mapping import _error_item_to_proto

    unmapped = []
    for member in DoclingComponentType:
        item = _error_item_to_proto(
            ErrorItem(
                component_type=member,
                module_name="m",
                error_message="e",
            )
        )
        if item.HasField("component_type_raw"):
            unmapped.append(member.value)
    assert not unmapped, (
        f"DoclingComponentType values falling back to raw (add proto tags): {unmapped}"
    )


def test_to_task_sources_empty_oneof_raises():
    """A Source with no variant set raises ValueError."""
    with pytest.raises(ValueError, match="no variant set"):
        to_task_sources([docling_serve_types_pb2.Source()])


def test_to_task_sources_mixed_with_empty_oneof_raises():
    """If any Source in the list has no variant, ValueError is raised."""
    with pytest.raises(ValueError, match="index 1"):
        to_task_sources(
            [
                docling_serve_types_pb2.Source(
                    file=docling_serve_types_pb2.FileSource(
                        base64_string="aGVsbG8=", filename="a.pdf"
                    )
                ),
                docling_serve_types_pb2.Source(),  # no variant
            ]
        )


def test_to_convert_options_full():
    table_custom = _scalar_map(mode="accurate")
    layout_custom = _scalar_map(labels="title,table")

    options = docling_serve_types_pb2.ConvertDocumentOptions(
        from_formats=[docling_serve_types_pb2.INPUT_FORMAT_PDF],
        to_formats=[docling_serve_types_pb2.OUTPUT_FORMAT_TEXT],
        image_export_mode=docling_serve_types_pb2.IMAGE_REF_MODE_EMBEDDED,
        do_ocr=True,
        force_ocr=False,
        ocr_engine=docling_serve_types_pb2.OCR_ENGINE_EASYOCR,
        ocr_lang=["en"],
        pdf_backend=docling_serve_types_pb2.PDF_BACKEND_PYPDFIUM2,
        table_mode=docling_serve_types_pb2.TABLE_FORMER_MODE_ACCURATE,
        table_cell_matching=True,
        pipeline=docling_serve_types_pb2.PROCESSING_PIPELINE_STANDARD,
        page_range=docling_document_pb2.IntSpan(start=1, end=2),
        document_timeout=12.0,
        abort_on_error=True,
        do_table_structure=True,
        include_images=True,
        images_scale=0.75,
        md_page_break_placeholder="---",
        md_compact_tables=True,
        do_code_enrichment=True,
        do_formula_enrichment=True,
        do_picture_classification=True,
        do_picture_description=True,
        picture_description_area_threshold=0.2,
        picture_description_local=docling_serve_types_pb2.PictureDescriptionLocal(
            repo_id="repo",
            prompt="describe",
        ),
        vlm_pipeline_model_local=docling_serve_types_pb2.VlmModelLocal(
            repo_id="local-model",
            response_format=docling_serve_types_pb2.RESPONSE_FORMAT_DOCTAGS,
            inference_framework=docling_serve_types_pb2.INFERENCE_FRAMEWORK_TRANSFORMERS,
            transformers_model_type=docling_serve_types_pb2.TRANSFORMERS_MODEL_TYPE_AUTOMODEL,
        ),
        do_chart_extraction=True,
        table_structure_custom_config=table_custom,
        layout_custom_config=layout_custom,
    )

    mapped = to_convert_options(options)
    assert mapped.from_formats == [InputFormat.PDF]
    assert mapped.to_formats == [OutputFormat.TEXT]
    assert mapped.image_export_mode == ImageRefMode.EMBEDDED
    assert mapped.do_ocr is True
    assert mapped.force_ocr is False
    assert mapped.ocr_engine == "easyocr"
    assert mapped.ocr_lang == ["en"]
    assert mapped.pdf_backend == PdfBackend.PYPDFIUM2
    assert mapped.table_mode == TableFormerMode.ACCURATE
    assert mapped.table_cell_matching is True
    assert mapped.pipeline == ProcessingPipeline.STANDARD
    assert mapped.page_range == (1, 2)
    assert mapped.document_timeout == 12.0
    assert mapped.abort_on_error is True
    assert mapped.do_table_structure is True
    assert mapped.include_images is True
    assert mapped.images_scale == 0.75
    assert mapped.md_page_break_placeholder == "---"
    if "md_compact_tables" in type(mapped).model_fields:
        assert mapped.md_compact_tables is True
    assert mapped.do_code_enrichment is True
    assert mapped.do_formula_enrichment is True
    assert mapped.do_picture_classification is True
    assert mapped.do_picture_description is True
    assert mapped.picture_description_area_threshold == 0.2
    data = mapped.model_dump(exclude_none=True)
    assert data["picture_description_local"]["repo_id"] == "repo"
    assert data["picture_description_local"]["prompt"] == "describe"
    assert data["vlm_pipeline_model_local"]["repo_id"] == "local-model"
    assert data["vlm_pipeline_model_local"]["response_format"] == ResponseFormat.DOCTAGS
    assert mapped.do_chart_extraction is True
    assert data["table_structure_custom_config"]["mode"] == "accurate"
    assert data["layout_custom_config"]["labels"] == "title,table"


def test_to_convert_options_new_presets():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        do_chart_extraction=True,
        vlm_pipeline_preset_raw="vlm-default",
        picture_description_preset_raw="pd-default",
        code_formula_preset_raw="cf-default",
    )

    mapped = to_convert_options(options)
    assert mapped.do_chart_extraction is True
    assert mapped.vlm_pipeline_preset == "vlm-default"
    assert mapped.picture_description_preset == "pd-default"
    assert mapped.code_formula_preset == "cf-default"


def test_to_convert_options_new_custom_configs():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        vlm_pipeline_custom_config=_minimal_vlm_convert_options(
            "ibm-granite/granite-vision-3.2-2b"
        ),
        picture_description_custom_config=_minimal_picture_description_custom(),
        code_formula_custom_config=_minimal_code_formula_custom(0.0),
    )

    mapped = to_convert_options(options)
    data = mapped.model_dump(exclude_none=True)
    assert (
        data["vlm_pipeline_custom_config"]["model_spec"]["default_repo_id"]
        == "ibm-granite/granite-vision-3.2-2b"
    )
    assert data["picture_description_custom_config"]["prompt"] == "describe"
    assert data["code_formula_custom_config"]["model_spec"]["temperature"] == 0.0


def test_to_convert_options_new_pipeline_presets():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        ocr_preset_raw="ocr-default",
        table_structure_preset_raw="ts-default",
        layout_preset_raw="layout-default",
        picture_classification_preset_raw="pc-default",
    )

    mapped = to_convert_options(options)
    assert mapped.ocr_preset == "ocr-default"
    assert mapped.table_structure_preset == "ts-default"
    assert mapped.layout_preset == "layout-default"
    assert mapped.picture_classification_preset == "pc-default"


def test_to_convert_options_new_pipeline_custom_configs():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        ocr_custom_config=_scalar_map(lang="eng,deu"),
        picture_classification_custom_config=_scalar_map(threshold=0.5),
    )

    mapped = to_convert_options(options)
    data = mapped.model_dump(exclude_none=True)
    assert data["ocr_custom_config"]["lang"] == "eng,deu"
    assert data["picture_classification_custom_config"]["threshold"] == 0.5


def test_to_convert_options_picture_description_api():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        picture_description_api=docling_serve_types_pb2.PictureDescriptionApi(
            url="https://api.example.com",
            timeout=3.0,
            concurrency=2,
            prompt="describe",
        )
    )

    mapped = to_convert_options(options)
    data = mapped.model_dump(exclude_none=True)
    assert str(data["picture_description_api"]["url"]) == "https://api.example.com/"
    assert data["picture_description_api"]["timeout"] == 3.0
    assert data["picture_description_api"]["concurrency"] == 2
    assert data["picture_description_api"]["prompt"] == "describe"


def test_to_convert_options_new_enum_values():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        from_formats=[
            docling_serve_types_pb2.INPUT_FORMAT_LATEX,
            docling_serve_types_pb2.INPUT_FORMAT_VTT,
            docling_serve_types_pb2.INPUT_FORMAT_XML_XBRL,
            docling_serve_types_pb2.INPUT_FORMAT_IWORK_PAGES,
            docling_serve_types_pb2.INPUT_FORMAT_IWORK_KEYNOTE,
            docling_serve_types_pb2.INPUT_FORMAT_EBCDIC,
        ],
        to_formats=[
            docling_serve_types_pb2.OUTPUT_FORMAT_YAML,
            docling_serve_types_pb2.OUTPUT_FORMAT_VTT,
        ],
        pdf_backend=docling_serve_types_pb2.PDF_BACKEND_DOCLING_PARSE,
        pipeline=docling_serve_types_pb2.PROCESSING_PIPELINE_LEGACY,
        vlm_pipeline_model=docling_serve_types_pb2.VLM_MODEL_TYPE_GRANITEDOCLING,
        ocr_engine=docling_serve_types_pb2.OCR_ENGINE_TESSEROCR,
    )
    mapped = to_convert_options(options)
    assert mapped.from_formats == [
        InputFormat.LATEX,
        InputFormat.VTT,
        InputFormat.XML_XBRL,
        InputFormat.IWORK_PAGES,
        InputFormat.IWORK_KEYNOTE,
        InputFormat.EBCDIC,
    ]
    assert mapped.to_formats == [OutputFormat.YAML, OutputFormat.VTT]
    assert mapped.pdf_backend == PdfBackend.DOCLING_PARSE
    assert mapped.pipeline == ProcessingPipeline.LEGACY
    assert mapped.vlm_pipeline_model == VlmModelType.GRANITEDOCLING
    assert mapped.ocr_engine == "tesserocr"


def test_requested_output_formats_default_and_custom():
    assert requested_output_formats(None) == set()
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        to_formats=[
            docling_serve_types_pb2.OUTPUT_FORMAT_TEXT,
            docling_serve_types_pb2.OUTPUT_FORMAT_MARKDOWN,
        ]
    )
    assert requested_output_formats(options) == {
        OutputFormat.TEXT,
        OutputFormat.MARKDOWN,
    }


def test_to_hybrid_chunk_options():
    options = docling_serve_types_pb2.HybridChunkerOptions(
        use_markdown_tables=True,
        include_raw_text=False,
        max_tokens=256,
        tokenizer="tok",
        merge_peers=True,
        use_markdown_images=True,
        image_placeholder="[img]",
    )

    mapped = to_hybrid_chunk_options(options)
    assert isinstance(mapped, HybridChunkerOptions)
    assert mapped.use_markdown_tables is True
    assert mapped.include_raw_text is False
    assert mapped.max_tokens == 256
    assert mapped.tokenizer == "tok"
    assert mapped.merge_peers is True
    assert mapped.use_markdown_images is True
    assert mapped.image_placeholder == "[img]"


def test_to_convert_options_heading_hierarchy():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        do_pdf_heading_hierarchy=True,
        pdf_heading_hierarchy_options=docling_serve_types_pb2.HeadingHierarchyOptions(
            enabled=True,
            use_bookmarks=True,
            use_numbering=False,
            use_style=True,
            numbering_schemes=[
                docling_serve_types_pb2.NUMBERING_SCHEME_ARABIC,
                docling_serve_types_pb2.NUMBERING_SCHEME_ALPHA_L,
            ],
            max_level=4,
            bookmark_match_threshold=0.9,
            use_font_style=False,
            style_size_tolerance=0.1,
        ),
    )

    mapped = to_convert_options(options)
    assert mapped.do_pdf_heading_hierarchy is True
    heading = mapped.pdf_heading_hierarchy_options
    assert heading.enabled is True
    assert heading.use_bookmarks is True
    assert heading.use_numbering is False
    assert heading.use_style is True
    assert heading.numbering_schemes == ["arabic", "alpha_l"]
    assert heading.max_level == 4
    assert heading.bookmark_match_threshold == 0.9
    # Docling >=2.120 fields; silently dropped on older installed models.
    if "use_font_style" in type(heading).model_fields:
        assert heading.use_font_style is False
    if "style_size_tolerance" in type(heading).model_fields:
        assert heading.style_size_tolerance == 0.1


def test_task_status_enum():
    assert (
        _task_status_enum("success")
        == docling_serve_types_pb2.TaskStatus.TASK_STATUS_SUCCESS
    )
    assert (
        _task_status_enum("unknown")
        == docling_serve_types_pb2.TaskStatus.TASK_STATUS_UNSPECIFIED
    )


def test_enum_mappings_unspecified_returns_none():
    """UNSPECIFIED (0) must map to None for every enum mapper."""
    assert _map_input_format(0) is None
    assert _map_output_format(0) is None
    assert _map_image_ref_mode(0) is None
    assert _map_ocr_engine(0) is None
    assert _map_pdf_backend(0) is None
    assert _map_table_mode(0) is None
    assert _map_pipeline(0) is None
    assert _map_vlm_model_type(0) is None
    assert _map_response_format(0) is None
    assert _map_inference_framework(0) is None
    assert _map_transformers_model_type(0) is None


def test_enum_mappings_bogus_values_return_none():
    """Out-of-range / future enum values must map to None, not crash."""
    bogus = 9999
    assert _map_input_format(bogus) is None
    assert _map_output_format(bogus) is None
    assert _map_image_ref_mode(bogus) is None
    assert _map_ocr_engine(bogus) is None
    assert _map_pdf_backend(bogus) is None
    assert _map_table_mode(bogus) is None
    assert _map_pipeline(bogus) is None
    assert _map_vlm_model_type(bogus) is None
    assert _map_response_format(bogus) is None
    assert _map_inference_framework(bogus) is None
    assert _map_transformers_model_type(bogus) is None


def test_task_status_enum_all_values():
    """Every known TaskStatus string maps to the correct proto enum."""
    assert (
        _task_status_enum("pending")
        == docling_serve_types_pb2.TaskStatus.TASK_STATUS_PENDING
    )
    assert (
        _task_status_enum("started")
        == docling_serve_types_pb2.TaskStatus.TASK_STATUS_STARTED
    )
    assert (
        _task_status_enum("failure")
        == docling_serve_types_pb2.TaskStatus.TASK_STATUS_FAILURE
    )


def test_to_task_sources_cloud_connectors():
    sources = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                azure_blob=docling_serve_types_pb2.AzureBlobSource(
                    account_name="acct",
                    container="in",
                    connection_string="UseDevelopmentStorage=true",
                )
            ),
            docling_serve_types_pb2.Source(
                google_cloud_storage=docling_serve_types_pb2.GoogleCloudStorageSource(
                    bucket="b",
                    project="p",
                )
            ),
            docling_serve_types_pb2.Source(
                google_drive=docling_serve_types_pb2.GoogleDriveSource(
                    path_id="folder",
                    refresh_token="rtok",
                    credentials_path="/tmp/creds.json",
                )
            ),
            docling_serve_types_pb2.Source(
                generic=docling_serve_types_pb2.GenericSource(
                    kind="filenet",
                    attributes=_scalar_map(path="/x"),
                )
            ),
        ]
    )
    from docling.datamodel.service.requests import (
        AzureBlobSourceRequest,
        GenericSourceRequest,
        GoogleCloudStorageSourceRequest,
        GoogleDriveSourceRequest,
    )

    assert isinstance(sources[0], AzureBlobSourceRequest)
    assert isinstance(sources[1], GoogleCloudStorageSourceRequest)
    assert isinstance(sources[2], GoogleDriveSourceRequest)
    assert isinstance(sources[3], GenericSourceRequest)
    assert sources[3].kind == "filenet"


def test_scalar_value_preserves_python_scalar_kinds():
    """Open bags stay scalar-only: string|int|float|bool, never nested JSON."""
    s = docling_serve_types_pb2.ScalarValue(string_value="eng")
    i = docling_serve_types_pb2.ScalarValue(int_value=7)
    d = docling_serve_types_pb2.ScalarValue(double_value=0.25)
    b = docling_serve_types_pb2.ScalarValue(bool_value=True)
    empty = docling_serve_types_pb2.ScalarValue()

    assert _scalar_value_to_python(s) == "eng"
    assert _scalar_value_to_python(i) == 7
    assert isinstance(_scalar_value_to_python(i), int)
    assert _scalar_value_to_python(d) == pytest.approx(0.25)
    assert _scalar_value_to_python(b) is True
    assert _scalar_value_to_python(empty) is None

    decoded = _scalar_map_to_dict(
        {
            "lang": s,
            "batch": i,
            "threshold": d,
            "enabled": b,
            "unset": empty,
        }
    )
    assert decoded == {
        "lang": "eng",
        "batch": 7,
        "threshold": pytest.approx(0.25),
        "enabled": True,
        "unset": None,
    }


def test_ocr_engine_proto_enum_maps_to_upstream_string():
    """Wire vocab is OcrEngine; upstream ConvertDocumentsOptions.ocr_engine is str."""
    cases = [
        (docling_serve_types_pb2.OCR_ENGINE_AUTO, "auto"),
        (docling_serve_types_pb2.OCR_ENGINE_EASYOCR, "easyocr"),
        (docling_serve_types_pb2.OCR_ENGINE_OCRMAC, "ocrmac"),
        (docling_serve_types_pb2.OCR_ENGINE_RAPIDOCR, "rapidocr"),
        (docling_serve_types_pb2.OCR_ENGINE_TESSEROCR, "tesserocr"),
        (docling_serve_types_pb2.OCR_ENGINE_TESSERACT, "tesseract"),
        (docling_serve_types_pb2.OCR_ENGINE_TESSERACT_CLI, "tesseract_cli"),
    ]
    for proto_val, expected in cases:
        assert _map_ocr_engine(proto_val) == expected

    assert _map_ocr_engine(docling_serve_types_pb2.OCR_ENGINE_UNSPECIFIED) is None
    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            ocr_engine=docling_serve_types_pb2.OCR_ENGINE_UNSPECIFIED
        )
    )
    assert mapped.ocr_engine != "unspecified"
    # Default pydantic value when unset / skipped
    assert isinstance(mapped.ocr_engine, str)


def test_ocr_engine_proto_covers_pydantic_enum_values():
    """Every OcrEngine enum member must be reachable from a proto tag."""
    from docling.datamodel.pipeline_options import OcrEngine as DoclingOcrEngine

    reachable: set[str] = set()
    for value in docling_serve_types_pb2.OcrEngine.DESCRIPTOR.values:
        if value.number == 0:
            continue
        mapped = _map_ocr_engine(value.number)
        if mapped is not None:
            reachable.add(mapped)
    missing = {member.value for member in DoclingOcrEngine} - reachable
    assert not missing, (
        f"OcrEngine values not reachable from any proto tag: {sorted(missing)}. "
        f"Add a proto tag in docling_serve_types.proto and a mapping entry."
    )


def test_picture_classification_labels_are_enums_not_strings():
    labels = _map_picture_classification_labels(
        [
            docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_UNSPECIFIED,
            docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_BAR_CHART,
            docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_TABLE,
            docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_QR_CODE,
            9999,  # unknown proto ordinal is skipped
        ]
    )
    assert labels == [
        PictureClassificationLabel.BAR_CHART,
        PictureClassificationLabel.TABLE,
        PictureClassificationLabel.QR_CODE,
    ]
    assert all(isinstance(x, PictureClassificationLabel) for x in labels)


def test_picture_description_local_classification_fields_typed():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        picture_description_local=docling_serve_types_pb2.PictureDescriptionLocal(
            repo_id="hf/pic",
            prompt="caption",
            generation_config=_scalar_map(max_new_tokens=64, do_sample=False),
            classification_allow=[
                docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_PHOTOGRAPH,
                docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_SCREENSHOT,
            ],
            classification_deny=[
                docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_LOGO,
            ],
            classification_min_confidence=0.7,
        )
    )
    mapped = to_convert_options(options)
    local = mapped.picture_description_local
    assert local is not None
    assert local.repo_id == "hf/pic"
    assert local.generation_config == {"max_new_tokens": 64, "do_sample": False}
    assert local.classification_allow == [
        PictureClassificationLabel.PHOTOGRAPH,
        PictureClassificationLabel.SCREENSHOT,
    ]
    assert local.classification_deny == [PictureClassificationLabel.LOGO]
    assert local.classification_min_confidence == pytest.approx(0.7)


def test_picture_description_api_params_stay_scalar_dict():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        picture_description_api=docling_serve_types_pb2.PictureDescriptionApi(
            url="https://vlm.example/v1",
            headers={"Authorization": "Bearer x"},
            params=_scalar_map(model="gpt", temperature=0.2, n=1, stream=False),
            classification_allow=[
                docling_serve_types_pb2.PICTURE_CLASSIFICATION_LABEL_TABLE,
            ],
        )
    )
    mapped = to_convert_options(options)
    api = mapped.picture_description_api
    assert api is not None
    assert api.params == {
        "model": "gpt",
        "temperature": pytest.approx(0.2),
        "n": 1,
        "stream": False,
    }
    assert api.classification_allow == [PictureClassificationLabel.TABLE]


def test_vlm_pipeline_model_api_typed_message_not_string():
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        vlm_pipeline_model_api=docling_serve_types_pb2.VlmModelApi(
            url="https://api.example/v1/chat",
            headers={"x-key": "k"},
            params=_scalar_map(model="granite", max_tokens=128),
            timeout=12.5,
            concurrency=3,
            prompt="convert",
            scale=2.0,
            response_format=docling_serve_types_pb2.RESPONSE_FORMAT_DOCTAGS,
            temperature=0.1,
        )
    )
    mapped = to_convert_options(options)
    api = mapped.vlm_pipeline_model_api
    assert api is not None
    assert str(api.url).startswith("https://api.example/v1/chat")
    assert api.headers == {"x-key": "k"}
    assert api.params == {"model": "granite", "max_tokens": 128}
    assert api.timeout == pytest.approx(12.5)
    assert api.concurrency == 3
    assert api.response_format == ResponseFormat.DOCTAGS
    assert api.temperature == pytest.approx(0.1)


def test_vlm_engine_type_vocab_covers_upstream():
    from docling.models.inference_engines.vlm.base import VlmEngineType

    cases = [
        (
            docling_serve_types_pb2.VLM_ENGINE_TYPE_TRANSFORMERS,
            VlmEngineType.TRANSFORMERS,
        ),
        (docling_serve_types_pb2.VLM_ENGINE_TYPE_MLX, VlmEngineType.MLX),
        (docling_serve_types_pb2.VLM_ENGINE_TYPE_VLLM, VlmEngineType.VLLM),
        (docling_serve_types_pb2.VLM_ENGINE_TYPE_API, VlmEngineType.API),
        (
            docling_serve_types_pb2.VLM_ENGINE_TYPE_API_OLLAMA,
            VlmEngineType.API_OLLAMA,
        ),
        (
            docling_serve_types_pb2.VLM_ENGINE_TYPE_AUTO_INLINE,
            VlmEngineType.AUTO_INLINE,
        ),
    ]
    for proto_val, expected in cases:
        assert _map_vlm_engine_type(proto_val) == expected
    assert (
        _map_vlm_engine_type(docling_serve_types_pb2.VLM_ENGINE_TYPE_UNSPECIFIED)
        is None
    )


def test_custom_config_scalar_maps_reject_nesting_by_construction():
    """Pure-dict custom configs only accept ScalarValue; types survive mapping."""
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        ocr_custom_config=_scalar_map(
            lang="eng",
            bitmap_area_threshold=0.05,
            force_full_page=True,
            conf=1,
        ),
        table_structure_custom_config=_scalar_map(
            mode="accurate", do_cell_matching=True
        ),
        layout_custom_config=_scalar_map(create_orphan_clusters=False),
        picture_classification_custom_config=_scalar_map(threshold=0.42),
        include_page_images=True,
    )
    mapped = to_convert_options(options)
    assert mapped.ocr_custom_config == {
        "lang": "eng",
        "bitmap_area_threshold": pytest.approx(0.05),
        "force_full_page": True,
        "conf": 1,
    }
    assert mapped.table_structure_custom_config == {
        "mode": "accurate",
        "do_cell_matching": True,
    }
    assert mapped.layout_custom_config == {"create_orphan_clusters": False}
    assert mapped.picture_classification_custom_config == {
        "threshold": pytest.approx(0.42)
    }
    assert mapped.include_page_images is True


def test_table_structure_custom_config_scale_passes_through_typed():
    """Granite table scale stays a ScalarValue double, not a new message."""
    options = docling_serve_types_pb2.ConvertDocumentOptions(
        table_structure_custom_config=_scalar_map(scale=2.5, mode="accurate")
    )
    scale_value = options.table_structure_custom_config["scale"]
    assert scale_value.HasField("double_value")
    assert not scale_value.HasField("string_value")
    mapped = to_convert_options(options)
    assert mapped.table_structure_custom_config == {
        "scale": pytest.approx(2.5),
        "mode": "accurate",
    }
    assert isinstance(mapped.table_structure_custom_config["scale"], float)


def test_generic_source_attributes_are_scalar_map_not_json():
    sources = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                generic=docling_serve_types_pb2.GenericSource(
                    kind="filenet",
                    attributes=_scalar_map(
                        path="/docs",
                        page_limit=10,
                        recursive=True,
                        score=1.5,
                    ),
                )
            )
        ]
    )
    src = sources[0]
    dumped = src.model_dump(exclude_none=True)
    assert dumped["kind"] == "filenet"
    assert dumped["path"] == "/docs"
    assert dumped["page_limit"] == 10
    assert dumped["recursive"] is True
    assert dumped["score"] == pytest.approx(1.5)


def test_to_task_targets_cloud_connectors():
    azure = to_task_target(
        docling_serve_types_pb2.Target(
            azure_blob=docling_serve_types_pb2.AzureBlobTarget(
                account_name="acct",
                container="out",
                connection_string="UseDevelopmentStorage=true",
                blob_prefix="exports/",
                max_num_elements=50,
            )
        )
    )
    assert isinstance(azure, AzureBlobTarget)
    assert azure.blob_prefix == "exports/"
    assert azure.max_num_elements == 50

    gcs = to_task_target(
        docling_serve_types_pb2.Target(
            google_cloud_storage=docling_serve_types_pb2.GoogleCloudStorageTarget(
                bucket="out-bucket",
                key_prefix="k/",
                project="proj",
                max_num_elements=9,
            )
        )
    )
    assert isinstance(gcs, GoogleCloudStorageTarget)
    assert gcs.bucket == "out-bucket"
    assert gcs.max_num_elements == 9

    gdrive = to_task_target(
        docling_serve_types_pb2.Target(
            google_drive=docling_serve_types_pb2.GoogleDriveTarget(
                path_id="folder-1",
                refresh_token="rtok",
                credentials_path="/tmp/creds.json",
            )
        )
    )
    assert isinstance(gdrive, GoogleDriveTarget)
    assert gdrive.path_id == "folder-1"


def test_s3_source_and_target_max_num_elements():
    sources = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                s3=docling_serve_types_pb2.S3Source(
                    endpoint="s3.example.com",
                    access_key="ak",
                    secret_key="sk",
                    bucket="in",
                    key_prefix="pdfs/",
                    max_num_elements=3,
                )
            )
        ]
    )
    assert isinstance(sources[0], S3SourceRequest)
    assert sources[0].max_num_elements == 3

    target = to_task_target(
        docling_serve_types_pb2.Target(
            s3=docling_serve_types_pb2.S3Target(
                endpoint="s3.example.com",
                access_key="ak",
                secret_key="sk",
                bucket="out",
                key_prefix="done/",
                verify_ssl=True,
                max_num_elements=4,
            )
        )
    )
    assert isinstance(target, S3Target)
    assert target.max_num_elements == 4


def test_page_range_intspan_maps_to_tuple():
    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            page_range=docling_document_pb2.IntSpan(start=2, end=9)
        )
    )
    assert mapped.page_range == (2, 9)
    assert isinstance(mapped.page_range, tuple)


# ---------------------------------------------------------------------------
# Result union / typed response messages (ConfidenceScores, PublicFailureInfo,
# ArtifactRef, ErrorItem.category/page_no) and request-side additions
# (chunking_preset / chunking_options, callbacks).
# ---------------------------------------------------------------------------


def test_to_convert_options_chunking_preset_and_oneof():
    from docling_jobkit.datamodel.chunking import HierarchicalChunkerOptions

    preset = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            to_formats=[docling_serve_types_pb2.OUTPUT_FORMAT_CHUNKS],
            chunking_preset=docling_serve_types_pb2.CHUNKING_PRESET_GRANITE_EMBEDDING_278M,
        )
    )
    assert preset.chunking_preset == "granite_embedding_278m"
    assert preset.chunking_options is None

    hybrid = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            to_formats=[docling_serve_types_pb2.OUTPUT_FORMAT_CHUNKS],
            hybrid_chunking=docling_serve_types_pb2.HybridChunkerOptions(
                max_tokens=128, include_raw_text=True
            ),
        )
    )
    assert isinstance(hybrid.chunking_options, HybridChunkerOptions)
    assert hybrid.chunking_options.max_tokens == 128
    assert hybrid.chunking_preset is None

    hierarchical = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            hierarchical_chunking=docling_serve_types_pb2.HierarchicalChunkerOptions(
                use_markdown_tables=True
            ),
        )
    )
    assert isinstance(hierarchical.chunking_options, HierarchicalChunkerOptions)
    assert hierarchical.chunking_options.use_markdown_tables is True


def test_to_convert_options_preset_and_options_are_mutually_exclusive():
    with pytest.raises(ValueError, match="chunking_preset and chunking_options"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chunking_preset=docling_serve_types_pb2.CHUNKING_PRESET_GRANITE_EMBEDDING_278M,
                hybrid_chunking=docling_serve_types_pb2.HybridChunkerOptions(),
            )
        )


def test_to_callbacks_typed():
    from docling.datamodel.service.callbacks import CallbackSpec

    from docling_serve.grpc.mapping import to_callbacks

    [spec] = to_callbacks(
        [
            docling_serve_types_pb2.CallbackSpec(
                url="https://hooks.example.com/p",
                headers={"X-Token": "abc"},
                ca_cert="PEM",
            )
        ]
    )
    assert isinstance(spec, CallbackSpec)
    assert str(spec.url) == "https://hooks.example.com/p"
    assert spec.headers == {"X-Token": "abc"}
    assert spec.ca_cert == "PEM"
    assert to_callbacks([]) == []


def test_error_item_category_and_page_no():
    from docling.datamodel.base_models import ErrorItem
    from docling.datamodel.document import DoclingComponentType
    from docling.datamodel.service.responses import FailureCategory

    from docling_serve.grpc.mapping import _error_item_to_proto

    proto = _error_item_to_proto(
        ErrorItem(
            component_type=DoclingComponentType.DOCUMENT_BACKEND,
            module_name="pdf",
            error_message="corrupt xref",
            category=FailureCategory.BACKEND_FAILURE,
            page_no=7,
        )
    )
    assert proto.category == docling_serve_types_pb2.FAILURE_CATEGORY_BACKEND_FAILURE
    assert not proto.HasField("category_raw")
    assert proto.page_no == 7

    doc_scoped = _error_item_to_proto(
        ErrorItem(
            component_type=DoclingComponentType.DOCUMENT_BACKEND,
            module_name="pdf",
            error_message="unreadable",
        )
    )
    assert doc_scoped.category == docling_serve_types_pb2.FAILURE_CATEGORY_UNKNOWN
    assert not doc_scoped.HasField("page_no")


def test_confidence_scores_optional_fields_and_grades():
    from docling.datamodel.service.responses import ConfidenceScores, QualityGrade

    from docling_serve.grpc.mapping import confidence_to_proto

    proto = confidence_to_proto(
        ConfidenceScores(
            layout_score=0.5,
            mean_grade=QualityGrade.EXCELLENT,
            low_grade=QualityGrade.UNSPECIFIED,
        )
    )
    assert proto.layout_score == pytest.approx(0.5)
    for absent in ("parse_score", "table_score", "ocr_score", "mean_score"):
        assert not proto.HasField(absent), absent
    assert proto.mean_grade == docling_serve_types_pb2.QUALITY_GRADE_EXCELLENT
    assert proto.low_grade == docling_serve_types_pb2.QUALITY_GRADE_UNSPECIFIED
    assert not proto.HasField("mean_grade_raw")
    assert not proto.HasField("low_grade_raw")


def test_confidence_scores_pages_round_trip_both_directions():
    """docling 2.140 ConfidenceScores.pages -> map<int32, ConfidenceScores> = 11."""
    from docling.datamodel.service.responses import ConfidenceScores, QualityGrade

    from docling_serve.grpc.mapping import confidence_from_proto, confidence_to_proto

    scores = ConfidenceScores(
        parse_score=0.9,
        layout_score=0.8,
        mean_score=0.85,
        low_score=0.7,
        mean_grade=QualityGrade.GOOD,
        low_grade=QualityGrade.FAIR,
        pages={
            1: ConfidenceScores(
                layout_score=0.95,
                mean_grade=QualityGrade.EXCELLENT,
                low_grade=QualityGrade.GOOD,
            ),
            3: ConfidenceScores(
                ocr_score=0.4,
                low_score=0.4,
                mean_grade=QualityGrade.POOR,
                low_grade=QualityGrade.POOR,
            ),
        },
    )
    proto = confidence_to_proto(scores)
    assert sorted(proto.pages) == [1, 3]
    assert proto.pages[1].layout_score == pytest.approx(0.95)
    assert not proto.pages[1].HasField("ocr_score")
    assert proto.pages[1].mean_grade == docling_serve_types_pb2.QUALITY_GRADE_EXCELLENT
    assert proto.pages[3].ocr_score == pytest.approx(0.4)
    assert proto.pages[3].low_grade == docling_serve_types_pb2.QUALITY_GRADE_POOR
    assert len(proto.pages[3].pages) == 0

    wire = docling_serve_types_pb2.ConfidenceScores.FromString(
        proto.SerializeToString()
    )
    back = confidence_from_proto(wire)
    assert back == scores
    assert isinstance(back.pages[3].mean_grade, QualityGrade)


@pytest.mark.parametrize("pages", [None, {}])
def test_confidence_scores_without_pages_encode_an_empty_map(pages):
    """None and {} both mean no per-page scores; both decode to the {} default."""
    from docling.datamodel.service.responses import ConfidenceScores

    from docling_serve.grpc.mapping import confidence_from_proto, confidence_to_proto

    proto = confidence_to_proto(ConfidenceScores(mean_score=0.5, pages=pages))
    assert len(proto.pages) == 0
    assert confidence_from_proto(proto).pages == {}


def test_confidence_scores_from_scores_report_carries_pages():
    """ConfidenceScores.from_scores(ConfidenceReport) fills pages; the proto keeps them."""
    from docling.datamodel.base_models import ConfidenceReport, PageConfidenceScores
    from docling.datamodel.service.responses import ConfidenceScores

    from docling_serve.grpc.mapping import confidence_from_proto, confidence_to_proto

    report = ConfidenceReport()
    report.pages[2] = PageConfidenceScores(layout_score=0.6, parse_score=0.7)
    report.layout_score = 0.6
    report.parse_score = 0.7
    scores = ConfidenceScores.from_scores(report)
    assert set(scores.pages) == {2}
    proto = confidence_to_proto(scores)
    assert proto.pages[2].layout_score == pytest.approx(0.6)
    assert proto.pages[2].parse_score == pytest.approx(0.7)
    assert confidence_from_proto(proto) == scores


def test_confidence_scores_from_proto_rejects_unknown_grade_raw():
    from docling_serve.grpc.mapping import confidence_from_proto

    message = docling_serve_types_pb2.ConfidenceScores(mean_grade_raw="stellar")
    with pytest.raises(ValueError, match="mean_grade_raw='stellar'"):
        confidence_from_proto(message)


def test_profiling_item_maps_full_samples_alongside_totals():
    from datetime import datetime
    from types import SimpleNamespace

    from docling.datamodel.base_models import ConversionStatus
    from docling.datamodel.service.responses import DocumentResultItem
    from docling.utils.profiling import ProfilingItem, ProfilingScope

    from docling_serve.grpc.mapping import convert_result_to_proto

    timings = {
        "pipeline_total": ProfilingItem(
            scope=ProfilingScope.DOCUMENT,
            count=2,
            times=[0.1, 0.2],
            start_timestamps=[datetime(2026, 1, 1, tzinfo=UTC)],
        )
    }
    result = DocumentResultItem.model_construct(
        document=SimpleNamespace(
            filename="f.pdf",
            json_content=None,
            md_content=None,
            html_content=None,
            text_content=None,
            doctags_content=None,
            doclang_content=None,
        ),
        status=ConversionStatus.SUCCESS,
        errors=[],
        timings=timings,
        confidence=None,
    )
    proto = convert_result_to_proto(result, processing_time=0.3)
    assert proto.timings["pipeline_total"] == pytest.approx(0.3)
    item = proto.profiling["pipeline_total"]
    assert item.scope == docling_serve_types_pb2.PROFILING_SCOPE_DOCUMENT
    assert item.count == 2
    assert list(item.times) == pytest.approx([0.1, 0.2])
    assert item.start_timestamps == ["2026-01-01T00:00:00Z"]


def test_public_failure_unknown_vocab_falls_back_to_raw():
    from docling.datamodel.service.responses import PublicFailureInfo

    from docling_serve.grpc.mapping import public_failure_to_proto

    failure = PublicFailureInfo.model_construct(
        category="brand_new_category",
        message="m",
        retryable=False,
        phase="brand_new_phase",
        details={},
    )
    proto = public_failure_to_proto(failure)
    assert proto.category == docling_serve_types_pb2.FAILURE_CATEGORY_UNSPECIFIED
    assert proto.category_raw == "brand_new_category"
    assert proto.phase == docling_serve_types_pb2.FAILURE_PHASE_UNSPECIFIED
    assert proto.phase_raw == "brand_new_phase"


def test_artifact_ref_unknown_type_falls_back_to_raw():
    from docling.datamodel.service.responses import ArtifactRef

    from docling_serve.grpc.mapping import artifact_ref_to_proto

    ref = ArtifactRef.model_construct(
        artifact_type="hologram",
        mime_type="application/x-hologram",
        uri="https://example.com/h",
        url_expires_at=None,
    )
    proto = artifact_ref_to_proto(ref)
    assert proto.artifact_type == docling_serve_types_pb2.ARTIFACT_TYPE_UNSPECIFIED
    assert proto.artifact_type_raw == "hologram"
    assert not proto.HasField("url_expires_at")


def test_task_type_unknown_falls_back_to_raw():
    from docling_jobkit.datamodel.task import Task
    from docling_jobkit.datamodel.task_meta import TaskStatus

    from docling_serve.grpc.mapping import task_status_to_proto

    task = Task.model_construct(
        task_id="t",
        task_type="embed",
        task_status=TaskStatus.PENDING,
        sources=[],
        processing_meta=None,
        error_message=None,
        failure=None,
    )
    proto = task_status_to_proto(task, position=3)
    assert proto.task_type == docling_serve_types_pb2.TASK_TYPE_UNSPECIFIED
    assert proto.task_type_raw == "embed"
    assert proto.task_position == 3


def test_set_convert_result_rejects_chunk_payload():
    from docling_jobkit.datamodel.result import ChunkedDocumentResult, DoclingTaskResult

    from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_pb2
    from docling_serve.grpc.mapping import UnexpectedResultType, set_convert_result

    task_result = DoclingTaskResult(
        result=ChunkedDocumentResult(chunks=[], documents=[]),
        processing_time=0.1,
        num_converted=0,
        num_succeeded=0,
        num_failed=0,
    )
    with pytest.raises(UnexpectedResultType):
        set_convert_result(docling_serve_pb2.GetConvertResultResponse(), task_result)


def test_progress_update_processed_mirrors_meta_counters():
    from docling_jobkit.datamodel.task_meta import TaskProcessingMeta

    from docling_serve.grpc.mapping import progress_update_processed

    progress = progress_update_processed(
        TaskProcessingMeta(
            num_docs=5,
            num_processed=3,
            num_succeeded=1,
            num_partially_succeeded=1,
            num_failed=1,
        )
    )
    assert progress.WhichOneof("progress") == "update_processed"
    update = progress.update_processed
    assert (update.num_processed, update.num_succeeded) == (3, 1)
    assert (update.num_partially_succeeded, update.num_failed) == (1, 1)
    assert list(update.docs) == []


# --- Drift guards: every Pydantic vocabulary value has a proto tag -----------


def _assert_enum_covered(members, mapping, unspecified, label):
    from docling_serve.grpc.mapping import _enum_and_raw

    unmapped = [
        m for m in members if _enum_and_raw(m, mapping) == (unspecified, str(m))
    ]
    assert not unmapped, f"{label} values without proto tags: {unmapped}"


def test_failure_vocab_proto_covers_pydantic():
    from docling.datamodel.service.responses import FailureCategory, FailurePhase

    from docling_serve.grpc.mapping import (
        _FAILURE_CATEGORY_TO_PROTO,
        _FAILURE_PHASE_TO_PROTO,
    )

    _assert_enum_covered(
        [m.value for m in FailureCategory],
        _FAILURE_CATEGORY_TO_PROTO,
        docling_serve_types_pb2.FAILURE_CATEGORY_UNSPECIFIED,
        "FailureCategory",
    )
    _assert_enum_covered(
        [m.value for m in FailurePhase],
        _FAILURE_PHASE_TO_PROTO,
        docling_serve_types_pb2.FAILURE_PHASE_UNSPECIFIED,
        "FailurePhase",
    )


def test_quality_grade_and_task_type_proto_cover_pydantic():
    from docling.datamodel.service.responses import QualityGrade
    from docling_jobkit.datamodel.task_meta import TaskType

    from docling_serve.grpc.mapping import _QUALITY_GRADE_TO_PROTO, _TASK_TYPE_TO_PROTO

    missing_grades = [
        m.value for m in QualityGrade if m.value not in _QUALITY_GRADE_TO_PROTO
    ]
    assert not missing_grades, missing_grades
    missing_types = [m.value for m in TaskType if m.value not in _TASK_TYPE_TO_PROTO]
    assert not missing_types, missing_types


def test_artifact_type_proto_covers_pydantic_literal():
    from typing import get_args

    from docling.datamodel.service.responses import ArtifactRef

    from docling_serve.grpc.mapping import _ARTIFACT_TYPE_TO_PROTO

    literal_values = set(get_args(ArtifactRef.model_fields["artifact_type"].annotation))
    assert literal_values == set(_ARTIFACT_TYPE_TO_PROTO), literal_values ^ set(
        _ARTIFACT_TYPE_TO_PROTO
    )


def test_result_union_arms_cover_docling_task_result():
    """Every DoclingTaskResult.result member has an arm on the convert/chunk oneofs."""
    from typing import get_args

    from docling_jobkit.datamodel.result import DoclingTaskResult

    from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_pb2

    members = {
        m.__name__
        for m in get_args(DoclingTaskResult.model_fields["result"].annotation)
    }
    convert_arms = {
        f.message_type.name
        for f in docling_serve_pb2.GetConvertResultResponse.DESCRIPTOR.oneofs_by_name[
            "result"
        ].fields
    }
    chunk_arms = {
        f.message_type.name
        for f in docling_serve_pb2.GetChunkResultResponse.DESCRIPTOR.oneofs_by_name[
            "result"
        ].fields
    }
    # DocumentResultItem is carried inside ConvertDocumentResponse; the chunk
    # union is ChunkDocumentResponse. Task-scope failure is an arm on both.
    expected_convert = {
        "ConvertDocumentResponse",
        "ZipArchiveResult",
        "RemoteTargetResult",
        "PresignedArtifactResult",
        "TaskFailureResult",
    }
    assert convert_arms == expected_convert
    assert chunk_arms == {"ChunkDocumentResponse", "TaskFailureResult"}
    assert members == {
        "DocumentResultItem",
        "ZipArchiveResult",
        "RemoteTargetResult",
        "ChunkedDocumentResult",
        "PresignedArtifactResult",
        "ExtractionTaskResult",
    }, members
    # ExtractionTaskResult is the extract task's union arm. GetExtractResult
    # returns the REST ExtractDocumentResponse envelope.
    from docling_serve.grpc.gen.ai.docling.serve.v1 import (
        docling_serve_pb2,
        docling_serve_types_pb2,
    )

    assert (
        "ExtractionTaskResult"
        in docling_serve_types_pb2.DESCRIPTOR.message_types_by_name
    )
    extract_arms = {
        f.message_type.name
        for f in docling_serve_pb2.GetExtractResultResponse.DESCRIPTOR.oneofs_by_name[
            "result"
        ].fields
    }
    assert extract_arms == {
        "ExtractDocumentResponse",
        "RemoteTargetResult",
        "PresignedArtifactResult",
        "TaskFailureResult",
    }
    # Same arms on the sync response so unary/async are symmetric.
    sync_arms = {
        f.message_type.name
        for f in docling_serve_pb2.ConvertSourceResponse.DESCRIPTOR.oneofs_by_name[
            "result"
        ].fields
    }
    assert sync_arms == convert_arms


def test_progress_kinds_cover_callback_union():
    from typing import get_args

    from docling.datamodel.service.callbacks import ProgressCallbackRequest

    union = ProgressCallbackRequest.model_fields["progress"].annotation
    kinds = set()
    for member in get_args(union):
        inner = get_args(member)[0] if get_args(member) else member
        for m in get_args(inner) or (inner,):
            if hasattr(m, "model_fields") and "kind" in m.model_fields:
                kinds.add(get_args(m.model_fields["kind"].annotation)[0])
    arms = {
        f.name
        for f in docling_serve_types_pb2.TaskProgress.DESCRIPTOR.oneofs_by_name[
            "progress"
        ].fields
    }
    assert kinds, "could not introspect ProgressCallbackRequest.progress"
    assert kinds == arms, kinds ^ arms


def _chart_extraction_config(**overrides):
    config = docling_serve_types_pb2.ChartExtractionVlmEngineOptions(
        engine_options=docling_serve_types_pb2.BaseVlmEngineOptions(
            engine_type=docling_serve_types_pb2.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=_minimal_vlm_model_spec(
            name="granite-vision-v4", repo_id="ibm-granite/granite-vision-4.1-4b"
        ),
    )
    for name, value in overrides.items():
        setattr(config, name, value)
    return config


def test_chart_extraction_preset_and_custom_config_are_exclusive():
    preset = docling_serve_types_pb2.ConvertDocumentOptions(
        chart_extraction_preset=docling_serve_types_pb2.CHART_EXTRACTION_PRESET_GRANITE_VISION_V4
    )
    mapped = to_convert_options(preset)
    assert mapped.chart_extraction_preset == "granite_vision_v4"

    with pytest.raises(ValueError, match="empty"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chart_extraction_preset_raw=""
            )
        )

    with pytest.raises(ValueError, match="both chart_extraction_preset"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chart_extraction_preset=docling_serve_types_pb2.CHART_EXTRACTION_PRESET_GRANITE_VISION_V4,
                chart_extraction_custom_config=_chart_extraction_config(),
            )
        )


def test_chart_extraction_custom_config_round_trips_and_rejects_gaps():
    from docling.datamodel.chart_extraction_options import ChartExtractionOutputFormat
    from docling.models.inference_engines.vlm.base import VlmEngineType

    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            chart_extraction_custom_config=_chart_extraction_config(
                chart2csv=True,
                output_format=docling_serve_types_pb2.CHART_EXTRACTION_OUTPUT_FORMAT_GRANITE_VISION_CHARTS,
            )
        )
    )
    config = mapped.chart_extraction_custom_config
    assert config.model_spec.name == "granite-vision-v4"
    assert config.model_spec.default_repo_id == "ibm-granite/granite-vision-4.1-4b"
    assert config.engine_options.engine_type == VlmEngineType.TRANSFORMERS
    assert config.chart2csv is True
    assert config.output_format == ChartExtractionOutputFormat.GRANITE_VISION_CHARTS

    with pytest.raises(ValueError, match="engine_type is required"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chart_extraction_custom_config=docling_serve_types_pb2.ChartExtractionVlmEngineOptions(
                    model_spec=_minimal_vlm_model_spec()
                )
            )
        )

    bare = _chart_extraction_config()
    bare.model_spec.name = ""
    with pytest.raises(ValueError, match="model_spec"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chart_extraction_custom_config=bare
            )
        )

    with pytest.raises(ValueError, match="At least one of chart2csv"):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                chart_extraction_custom_config=_chart_extraction_config(
                    chart2csv=False, chart2summary=False, chart2code=False
                )
            )
        )


def test_chart_extraction_output_format_covers_pydantic():
    from docling.datamodel.chart_extraction_options import ChartExtractionOutputFormat

    pydantic_names = {member.name for member in ChartExtractionOutputFormat}
    proto_names = {
        name.removeprefix("CHART_EXTRACTION_OUTPUT_FORMAT_")
        for name, number in docling_serve_types_pb2.ChartExtractionOutputFormat.items()
        if number != 0
    }
    assert pydantic_names == proto_names


def test_s3_credentials_are_paired():
    paired = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                s3=docling_serve_types_pb2.S3Source(
                    endpoint="s3.example.com",
                    bucket="bucket",
                    verify_ssl=True,
                )
            )
        ]
    )
    assert paired[0].access_key is None
    assert paired[0].secret_key is None

    with pytest.raises(ValueError, match="provided together"):
        to_task_sources(
            [
                docling_serve_types_pb2.Source(
                    s3=docling_serve_types_pb2.S3Source(
                        endpoint="s3.example.com",
                        access_key="only-one",
                        bucket="bucket",
                    )
                )
            ]
        )

    with pytest.raises(ValueError, match="non-empty"):
        to_task_target(
            docling_serve_types_pb2.Target(
                s3=docling_serve_types_pb2.S3Target(
                    endpoint="s3.example.com",
                    access_key="",
                    secret_key="",
                    bucket="bucket",
                )
            )
        )


def test_caption_placement_reexports_markdown_and_rejects_unspecified():
    from types import SimpleNamespace

    from docling_core.types.doc.base import (
        BoundingBox,
        CaptionPlacement,
        CoordOrigin,
        Size,
    )
    from docling_core.types.doc.document import (
        DocItemLabel,
        DoclingDocument,
        ProvenanceItem,
    )

    from docling_serve.grpc.mapping import caption_placement_from_options

    doc = DoclingDocument(name="cap")
    doc.add_page(page_no=1, size=Size(width=100, height=200))
    caption = doc.add_text(
        label=DocItemLabel.CAPTION,
        text="THE CAPTION",
        prov=ProvenanceItem(
            page_no=1,
            bbox=BoundingBox(l=0, r=10, t=150, b=170, coord_origin=CoordOrigin.TOPLEFT),
            charspan=(0, 0),
        ),
    )
    doc.add_picture(
        caption=caption,
        prov=ProvenanceItem(
            page_no=1,
            bbox=BoundingBox(l=0, r=10, t=50, b=100, coord_origin=CoordOrigin.TOPLEFT),
            charspan=(0, 0),
        ),
    )
    payload = SimpleNamespace(
        json_content=doc,
        md_content="ENGINE MARKDOWN",
        html_content=None,
        text_content=None,
        doctags_content=None,
        doclang_content=None,
    )

    untouched = _build_exports(payload, {OutputFormat.MARKDOWN})
    assert untouched.md == "ENGINE MARKDOWN"

    laid_out = _build_exports(
        payload, {OutputFormat.MARKDOWN}, caption_placement=CaptionPlacement.LAYOUT
    )
    assert "<!-- image -->" in laid_out.md
    assert laid_out.md.index("<!-- image -->") < laid_out.md.index("THE CAPTION")

    standard = _build_exports(
        payload, {OutputFormat.MARKDOWN}, caption_placement=CaptionPlacement.STANDARD
    )
    assert standard.md.index("THE CAPTION") < standard.md.index("<!-- image -->")

    missing = SimpleNamespace(
        json_content=None,
        md_content="ENGINE MARKDOWN",
        html_content=None,
        text_content=None,
        doctags_content=None,
        doclang_content=None,
    )
    with pytest.raises(ValueError, match="json_content is missing"):
        _build_exports(
            missing, {OutputFormat.MARKDOWN}, caption_placement=CaptionPlacement.LAYOUT
        )

    with pytest.raises(ValueError, match="unspecified or unknown"):
        caption_placement_from_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                caption_placement=docling_serve_types_pb2.CAPTION_PLACEMENT_UNSPECIFIED
            )
        )
    assert (
        caption_placement_from_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                caption_placement=docling_serve_types_pb2.CAPTION_PLACEMENT_LAYOUT
            )
        )
        == CaptionPlacement.LAYOUT
    )


def test_iwork_numbers_maps_for_slim_2138():
    assert (
        _map_input_format(docling_serve_types_pb2.INPUT_FORMAT_IWORK_NUMBERS)
        == InputFormat.IWORK_NUMBERS
    )


def test_code_formula_expansion_and_repetition_round_trip():
    custom = _minimal_code_formula_custom(0.0)
    custom.expansion_factor = 0.05
    custom.stop_on_repetition = False
    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            code_formula_custom_config=custom
        )
    )
    config = mapped.code_formula_custom_config
    assert config.expansion_factor == 0.05
    assert config.stop_on_repetition is False


def test_code_formula_unset_fields_keep_pydantic_defaults():
    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            code_formula_custom_config=_minimal_code_formula_custom(0.0)
        )
    )
    config = mapped.code_formula_custom_config
    assert "expansion_factor" not in config.model_fields_set
    assert "stop_on_repetition" not in config.model_fields_set


def test_code_formula_negative_expansion_rejected():
    custom = _minimal_code_formula_custom(0.0)
    custom.expansion_factor = -0.1
    with pytest.raises(ValueError):
        to_convert_options(
            docling_serve_types_pb2.ConvertDocumentOptions(
                code_formula_custom_config=custom
            )
        )


def test_chart_extraction_chart2csv_output_format_maps():
    from docling.datamodel.chart_extraction_options import ChartExtractionOutputFormat

    mapped = to_convert_options(
        docling_serve_types_pb2.ConvertDocumentOptions(
            chart_extraction_custom_config=_chart_extraction_config(
                chart2csv=True,
                output_format=docling_serve_types_pb2.CHART_EXTRACTION_OUTPUT_FORMAT_GRANITE_VISION_CHART2CSV,
            )
        )
    )
    assert (
        mapped.chart_extraction_custom_config.output_format
        == ChartExtractionOutputFormat.GRANITE_VISION_CHART2CSV
    )


def test_s3_verify_ssl_unset_keeps_pydantic_default_true():
    sources = to_task_sources(
        [
            docling_serve_types_pb2.Source(
                s3=docling_serve_types_pb2.S3Source(
                    endpoint="s3.example.com",
                    access_key="ak",
                    secret_key="sk",
                    bucket="in",
                )
            )
        ]
    )
    assert sources[0].verify_ssl is True
    assert "verify_ssl" not in sources[0].model_fields_set
    assert "key_prefix" not in sources[0].model_fields_set

    target = to_task_target(
        docling_serve_types_pb2.Target(
            s3=docling_serve_types_pb2.S3Target(
                endpoint="s3.example.com",
                access_key="ak",
                secret_key="sk",
                bucket="out",
            )
        )
    )
    assert isinstance(target, S3Target)
    assert target.verify_ssl is True


def test_s3_verify_ssl_explicit_false_is_honoured():
    target = to_task_target(
        docling_serve_types_pb2.Target(
            s3=docling_serve_types_pb2.S3Target(
                endpoint="s3.example.com",
                access_key="ak",
                secret_key="sk",
                bucket="out",
                verify_ssl=False,
            )
        )
    )
    assert isinstance(target, S3Target)
    assert target.verify_ssl is False


def test_zip_filename_unset_stays_unset():
    from docling.datamodel.service.responses import ZipArchiveResult

    proto = zip_result_to_proto(ZipArchiveResult(content=b"PK\x03\x04"))
    assert proto.content == b"PK\x03\x04"
    assert not proto.HasField("filename")


def test_zip_filename_set_and_empty_string():
    from docling.datamodel.service.responses import ZipArchiveResult

    named = zip_result_to_proto(
        ZipArchiveResult(content=b"PK", filename="converted_docs.zip")
    )
    assert named.HasField("filename")
    assert named.filename == "converted_docs.zip"

    empty = zip_result_to_proto(ZipArchiveResult(content=b"PK", filename=""))
    assert empty.HasField("filename")
    assert empty.filename == ""


def test_zip_filename_explicit_none_stays_unset():
    from docling.datamodel.service.responses import ZipArchiveResult

    proto = zip_result_to_proto(ZipArchiveResult(content=b"PK", filename=None))
    assert not proto.HasField("filename")
