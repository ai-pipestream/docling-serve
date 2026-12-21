"""Typed extraction protobuf parity for docling 2.159.1.

Covers ExtractionVlmModelSpec.preparation, local_preprocessing,
supported_devices, transformers_model_type, and the REST
ExtractDocumentResponse envelope on GetExtractResult.
"""

from __future__ import annotations

import pytest

from docling.datamodel.accelerator_options import AcceleratorDevice
from docling.datamodel.extraction import DocumentScope, ExtractionItem, ExtractionSpec
from docling.datamodel.extraction_options import ExtractionVlmModelSpec
from docling.datamodel.pipeline_options_vlm_model import TransformersModelType
from docling.datamodel.service.options import ExtractDocumentsOptions
from docling.datamodel.service.requests import ExtractSourcesRequest, HttpSourceRequest
from docling.datamodel.service.responses import (
    ExtractDocumentResponse,
    ExtractionDocumentResult,
)

from docling_serve.grpc import extraction_mapping as em
from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2 as pb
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
