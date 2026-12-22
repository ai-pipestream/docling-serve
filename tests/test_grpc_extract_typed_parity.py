"""Typed extraction protobuf parity for docling 2.159.1.

Covers ExtractionVlmModelSpec.preparation, local_preprocessing,
supported_devices, transformers_model_type, and the REST
ExtractDocumentResponse envelope on GetExtractResult.
"""

from __future__ import annotations

import pytest
from google.protobuf import descriptor_pb2

from docling.datamodel.accelerator_options import AcceleratorDevice
from docling.datamodel.extraction import DocumentScope, ExtractionItem, ExtractionSpec
from docling.datamodel.extraction_options import (
    GRANITE_VISION_4_1_SPEC,
    LIFT_SPEC,
    NUEXTRACT_2B_SPEC,
    NUEXTRACT_3_SPEC,
    ExtractionVlmModelSpec,
    ExtractionVlmOptions,
)
from docling.datamodel.pipeline_options_vlm_model import TransformersModelType
from docling.datamodel.service.options import ExtractDocumentsOptions
from docling.datamodel.service.requests import ExtractSourcesRequest, HttpSourceRequest
from docling.datamodel.service.responses import (
    ExtractDocumentResponse,
    ExtractionDocumentResult,
)
from docling.datamodel.vlm_engine_options import (
    ApiVlmEngineOptions,
    TransformersVlmEngineOptions,
)
from docling.models.inference_engines.vlm.base import VlmEngineType

from docling_serve.grpc import extraction_mapping as em
from docling_serve.grpc.gen.ai.docling.serve.v1 import (
    docling_serve_pb2 as service_pb,
    docling_serve_types_pb2 as pb,
)
from docling_serve.grpc.schema_validator import validate_serve_types_schema

pytestmark = pytest.mark.unit


def _wire(message):
    clone = type(message)()
    clone.ParseFromString(message.SerializeToString())
    return clone


def _base_spec(**overrides) -> ExtractionVlmModelSpec:
    data = {
        "name": "nuextract",
        "default_repo_id": "numind/NuExtract-3",
        "prompt": "extract",
        "response_format": "markdown",
    }
    data.update(overrides)
    return ExtractionVlmModelSpec(**data)


def test_schema_validator_registers_extraction_models():
    validate_serve_types_schema()


def test_extraction_vlm_model_spec_proto_fields_are_typed():
    fields = pb.ExtractionVlmModelSpec.DESCRIPTOR.fields_by_name
    assert fields["transformers_model_type"].enum_type.name == "TransformersModelType"
    assert fields["preparation"].enum_type.name == "ExtractionPreparation"
    assert (
        fields["local_preprocessing"].enum_type.name == "ExtractionLocalPreprocessing"
    )
    assert fields["supported_devices"].enum_type.name == "AcceleratorDevice"
    assert fields["supported_devices"].is_repeated


@pytest.mark.parametrize(
    ("value", "tag"),
    [
        ("nuextract", pb.EXTRACTION_PREPARATION_NUEXTRACT),
        ("generic_chat", pb.EXTRACTION_PREPARATION_GENERIC_CHAT),
    ],
)
def test_preparation_enum_round_trips(value: str, tag: int):
    spec = _base_spec(preparation=value)
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert proto.preparation == tag
    assert em.extraction_vlm_model_spec_from_proto(proto).preparation == value


@pytest.mark.parametrize(
    ("value", "tag"),
    [
        ("processor", pb.EXTRACTION_LOCAL_PREPROCESSING_PROCESSOR),
        ("tokenizer_qwen", pb.EXTRACTION_LOCAL_PREPROCESSING_TOKENIZER_QWEN),
    ],
)
def test_local_preprocessing_enum_round_trips(value: str, tag: int):
    spec = _base_spec(local_preprocessing=value)
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert proto.local_preprocessing == tag
    assert em.extraction_vlm_model_spec_from_proto(proto).local_preprocessing == value


