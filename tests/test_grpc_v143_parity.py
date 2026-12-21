"""gRPC typed parity for the serve v1.43.0 additions, with round trips.

asr_preset, InputFormat MEDIAWIKI, TaskType extract, ArtifactType extraction,
DocumentCompletedItem.model_usage, ExtractionTaskResult with JsonValue, and
CapabilitiesResponse.extraction. Each typed value goes through wire bytes.
"""

import pytest

from docling.datamodel.asr_presets import InlineAsrOptions
from docling.datamodel.base_models import ConversionStatus, ErrorItem, InputFormat
from docling.datamodel.extraction import (
    DocumentScope,
    ExtractionItem,
    PageScope,
    VlmInferenceMetadata,
    VlmStopReason,
)
from docling.datamodel.service.callbacks import DocumentCompletedItem, ModelUsageItem
from docling.datamodel.service.options import ConvertDocumentsOptions
from docling.datamodel.service.responses import (
    ExtractionDocumentResult,
    ExtractionTaskResult,
)
from docling.datamodel.service.tasks import TaskType

from docling_serve.grpc import extraction_mapping as em, mapping
from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2 as pb


def _wire(message):
    clone = type(message)()
    clone.ParseFromString(message.SerializeToString())
    return clone


# -------------------- asr_preset --------------------

ASR_IDS = ["default", *InlineAsrOptions.list_preset_ids()]


def test_every_upstream_asr_preset_id_has_an_enum_member():
    names = {n.removeprefix("ASR_PRESET_").lower() for n in pb.AsrPreset.keys()}
    missing = [i for i in ASR_IDS if i not in names]
    assert missing == [], f"add AsrPreset members for {missing}"


@pytest.mark.parametrize("preset_id", ASR_IDS)
def test_asr_preset_enum_maps_to_the_upstream_id(preset_id: str):
    proto = pb.ConvertDocumentOptions(
        asr_preset=pb.AsrPreset.Value(f"ASR_PRESET_{preset_id.upper()}")
    )
    options = mapping.to_convert_options(_wire(proto))
    assert isinstance(options, ConvertDocumentsOptions)
    assert options.asr_preset == preset_id


def test_asr_preset_raw_carries_an_unknown_id():
    proto = pb.ConvertDocumentOptions(asr_preset_raw="whisper_future")
    assert mapping.to_convert_options(_wire(proto)).asr_preset == "whisper_future"


def test_asr_preset_unset_keeps_none():
    assert mapping.to_convert_options(pb.ConvertDocumentOptions()).asr_preset is None


def test_asr_preset_enum_and_raw_must_agree():
    proto = pb.ConvertDocumentOptions(
        asr_preset=pb.ASR_PRESET_WHISPER_TINY, asr_preset_raw="whisper_base"
    )
    with pytest.raises(ValueError, match="disagree"):
        mapping.to_convert_options(proto)


# -------------------- enums --------------------


def test_mediawiki_input_format_round_trips():
    assert mapping._map_input_format(pb.INPUT_FORMAT_MEDIAWIKI) is InputFormat.MEDIAWIKI
    tag, raw = em._input_format_to_proto(InputFormat.MEDIAWIKI)
    assert (tag, raw) == (pb.INPUT_FORMAT_MEDIAWIKI, None)


def test_task_type_extract_and_extraction_artifact_map():
    assert mapping._TASK_TYPE_TO_PROTO[TaskType.EXTRACT.value] == pb.TASK_TYPE_EXTRACT
    assert mapping._ARTIFACT_TYPE_TO_PROTO["extraction"] == pb.ARTIFACT_TYPE_EXTRACTION


# -------------------- JsonValue --------------------

JSON_SAMPLE = {
    "null": None,
    "yes": True,
    "int": 3,
    "neg": -(2**63),
    "float": 3.0,
    "text": "x",
    "list": [1, 2.5, "a", None, [False], {"k": {"deep": []}}],
    "empty": {},
}


