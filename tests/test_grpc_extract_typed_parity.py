"""Typed extraction protobuf parity for docling 2.159.1.

Covers ExtractionVlmModelSpec.preparation, local_preprocessing,
supported_devices, transformers_model_type, and the REST
ExtractDocumentResponse envelope on GetExtractResult.
"""

from __future__ import annotations

import logging
import sys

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

from docling_serve.grpc import extraction_mapping as em, schema_validator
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


_EXTRACTION_MESSAGES = {
    "ExtractDocumentRequest",
    "ExtractionSpec",
    "ExtractDocumentsOptions",
    "ExtractionVlmOptions",
    "ExtractionVlmModelSpec",
    "BaseVlmEngineOptions",
    "ExtractionTaskResult",
    "ExtractDocumentResponse",
    "ExtractionDocumentResult",
    "ExtractionItem",
    "VlmInferenceMetadata",
    "DocumentScope",
    "PageScope",
}


def test_schema_validator_registers_extraction_models(monkeypatch, caplog):
    compared = set()
    compare_fields = schema_validator._compare_fields

    def record(pydantic_fields, proto_fields, context):
        compared.add(context.removesuffix("."))
        return compare_fields(pydantic_fields, proto_fields, context=context)

    monkeypatch.setattr(schema_validator, "_compare_fields", record)
    with caplog.at_level(logging.WARNING, logger=schema_validator.__name__):
        validate_serve_types_schema()
    assert _EXTRACTION_MESSAGES - compared == set()
    assert caplog.text == ""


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
    with pytest.raises(
        ValueError, match=r"api_overrides\[api\]\.params: option \d+ \(list\)"
    ):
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
    with pytest.raises(ValueError, match=r"option 1 .*has no ScalarValue form"):
        em.extraction_vlm_model_spec_to_proto(_base_spec(**overrides(value)))


@pytest.mark.parametrize(
    "overrides",
    [
        {"extra_generation_config": {"SECRET_NAME_999": [1]}},
        {
            "engine_overrides": {
                "transformers": {"extra_config": {"SECRET_NAME_999": [1]}}
            }
        },
        {"api_overrides": {"api": {"params": {"SECRET_NAME_999": [1]}}}},
    ],
)
def test_scalar_map_errors_do_not_name_the_option(overrides):
    # A free-form option map can hold a credential on either side of the colon.
    with pytest.raises(ValueError) as caught:
        em.extraction_vlm_model_spec_to_proto(_base_spec(**overrides))
    assert "SECRET_NAME_999" not in f"{caught.value!s} {caught.value!r}"
    assert caught.value.__cause__ is None and caught.value.__context__ is None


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


@pytest.mark.parametrize(
    "engines", [{VlmEngineType.API}, {VlmEngineType.MLX, VlmEngineType.VLLM}]
)
def test_model_spec_without_the_transformers_engine_round_trips(engines):
    spec = _base_spec(supported_engines=engines)
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


@pytest.mark.parametrize(
    "field", ["transformers_model_type", "preparation", "local_preprocessing"]
)
def test_explicit_unspecified_model_spec_enum_is_rejected(field: str):
    proto = em.extraction_vlm_model_spec_to_proto(_base_spec())
    setattr(proto, field, 0)
    proto = _wire(proto)
    assert proto.HasField(field)
    with pytest.raises(ValueError, match=field):
        em.extraction_vlm_model_spec_from_proto(proto)


def test_unspecified_supported_device_is_rejected():
    proto = em.extraction_vlm_model_spec_to_proto(_base_spec())
    proto.supported_devices.append(pb.ACCELERATOR_DEVICE_UNSPECIFIED)
    with pytest.raises(ValueError, match="supported_devices"):
        em.extraction_vlm_model_spec_from_proto(_wire(proto))


@pytest.mark.parametrize("revision", ["", "main", "v1"])
def test_revision_round_trips(revision: str):
    spec = _base_spec(revision=revision)
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


def test_empty_supported_engines_is_rejected():
    # An empty repeated field reads back as None: every engine supported.
    with pytest.raises(ValueError, match="supported_engines"):
        em.extraction_vlm_model_spec_to_proto(_base_spec(supported_engines=set()))


_SECRET = "SECRET_TOKEN_999"
_VALID_SPEC = {
    "name": "n",
    "default_repo_id": "r",
    "prompt": "p",
    "response_format": "markdown",
}