@pytest.mark.parametrize("model_type", list(TransformersModelType))
def test_transformers_model_type_enum_round_trips(model_type: TransformersModelType):
    spec = _base_spec(transformers_model_type=model_type)
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert proto.transformers_model_type == pb.TransformersModelType.Value(
        f"TRANSFORMERS_MODEL_TYPE_{model_type.name}"
    )
    assert (
        em.extraction_vlm_model_spec_from_proto(proto).transformers_model_type
        is model_type
    )


@pytest.mark.parametrize("device", list(AcceleratorDevice))
def test_supported_devices_enum_round_trips(device: AcceleratorDevice):
    spec = _base_spec(supported_devices=[device])
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert list(proto.supported_devices) == [
        pb.AcceleratorDevice.Value(f"ACCELERATOR_DEVICE_{device.name}")
    ]
    assert em.extraction_vlm_model_spec_from_proto(proto).supported_devices == [device]


def test_omitted_extraction_model_spec_fields_keep_pydantic_defaults():
    proto = pb.ExtractionVlmOptions(
        engine_options=pb.BaseVlmEngineOptions(
            engine_type=pb.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=pb.ExtractionVlmModelSpec(
            base=pb.VlmModelSpec(
                name="nuextract",
                default_repo_id="numind/NuExtract-3",
                prompt="extract",
                response_format=pb.RESPONSE_FORMAT_MARKDOWN,
            )
        ),
    )
    mapped = em.extraction_vlm_options_from_proto(_wire(proto)).model_spec
    defaults = _base_spec()
    assert mapped.preparation == defaults.preparation == "nuextract"
    assert mapped.local_preprocessing == defaults.local_preprocessing == "processor"
    assert (
        mapped.transformers_model_type
        is defaults.transformers_model_type
        is TransformersModelType.AUTOMODEL_IMAGETEXTTOTEXT
    )
    assert mapped.supported_devices == defaults.supported_devices
    assert not proto.model_spec.HasField("preparation")
    assert not proto.model_spec.HasField("local_preprocessing")
    assert not proto.model_spec.HasField("transformers_model_type")
    assert list(proto.model_spec.supported_devices) == []


def test_extraction_vlm_model_spec_full_round_trip():
    spec = _base_spec(
        preparation="generic_chat",
        local_preprocessing="tokenizer_qwen",
        transformers_model_type=TransformersModelType.AUTOMODEL,
        supported_devices=[
            AcceleratorDevice.AUTO,
            AcceleratorDevice.CUDA,
            AcceleratorDevice.XPU,
        ],
        accepts_image=True,
        accepts_text=True,
        requires_output_schema=True,
        torch_dtype="bfloat16",
        max_input_tokens=2048,
        extra_processor_kwargs={"truncation": True, "max_length": 128},
        extra_chat_template_kwargs={"enable_thinking": False},
    )
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


def test_unknown_extraction_model_spec_enums_are_rejected():
    base = pb.ExtractionVlmModelSpec(
        base=pb.VlmModelSpec(
            name="nuextract",
            default_repo_id="numind/NuExtract-3",
            prompt="extract",
            response_format=pb.RESPONSE_FORMAT_MARKDOWN,
        )
    )
    wrapped = pb.ExtractionVlmOptions(
        engine_options=pb.BaseVlmEngineOptions(
            engine_type=pb.VLM_ENGINE_TYPE_TRANSFORMERS
        ),
        model_spec=base,
    )
    wrapped.model_spec.preparation = 99
    with pytest.raises(ValueError, match="preparation"):
        em.extraction_vlm_options_from_proto(wrapped)
    wrapped.model_spec.preparation = pb.EXTRACTION_PREPARATION_NUEXTRACT
    wrapped.model_spec.local_preprocessing = 99
    with pytest.raises(ValueError, match="local_preprocessing"):
        em.extraction_vlm_options_from_proto(wrapped)
    wrapped.model_spec.local_preprocessing = pb.EXTRACTION_LOCAL_PREPROCESSING_PROCESSOR
    wrapped.model_spec.transformers_model_type = 99
    with pytest.raises(ValueError, match="transformers_model_type"):
        em.extraction_vlm_options_from_proto(wrapped)
    wrapped.model_spec.transformers_model_type = (
        pb.TRANSFORMERS_MODEL_TYPE_AUTOMODEL_IMAGETEXTTOTEXT
    )
    wrapped.model_spec.supported_devices.append(99)
    with pytest.raises(ValueError, match="supported_devices"):
        em.extraction_vlm_options_from_proto(wrapped)


def test_extract_document_response_envelope_round_trips():
    response = ExtractDocumentResponse(
        num_converted=3,
        num_succeeded=1,
        num_partially_succeeded=1,
        num_failed=1,
        version="1.0.0",
        documents=[
            ExtractionDocumentResult(
                source_index=0,
                source_uri="https://example.com/a.pdf",
                filename="a.pdf",
                status="success",
                items=[ExtractionItem(scope=DocumentScope(), extracted_data={"t": 1})],
            )
        ],
        processing_time=2.5,
    )
    proto = _wire(em.extract_document_response_to_proto(response))
    assert proto.num_converted == 3
    assert proto.num_succeeded == 1
    assert proto.num_partially_succeeded == 1
    assert proto.num_failed == 1
    assert proto.version == "1.0.0"
    assert proto.processing_time == 2.5
    assert em.extract_document_response_from_proto(proto) == response


def test_extract_sources_request_round_trips_typed_custom_config():
    request = ExtractSourcesRequest(
        extraction_spec=ExtractionSpec(
            json_schema={"type": "object"}, instructions="Get the title"
        ),
        sources=[HttpSourceRequest(url="https://example.com/a.pdf")],
        options=ExtractDocumentsOptions(
            extraction_custom_config={
                "engine_options": {"engine_type": "transformers"},
                "model_spec": {
                    "name": "nuextract",
                    "default_repo_id": "numind/NuExtract-3",
                    "prompt": "extract",
                    "response_format": "markdown",
                    "preparation": "generic_chat",
                    "local_preprocessing": "tokenizer_qwen",
                    "transformers_model_type": "automodel-causallm",
                    "supported_devices": ["cuda", "cpu"],
                },
            }
        ),
    )
    proto = _wire(em.extract_sources_request_to_proto(request))
    spec = proto.options.extraction_custom_config.model_spec
    assert spec.preparation == pb.EXTRACTION_PREPARATION_GENERIC_CHAT
    assert spec.local_preprocessing == pb.EXTRACTION_LOCAL_PREPROCESSING_TOKENIZER_QWEN
    assert spec.transformers_model_type == pb.TRANSFORMERS_MODEL_TYPE_AUTOMODEL_CAUSALLM
    assert list(spec.supported_devices) == [
        pb.ACCELERATOR_DEVICE_CUDA,
        pb.ACCELERATOR_DEVICE_CPU,
    ]
    back = em.extract_sources_request_from_proto(proto)
    mapped = back.options.extraction_custom_config.model_spec
    assert mapped.preparation == "generic_chat"
    assert mapped.local_preprocessing == "tokenizer_qwen"
    assert mapped.transformers_model_type is TransformersModelType.AUTOMODEL_CAUSALLM
    assert mapped.supported_devices == [AcceleratorDevice.CUDA, AcceleratorDevice.CPU]


_SHIPPED_SPECS = {
    "lift": LIFT_SPEC,
    "nuextract_3": NUEXTRACT_3_SPEC,
    "nuextract_2b": NUEXTRACT_2B_SPEC,
    "granite_vision_4_1": GRANITE_VISION_4_1_SPEC,
}


def test_shipped_specs_cover_every_extraction_preset():
    assert set(_SHIPPED_SPECS) == set(ExtractionVlmOptions.list_preset_ids())


@pytest.mark.parametrize("preset", sorted(set(_SHIPPED_SPECS) - {"lift"}))
def test_shipped_extraction_spec_round_trips(preset: str):
    spec = _SHIPPED_SPECS[preset]
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


def test_lift_spec_list_values_are_rejected_not_flattened():
    # ScalarValue has no list arm, so eos_token_id=[...] and stop=[...] have no
    # wire form. Flattening would send the model an "eos_token_id.0" option.
    with pytest.raises(ValueError, match=r"api_overrides\[api\]\.params\['stop'\]"):
        em.extraction_vlm_model_spec_to_proto(LIFT_SPEC)
    scalar_only = LIFT_SPEC.model_copy(
        update={"api_overrides": {}, "extra_generation_config": {"eos_token_id": 1}}
    )
    proto = _wire(em.extraction_vlm_model_spec_to_proto(scalar_only))
    assert em.extraction_vlm_model_spec_from_proto(proto) == scalar_only


def test_scalar_maps_round_trip():
    values = {"i": 1, "f": 0.9, "b": True, "s": "x", "n": None, "a.b": 2}
    spec = _base_spec(
        extra_generation_config=values,
        engine_overrides={"transformers": {"extra_config": values}},
        api_overrides={"api": {"params": values, "timeout": 5.0, "concurrency": 2}},
    )
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


@pytest.mark.parametrize("value", [[1, 2], {"nested": 1}, 2**64])
@pytest.mark.parametrize(
    "overrides",
    [
        lambda v: {"extra_generation_config": {"k": v}},
        lambda v: {"engine_overrides": {"transformers": {"extra_config": {"k": v}}}},
        lambda v: {"api_overrides": {"api": {"params": {"k": v}}}},
    ],
)
def test_scalar_maps_reject_values_without_a_wire_form(overrides, value):
    with pytest.raises(ValueError, match=r"'k'.*has no ScalarValue form"):
        em.extraction_vlm_model_spec_to_proto(_base_spec(**overrides(value)))


def test_engine_options_the_proto_carries_round_trip():
    options = ExtractionVlmOptions(
        model_spec=_base_spec(),
        engine_options=TransformersVlmEngineOptions(trust_remote_code=True),
    )
    proto = _wire(em.extraction_vlm_options_to_proto(options))
    assert em.extraction_vlm_options_from_proto(proto) == options


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("device", AcceleratorDevice.CPU),
        ("load_in_8bit", False),
        ("llm_int8_threshold", 1.0),
        ("quantized", True),
        ("torch_dtype", "float32"),
        ("use_kv_cache", False),
    ],
)
def test_unmapped_transformers_engine_options_are_rejected(field: str, value):
    options = ExtractionVlmOptions(
        model_spec=_base_spec(),
        engine_options=TransformersVlmEngineOptions(**{field: value}),
    )
    with pytest.raises(ValueError, match=f"engine_options.*{field}"):
        em.extraction_vlm_options_to_proto(options)