def test_json_object_round_trips_with_types():
    back = em.json_object_from_proto(_wire(em.json_object_to_proto(JSON_SAMPLE)))
    assert back == JSON_SAMPLE
    assert type(back["int"]) is int
    assert type(back["float"]) is float
    assert type(back["yes"]) is bool


@pytest.mark.parametrize("bad", [2**63, float("nan"), float("inf")])
def test_json_value_rejects_values_outside_the_wire_types(bad):
    with pytest.raises(ValueError):
        em.json_value_to_proto(bad)


def test_json_value_without_kind_is_rejected():
    with pytest.raises(ValueError, match="no kind"):
        em.json_value_from_proto(pb.JsonValue())


# -------------------- model usage --------------------


def _completed(model_usage):
    return DocumentCompletedItem(
        source="a.pdf",
        status=ConversionStatus.SUCCESS,
        document_type=InputFormat.MEDIAWIKI,
        num_pages=2,
        processing_time=1.5,
        model_usage=model_usage,
    )


@pytest.mark.parametrize(
    "usage",
    [
        None,
        [],
        [
            ModelUsageItem(
                step="extraction",
                model="nuextract",
                num_predictions=3,
                num_failed_predictions=1,
                input_tokens=10,
                output_tokens=0,
            ),
            ModelUsageItem(step="future_step", num_predictions=0),
        ],
    ],
    ids=["none", "empty", "items"],
)
def test_document_completed_model_usage_round_trips(usage):
    item = _completed(usage)
    proto = _wire(em.document_completed_to_proto(item))
    assert proto.HasField("model_usage") == (usage is not None)
    back = em.document_completed_from_proto(proto)
    assert back == item
    if usage:
        assert proto.model_usage.items[0].step == pb.MODEL_USAGE_STEP_EXTRACTION
        assert not proto.model_usage.items[0].HasField("step_raw")
        assert proto.model_usage.items[1].step_raw == "future_step"
        assert proto.model_usage.items[0].HasField("output_tokens")
        assert not proto.model_usage.items[1].HasField("input_tokens")


# -------------------- extraction result --------------------


def _extraction_result() -> ExtractionTaskResult:
    return ExtractionTaskResult(
        documents=[
            ExtractionDocumentResult(
                source_index=0,
                source_uri="https://example.com/a.pdf",
                filename="a.pdf",
                status=ConversionStatus.PARTIAL_SUCCESS,
                errors=[
                    ErrorItem(
                        component_type="model", module_name="m", error_message="e"
                    )
                ],
                items=[
                    ExtractionItem(
                        scope=PageScope(page_no=2),
                        extracted_data=JSON_SAMPLE,
                        raw_text='{"a": 1}',
                        validation_status="passed",
                        inference_metadata=VlmInferenceMetadata(
                            generation_time=0.25,
                            num_tokens=7,
                            input_tokens=5,
                            output_tokens=2,
                            usage={"prompt_tokens": 5, "detail": {"x": 1.5}},
                            stop_reason=VlmStopReason.REPETITION,
                        ),
                    ),
                    ExtractionItem(scope=DocumentScope(), validation_status="not_run"),
                ],
            )
        ]
    )


def test_extraction_task_result_round_trips():
    result = _extraction_result()
    proto = _wire(em.extraction_task_result_to_proto(result))
    item = proto.documents[0].items[0]
    assert item.scope.page.page_no == 2
    assert item.validation_status == pb.EXTRACTION_VALIDATION_STATUS_PASSED
    assert item.inference_metadata.stop_reason == pb.VLM_STOP_REASON_REPETITION
    assert proto.documents[0].status == pb.CONVERSION_STATUS_PARTIAL_SUCCESS
    second = proto.documents[0].items[1]
    assert second.scope.WhichOneof("kind") == "document"
    assert not second.HasField("extracted_data")
    assert not second.HasField("inference_metadata")
    assert em.extraction_task_result_from_proto(proto) == result


def test_every_vlm_stop_reason_has_an_enum_member():
    for reason in VlmStopReason:
        meta = VlmInferenceMetadata(stop_reason=reason)
        proto = _wire(em.inference_metadata_to_proto(meta))
        assert not proto.HasField("stop_reason_raw")
        assert em.inference_metadata_from_proto(proto).stop_reason is reason