@pytest.mark.parametrize(
    ("custom", "field"),
    [
        (
            {
                "engine_options": {"headers": {"A": _SECRET}},
                "model_spec": _VALID_SPEC,
            },
            "engine_options",
        ),
        (
            {
                "engine_options": {
                    "engine_type": "api",
                    "url": f"http://user:{_SECRET}@bad host/v1",
                },
                "model_spec": _VALID_SPEC,
            },
            "engine_options",
        ),
        (
            {
                "engine_options": {"engine_type": "transformers"},
                "model_spec": {
                    **_VALID_SPEC,
                    "engine_overrides": {_SECRET: {"repo_id": "x"}},
                },
            },
            "model_spec.engine_overrides",
        ),
    ],
)
def test_invalid_custom_config_dict_error_hides_values(custom, field: str):
    options = ExtractDocumentsOptions(extraction_custom_config=custom)
    assert isinstance(options.extraction_custom_config, dict)
    with pytest.raises(ValueError, match=field) as exc_info:
        em.extract_options_to_proto(options)
    _assert_hides(exc_info.value, _SECRET)


def test_custom_config_dict_that_breaks_validation_hides_values():
    # The unhashable list makes the upstream validator raise TypeError.
    custom = {"engine_options": {"engine_type": [_SECRET]}, "model_spec": _VALID_SPEC}
    with pytest.raises(ValueError, match="extraction_custom_config") as exc_info:
        em.extraction_vlm_options_to_proto(custom)
    _assert_hides(exc_info.value, _SECRET)


@pytest.mark.parametrize(
    ("overrides", "hidden"),
    [
        ({"prompt": f"{_SECRET}\ud800"}, _SECRET),
        ({"max_new_tokens": 98765432109}, "98765432109"),
        ({"extra_processor_kwargs": {"k": 2**70}}, str(2**70)),
        ({"extra_chat_template_kwargs": {"k": {_SECRET: object()}}}, _SECRET),
        ({"extra_generation_config": {"k": [_SECRET]}}, _SECRET),
        ({"extra_generation_config": {"k": f"{_SECRET}\ud800"}}, _SECRET),
    ],
)
def test_unencodable_model_spec_error_hides_values(overrides, hidden: str):
    spec = _base_spec(**overrides)
    options = ExtractionVlmOptions(
        model_spec=spec, engine_options=TransformersVlmEngineOptions()
    )
    for encode in (
        lambda: em.extraction_vlm_model_spec_to_proto(spec),
        lambda: em.extraction_vlm_options_to_proto(options),
        lambda: em.extract_options_to_proto(
            ExtractDocumentsOptions(extraction_custom_config=options)
        ),
    ):
        with pytest.raises(ValueError) as exc_info:
            encode()
        _assert_hides(exc_info.value, hidden)


def test_unencodable_max_size_error_hides_value():
    options = ExtractionVlmOptions(
        model_spec=_base_spec(),
        engine_options=TransformersVlmEngineOptions(),
        max_size=98765432109,
    )
    with pytest.raises(ValueError) as exc_info:
        em.extraction_vlm_options_to_proto(options)
    _assert_hides(exc_info.value, "98765432109")


def _assert_hides(error: BaseException, secret: str) -> None:
    pending, seen = [error], []
    while pending:
        current = pending.pop()
        if current is None or current in seen:
            continue
        seen.append(current)
        assert secret not in str(current)
        assert secret not in repr(current)
        pending += [current.__cause__, current.__context__]


@pytest.mark.parametrize(
    "page_range", [(1, sys.maxsize), (2, sys.maxsize), (2, 5), (3, 3)]
)
def test_page_range_round_trips(page_range):
    options = ExtractDocumentsOptions(page_range=page_range)
    proto = _wire(em.extract_options_to_proto(options))
    assert em.extract_options_from_proto(proto) == options


@pytest.mark.parametrize("page_range", [(1, 2**31), (2**31, sys.maxsize)])
def test_page_range_outside_int32_is_rejected(page_range):
    with pytest.raises(ValueError, match="page_range"):
        em.extract_options_to_proto(ExtractDocumentsOptions(page_range=page_range))


@pytest.mark.parametrize("dtype", ["float32", "float16", "bfloat16", "float64"])
def test_engine_override_torch_dtype_uses_the_typed_enum(dtype: str):
    spec = _base_spec(engine_overrides={"transformers": {"torch_dtype": dtype}})
    proto = _wire(em.extraction_vlm_model_spec_to_proto(spec))
    config = proto.base.engine_overrides[0].config
    if dtype == "float64":
        assert config.torch_dtype_raw == dtype
        assert not config.HasField("torch_dtype")
    else:
        tag = pb.TorchDtype.Value(f"TORCH_DTYPE_{dtype.upper()}")
        assert config.torch_dtype == tag
        assert not config.HasField("torch_dtype_raw")
    assert em.extraction_vlm_model_spec_from_proto(proto) == spec


def test_empty_engine_override_torch_dtype_is_rejected():
    spec = _base_spec(engine_overrides={"transformers": {"torch_dtype": ""}})
    with pytest.raises(ValueError, match="torch_dtype"):
        em.extraction_vlm_model_spec_to_proto(spec)


def test_empty_extraction_preset_is_rejected():
    with pytest.raises(ValueError, match="extraction_preset"):
        em.extract_options_to_proto(ExtractDocumentsOptions(extraction_preset=""))