def test_api_engine_options_are_rejected_without_leaking_headers():
    options = ExtractionVlmOptions(
        model_spec=_base_spec(),
        engine_options=ApiVlmEngineOptions(
            engine_type=VlmEngineType.API,
            url="http://model.example/v1",
            headers={"Authorization": "sensitive-value"},
        ),
    )
    with pytest.raises(ValueError, match=r"engine_options.*api") as exc_info:
        em.extraction_vlm_options_to_proto(options)
    assert "sensitive-value" not in str(exc_info.value)


def _reserved_tags(descriptor) -> set[int]:
    proto = descriptor_pb2.DescriptorProto()
    descriptor.CopyToProto(proto)
    return {tag for r in proto.reserved_range for tag in range(r.start, r.end)}


def _length_delimited(tag: int, payload: bytes) -> bytes:
    assert tag < 16
    assert len(payload) < 128
    return bytes([tag << 3 | 2, len(payload)]) + payload


def test_old_extract_result_bytes_are_not_read_as_the_new_envelope():
    # Before this change tag 1 of the oneof carried ExtractionTaskResult.
    old = pb.ExtractionTaskResult(
        documents=[pb.ExtractionDocumentResult(version="1.0.0", filename="a.pdf")]
    )
    message = service_pb.GetExtractResultResponse.FromString(
        _length_delimited(1, old.SerializeToString())
    )
    assert message.WhichOneof("result") is None
    assert 1 in _reserved_tags(service_pb.GetExtractResultResponse.DESCRIPTOR)


def test_old_transformers_model_type_string_is_not_read_as_the_enum():
    # Before this change tag 8 carried transformers_model_type as a string.
    message = pb.ExtractionVlmModelSpec.FromString(
        _length_delimited(8, b"automodel-causallm")
    )
    assert not message.HasField("transformers_model_type")
    assert 8 in _reserved_tags(pb.ExtractionVlmModelSpec.DESCRIPTOR)