# -------------------- capabilities --------------------


def test_capabilities_extraction_is_present_only_when_set():
    from docling_serve.capabilities import (
        CapabilitiesResponse,
        ExtractionCapabilities,
        ExtractionInputCapabilities,
        FeatureCapabilities,
        LimitsCapabilities,
        PipelineCapabilities,
        PresetInfo,
        TargetCapabilities,
    )

    def caps(extraction):
        return CapabilitiesResponse(
            stages={},
            extraction=extraction,
            sources=["http"],
            targets=TargetCapabilities(allowed=["inbody"], default="inbody"),
            output_formats=["md"],
            image_export_modes=["embedded"],
            pipelines=PipelineCapabilities(allowed=["standard"], default="standard"),
            limits=LimitsCapabilities(
                max_document_timeout=1.0,
                max_images_scale=2.0,
                max_sources_per_request=1,
                max_callbacks_per_request=0,
            ),
            features=FeatureCapabilities(
                api_key_required=False,
                artifact_storage=False,
                callbacks=False,
                websocket=False,
            ),
        )

    assert not _wire(mapping.capabilities_to_proto(caps(None))).HasField("extraction")
    stage = ExtractionCapabilities(
        option="extraction_preset",
        custom_config_option="extraction_custom_config",
        default="default",
        presets=[
            PresetInfo(id="nuextract_2b", name="NuExtract 2B", source="docling"),
        ],
        input=ExtractionInputCapabilities(
            allow_native_template=True,
            allow_instructions=False,
            max_instructions_length=123,
            max_schema_size=4096,
            max_schema_keys=40,
            max_schema_depth=5,
            formats=["pdf", "image"],
        ),
    )
    proto = _wire(mapping.capabilities_to_proto(caps(stage)))
    assert proto.extraction.option == "extraction_preset"
    assert proto.extraction.custom_config_option == "extraction_custom_config"
    assert proto.extraction.default == "default"
    assert [p.id for p in proto.extraction.presets] == ["nuextract_2b"]
    assert proto.extraction.presets[0].source == pb.PRESET_SOURCE_DOCLING
    assert proto.extraction.input.allow_native_template is True
    assert proto.extraction.input.allow_instructions is False
    assert proto.extraction.input.max_instructions_length == 123
    assert proto.extraction.input.max_schema_size == 4096
    assert proto.extraction.input.max_schema_keys == 40
    assert proto.extraction.input.max_schema_depth == 5
    assert list(proto.extraction.input.formats) == [
        pb.INPUT_FORMAT_PDF,
        pb.INPUT_FORMAT_IMAGE,
    ]


# -------------------- serve #831 on the gRPC convert/chunk path --------------------


@pytest.mark.parametrize("allow", [False, True])
def test_grpc_validate_request_rejects_server_identity_target(allow: bool):
    from docling.datamodel.service.requests import HttpSourceRequest
    from docling.datamodel.service.targets import S3Target

    from docling_serve.grpc.policy_enforcement import validate_request
    from docling_serve.policy import build_service_policy
    from docling_serve.settings import DoclingServeSettings

    settings = DoclingServeSettings(allow_server_identity_for_tasks=allow)
    policy = build_service_policy(settings)
    source = HttpSourceRequest(url="https://example.com/a.pdf")
    bare = S3Target(endpoint="s3.example.com", bucket="server-artifacts")
    detail = validate_request([source], ConvertDocumentsOptions(), bare, policy)
    if allow:
        assert detail is None or "requires explicit credentials" not in detail
    else:
        assert detail is not None
        assert "target kind 's3' requires explicit credentials" in detail
    keyed = S3Target(
        endpoint="s3.example.com",
        bucket="server-artifacts",
        access_key="client-key",
        secret_key="client-secret",
    )
    keyed_detail = validate_request([source], ConvertDocumentsOptions(), keyed, policy)
    assert keyed_detail is None or "requires explicit credentials" not in keyed_detail
