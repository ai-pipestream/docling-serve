"""Protobuf and live grpc.aio tests for GetCapabilities (#506)."""

import sys
from contextlib import asynccontextmanager

import grpc
import pytest

from docling.datamodel.base_models import InputFormat, OutputFormat
from docling.datamodel.pipeline_options import ProcessingPipeline
from docling_core.types.doc import ImageRefMode

from docling_serve.capabilities import (
    CapabilitiesResponse,
    FeatureCapabilities,
    LimitsCapabilities,
    PipelineCapabilities,
    PresetInfo,
    StageCapabilities,
    TargetCapabilities,
)
from docling_serve.grpc import mapping
from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2,
    docling_serve_pb2_grpc,
    docling_serve_types_pb2,
)
from docling_serve.grpc.mapping import capabilities_to_proto
from docling_serve.grpc.server import DoclingServeGrpcService, PublicErrorInterceptor
from docling_serve.policy import build_service_policy
from docling_serve.settings import AsyncEngine, DoclingServeSettings
from tests.test_grpc_service_fake import FakeOrchestrator

pb = docling_serve_types_pb2
pytestmark = pytest.mark.unit


def _wire(message):
    again = type(message)()
    again.ParseFromString(message.SerializeToString())
    return again


@asynccontextmanager
async def _capabilities_server(
    settings: DoclingServeSettings,
    *,
    versions: dict[str, str] | None = None,
):
    server = grpc.aio.server(interceptors=[PublicErrorInterceptor()])
    service = DoclingServeGrpcService(
        orchestrator=FakeOrchestrator(),
        policy=build_service_policy(settings),
        settings=settings,
        versions=versions
        if versions is not None
        else {"docling-serve": "1.41.0", "docling": "2.156.0", "fastapi": "0.115.0"},
    )
    docling_serve_pb2_grpc.add_DoclingServeServiceServicer_to_server(service, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            yield docling_serve_pb2_grpc.DoclingServeServiceStub(channel)
    finally:
        await server.stop(0)


def test_capabilities_proto_field_numbers_and_presence():
    def number(msg, field):
        return msg.DESCRIPTOR.fields_by_name[field].number

    assert [f.name for f in pb.CapabilitiesResponse.DESCRIPTOR.fields] == [
        "versions",
        "stages",
        "sources",
        "targets",
        "output_formats",
        "image_export_modes",
        "pipelines",
        "limits",
        "features",
        "extraction",
    ]
    # serve v1.43 extraction capability, optional (absent when disabled).
    assert number(pb.CapabilitiesResponse, "extraction") == 10
    assert pb.CapabilitiesResponse.DESCRIPTOR.fields_by_name["extraction"].has_presence
    assert number(pb.ExtractionCapabilities, "option") == 1
    assert number(pb.ExtractionCapabilities, "custom_config_option") == 2
    assert pb.ExtractionCapabilities.DESCRIPTOR.fields_by_name[
        "custom_config_option"
    ].has_presence
    assert number(pb.ExtractionCapabilities, "default") == 3
    assert number(pb.ExtractionCapabilities, "presets") == 4
    assert number(pb.ExtractionCapabilities, "input") == 5
    assert number(pb.ExtractionInputCapabilities, "allow_native_template") == 1
    assert number(pb.ExtractionInputCapabilities, "allow_instructions") == 2
    assert number(pb.ExtractionInputCapabilities, "max_instructions_length") == 3
    assert number(pb.ExtractionInputCapabilities, "max_schema_size") == 4
    assert number(pb.ExtractionInputCapabilities, "max_schema_keys") == 5
    assert number(pb.ExtractionInputCapabilities, "max_schema_depth") == 6
    assert number(pb.ExtractionInputCapabilities, "formats") == 7
    assert number(pb.LimitsCapabilities, "max_document_timeout") == 1
    assert number(pb.LimitsCapabilities, "max_images_scale") == 2
    assert number(pb.LimitsCapabilities, "max_sources_per_request") == 3
    assert number(pb.LimitsCapabilities, "max_callbacks_per_request") == 4
    assert number(pb.LimitsCapabilities, "max_num_pages") == 5
    assert number(pb.LimitsCapabilities, "max_file_size") == 6
    assert pb.LimitsCapabilities.DESCRIPTOR.fields_by_name["max_num_pages"].has_presence
    assert pb.LimitsCapabilities.DESCRIPTOR.fields_by_name["max_file_size"].has_presence

    assert number(pb.FeatureCapabilities, "api_key_required") == 1
    assert number(pb.FeatureCapabilities, "artifact_storage") == 2
    assert number(pb.FeatureCapabilities, "callbacks") == 3
    assert number(pb.FeatureCapabilities, "websocket") == 4

    assert pb.PRESET_SOURCE_DEFAULT == 1
    assert pb.PRESET_SOURCE_DOCLING == 2
    assert pb.PRESET_SOURCE_CUSTOM == 3


@pytest.mark.asyncio
async def test_get_capabilities_callbacks_disabled_and_cap_forwarded():
    settings = DoclingServeSettings(
        enable_callbacks=False,
        max_callbacks_per_request=2,
        api_key="top-secret-key",
    )
    async with _capabilities_server(settings) as stub:
        resp = await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
    caps = _wire(resp).capabilities
    assert caps.features.callbacks is False
    assert caps.features.api_key_required is True
    assert caps.limits.max_callbacks_per_request == 2
    # API key and private preset details never appear in capabilities.
    assert "top-secret-key" not in str(caps)


@pytest.mark.asyncio
async def test_get_capabilities_zero_callbacks_preserved():
    settings = DoclingServeSettings(
        enable_callbacks=True,
        max_callbacks_per_request=0,
    )
    async with _capabilities_server(settings) as stub:
        resp = await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
    caps = _wire(resp).capabilities
    assert caps.features.callbacks is True
    assert caps.limits.max_callbacks_per_request == 0


@pytest.mark.asyncio
async def test_get_capabilities_optional_page_and_file_caps_distinguish_none_and_zero():
    uncapped = DoclingServeSettings(
        max_num_pages=sys.maxsize,
        max_file_size=sys.maxsize,
    )
    async with _capabilities_server(uncapped) as stub:
        caps = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities
    assert not caps.limits.HasField("max_num_pages")
    assert not caps.limits.HasField("max_file_size")

    zero_capped = DoclingServeSettings(max_num_pages=0, max_file_size=0)
    async with _capabilities_server(zero_capped) as stub:
        caps_zero = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities
    assert caps_zero.limits.HasField("max_num_pages")
    assert caps_zero.limits.max_num_pages == 0
    assert caps_zero.limits.HasField("max_file_size")
    assert caps_zero.limits.max_file_size == 0

    bounded = DoclingServeSettings(max_num_pages=25, max_file_size=1_048_576)
    async with _capabilities_server(bounded) as stub:
        caps_bounded = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities
    assert caps_bounded.limits.max_num_pages == 25
    assert caps_bounded.limits.max_file_size == 1_048_576


@pytest.mark.asyncio
async def test_get_capabilities_versions_pipelines_stages_and_presets_typed():
    settings = DoclingServeSettings(
        show_version_info=True,
        allow_custom_vlm_config=False,
        allow_custom_ocr_config=True,
        custom_vlm_presets={"custom_vlm": {"repo_id": "private/secret-model"}},
        allowed_pipelines=[ProcessingPipeline.STANDARD, ProcessingPipeline.VLM],
        default_pipeline=ProcessingPipeline.VLM,
        allowed_image_export_modes=[ImageRefMode.EMBEDDED, ImageRefMode.PLACEHOLDER],
    )
    async with _capabilities_server(settings) as stub:
        caps = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities

    assert dict(caps.versions) == {"docling-serve": "1.41.0", "docling": "2.156.0"}
    assert "fastapi" not in caps.versions
    assert list(caps.pipelines.allowed) == [
        pb.PROCESSING_PIPELINE_STANDARD,
        pb.PROCESSING_PIPELINE_VLM,
    ]
    assert caps.pipelines.default == pb.PROCESSING_PIPELINE_VLM
    assert pb.OUTPUT_FORMAT_MARKDOWN in caps.output_formats
    assert set(caps.image_export_modes) == {
        pb.IMAGE_REF_MODE_EMBEDDED,
        pb.IMAGE_REF_MODE_PLACEHOLDER,
    }

    ocr_stage = caps.stages["ocr"]
    assert ocr_stage.option == "ocr_preset"
    assert ocr_stage.HasField("custom_config_option")
    assert ocr_stage.custom_config_option == "ocr_custom_config"

    vlm_stage = caps.stages["vlm_pipeline"]
    assert not vlm_stage.HasField("custom_config_option")
    assert vlm_stage.default == "granite_docling_v2_500m"
    presets_by_id = {p.id: p for p in vlm_stage.presets}
    assert presets_by_id["default"].source == pb.PRESET_SOURCE_DEFAULT
    assert presets_by_id["default"].name == "Server default (granite_docling_v2_500m)"
    assert presets_by_id["granite_docling_v2_500m"].source == pb.PRESET_SOURCE_DOCLING
    assert presets_by_id["custom_vlm"].source == pb.PRESET_SOURCE_CUSTOM
    assert presets_by_id["custom_vlm"].name == "custom_vlm"
    assert not presets_by_id["custom_vlm"].HasField("description")
    assert "private/secret-model" not in str(caps)
    assert "secret-tok" not in str(caps)


@pytest.mark.asyncio
async def test_get_capabilities_hidden_versions_and_disabled_endpoint():
    hidden = DoclingServeSettings(show_version_info=False)
    async with _capabilities_server(hidden) as stub:
        caps = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities
    assert len(caps.versions) == 0

    disabled = DoclingServeSettings(enable_capabilities_endpoint=False)
    async with _capabilities_server(disabled) as stub:
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
    assert exc_info.value.code() == grpc.StatusCode.UNIMPLEMENTED


def test_capabilities_to_proto_preserves_optional_and_enum_round_trip():
    model = CapabilitiesResponse(
        versions=None,
        stages={
            "layout": StageCapabilities(
                option="layout_preset",
                custom_config_option=None,
                default="heron",
                presets=[
                    PresetInfo(
                        id="heron",
                        name="Heron",
                        description="Layout model",
                        source="docling",
                    )
                ],
            )
        },
        sources=["file", "http"],
        targets=TargetCapabilities(allowed=["inbody", "zip"], default="inbody"),
        output_formats=[OutputFormat.MARKDOWN.value, OutputFormat.DOCLANG.value],
        image_export_modes=[ImageRefMode.REFERENCED.value],
        pipelines=PipelineCapabilities(
            allowed=[ProcessingPipeline.STANDARD.value],
            default=ProcessingPipeline.STANDARD.value,
        ),
        limits=LimitsCapabilities(
            max_document_timeout=60.0,
            max_images_scale=2.0,
            max_sources_per_request=3,
            max_callbacks_per_request=5,
            max_num_pages=None,
            max_file_size=1024,
        ),
        features=FeatureCapabilities(
            api_key_required=False,
            artifact_storage=True,
            callbacks=True,
            websocket=False,
        ),
    )
    proto = _wire(capabilities_to_proto(model))
    assert len(proto.versions) == 0
    assert not proto.stages["layout"].HasField("custom_config_option")
    assert proto.stages["layout"].presets[0].description == "Layout model"
    assert proto.stages["layout"].presets[0].source == pb.PRESET_SOURCE_DOCLING
    assert list(proto.output_formats) == [
        pb.OUTPUT_FORMAT_MARKDOWN,
        pb.OUTPUT_FORMAT_DOCLANG,
    ]
    assert list(proto.image_export_modes) == [pb.IMAGE_REF_MODE_REFERENCED]
    assert not proto.limits.HasField("max_num_pages")
    assert proto.limits.HasField("max_file_size")
    assert proto.limits.max_file_size == 1024
    assert proto.features.websocket is False


def test_input_format_capabilities_map_covers_all_pydantic_values():
    for fmt in InputFormat:
        assert fmt.value in mapping._INPUT_FORMAT_VALUE_TO_PROTO
        assert mapping._INPUT_FORMAT_VALUE_TO_PROTO[fmt.value] != 0


@pytest.mark.asyncio
async def test_get_capabilities_ray_engine_reports_typed_extraction_input_policy():
    settings = DoclingServeSettings(
        eng_kind=AsyncEngine.RAY,
        eng_ray_redis_url="redis://127.0.0.1:6379/0",
        eng_ray_address="local",
        allow_extraction_native_template=True,
        allow_extraction_instructions=False,
        max_extraction_instructions_length=123,
        max_extraction_schema_size=4096,
        max_extraction_schema_keys=40,
        max_extraction_schema_depth=5,
        allowed_extraction_formats=[InputFormat.PDF, InputFormat.IMAGE],
    )
    async with _capabilities_server(settings) as stub:
        caps = _wire(
            await stub.GetCapabilities(docling_serve_pb2.GetCapabilitiesRequest())
        ).capabilities
    assert caps.HasField("extraction")
    assert caps.extraction.option == "extraction_preset"
    assert caps.extraction.input.allow_native_template is True
    assert caps.extraction.input.allow_instructions is False
    assert caps.extraction.input.max_instructions_length == 123
    assert caps.extraction.input.max_schema_size == 4096
    assert caps.extraction.input.max_schema_keys == 40
    assert caps.extraction.input.max_schema_depth == 5
    assert list(caps.extraction.input.formats) == [
        pb.INPUT_FORMAT_PDF,
        pb.INPUT_FORMAT_IMAGE,
    ]
