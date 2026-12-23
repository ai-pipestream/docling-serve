"""Typed protobuf mappers for the serve v1.43.0 additions.

Covers extraction results (ExtractionTaskResult and the recursive JsonValue),
model usage on DocumentCompletedItem, and extraction capabilities. Every value
keeps its type: JSON integers and floats stay distinct, optional fields keep
their presence, and closed vocabularies are enums with a *_raw companion only
for values this build does not know.
"""

from __future__ import annotations

import functools
import math
import sys
from typing import Optional, Union

from pydantic import ValidationError

from docling.datamodel.base_models import ConversionStatus, ErrorItem, InputFormat
from docling.datamodel.extraction import (
    DocumentScope,
    ExtractionItem,
    PageScope,
    VlmInferenceMetadata,
    VlmStopReason,
)
from docling.datamodel.service.callbacks import (
    DocumentCompletedItem,
    ModelUsageItem,
    ModelUsageStep,
)
from docling.datamodel.service.responses import (
    ExtractDocumentResponse,
    ExtractionDocumentResult,
    ExtractionTaskResult,
)
from docling.models.inference_engines.vlm.base import VlmEngineType

from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2 as pb

JsonScalar = Union[None, bool, int, float, str]
JsonData = Union[JsonScalar, list["JsonData"], dict[str, "JsonData"]]

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_INT32_MAX = 2**31 - 1


# -------------------- JsonValue --------------------


def json_value_to_proto(value: JsonData) -> pb.JsonValue:
    message = pb.JsonValue()
    if value is None:
        message.null_value = pb.JSON_NULL_VALUE
    elif isinstance(value, bool):
        message.bool_value = value
    elif isinstance(value, int):
        if not _INT64_MIN <= value <= _INT64_MAX:
            raise ValueError(f"JSON integer {value} is outside int64")
        message.int_value = value
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"JSON number {value} is not finite")
        message.double_value = value
    elif isinstance(value, str):
        message.string_value = value
    elif isinstance(value, list):
        message.array_value.values.extend(json_value_to_proto(v) for v in value)
    elif isinstance(value, dict):
        message.object_value.CopyFrom(json_object_to_proto(value))
    else:
        raise TypeError(f"{type(value).__name__} is not a JSON value")
    return message


def json_object_to_proto(value: dict[str, JsonData]) -> pb.JsonObject:
    message = pb.JsonObject()
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(f"JSON object key {key!r} is not a string")
        message.fields[key].CopyFrom(json_value_to_proto(item))
    return message


def json_value_from_proto(message: pb.JsonValue) -> JsonData:
    kind = message.WhichOneof("kind")
    if kind is None:
        raise ValueError("JsonValue has no kind set")
    if kind == "null_value":
        return None
    if kind == "bool_value":
        return message.bool_value
    if kind == "int_value":
        return message.int_value
    if kind == "double_value":
        return message.double_value
    if kind == "string_value":
        return message.string_value
    if kind == "array_value":
        return [json_value_from_proto(v) for v in message.array_value.values]
    return json_object_from_proto(message.object_value)


def json_object_from_proto(message: pb.JsonObject) -> dict[str, JsonData]:
    return {key: json_value_from_proto(v) for key, v in message.fields.items()}


# -------------------- shared enums --------------------

_CONVERSION_STATUS_TO_PROTO: dict[str, int] = {
    m.value: pb.ConversionStatus.Value(f"CONVERSION_STATUS_{m.name}")
    for m in ConversionStatus
}
_CONVERSION_STATUS_FROM_PROTO = {v: k for k, v in _CONVERSION_STATUS_TO_PROTO.items()}

_STOP_REASON_TO_PROTO: dict[str, int] = {
    m.value: pb.VlmStopReason.Value(f"VLM_STOP_REASON_{m.name}") for m in VlmStopReason
}
_STOP_REASON_FROM_PROTO = {v: k for k, v in _STOP_REASON_TO_PROTO.items()}

_VALIDATION_STATUS_TO_PROTO: dict[str, int] = {
    "not_requested": pb.EXTRACTION_VALIDATION_STATUS_NOT_REQUESTED,
    "not_run": pb.EXTRACTION_VALIDATION_STATUS_NOT_RUN,
    "passed": pb.EXTRACTION_VALIDATION_STATUS_PASSED,
    "failed": pb.EXTRACTION_VALIDATION_STATUS_FAILED,
}
_VALIDATION_STATUS_FROM_PROTO = {v: k for k, v in _VALIDATION_STATUS_TO_PROTO.items()}

_MODEL_USAGE_STEP_TO_PROTO: dict[str, int] = {
    m.value: pb.ModelUsageStep.Value(f"MODEL_USAGE_STEP_{m.name}")
    for m in ModelUsageStep
}
_MODEL_USAGE_STEP_FROM_PROTO = {v: k for k, v in _MODEL_USAGE_STEP_TO_PROTO.items()}


def _closed_from_proto(
    tag: int, raw: Optional[str], table: dict[int, str], field: str
) -> str:
    if tag != 0:
        value = table.get(tag)
        if value is None:
            raise ValueError(f"{field} tag {tag} is unknown")
        if raw is not None and raw != value:
            raise ValueError(f"{field} and {field}_raw disagree")
        return value
    if raw is None or raw == "":
        raise ValueError(f"{field} is unset and {field}_raw is absent")
    return raw


def _status_from_proto(message, field: str = "status") -> ConversionStatus:
    raw_field = f"{field}_raw"
    raw = getattr(message, raw_field) if message.HasField(raw_field) else None
    return ConversionStatus(
        _closed_from_proto(
            getattr(message, field), raw, _CONVERSION_STATUS_FROM_PROTO, field
        )
    )


def _input_format_to_proto(value: InputFormat) -> tuple[int, Optional[str]]:
    name = f"INPUT_FORMAT_{value.name}"
    if name in pb.InputFormat.keys():
        return pb.InputFormat.Value(name), None
    return pb.INPUT_FORMAT_UNSPECIFIED, value.value


def _input_format_from_proto(tag: int, raw: Optional[str]) -> InputFormat:
    if tag != 0:
        return InputFormat[pb.InputFormat.Name(tag).removeprefix("INPUT_FORMAT_")]
    if raw is None:
        raise ValueError("document_type is unset and document_type_raw is absent")
    return InputFormat(raw)


# -------------------- ErrorItem --------------------


def error_item_to_proto(error: ErrorItem) -> pb.ErrorItem:
    from docling_serve.grpc.mapping import _error_item_to_proto

    return _error_item_to_proto(error)


def error_item_from_proto(message: pb.ErrorItem) -> ErrorItem:
    from docling.datamodel.base_models import FailureCategory

    data: dict[str, object] = {
        "error_message": message.error_message,
        "module_name": message.module_name,
    }
    if message.HasField("component_type_raw"):
        data["component_type"] = message.component_type_raw
    else:
        data["component_type"] = (
            pb.DoclingComponentType.Name(message.component_type)
            .removeprefix("DOCLING_COMPONENT_TYPE_")
            .lower()
        )
    if message.HasField("category_raw"):
        data["category"] = message.category_raw
    elif message.category != 0:
        data["category"] = FailureCategory[
            pb.FailureCategory.Name(message.category).removeprefix("FAILURE_CATEGORY_")
        ]
    if message.HasField("page_no"):
        data["page_no"] = message.page_no
    return ErrorItem.model_validate(data)


# -------------------- model usage --------------------


def model_usage_item_to_proto(item: ModelUsageItem) -> pb.ModelUsageItem:
    message = pb.ModelUsageItem(
        num_predictions=item.num_predictions,
        num_failed_predictions=item.num_failed_predictions,
    )
    step = _MODEL_USAGE_STEP_TO_PROTO.get(item.step)
    if step is None:
        message.step_raw = item.step
    else:
        message.step = step
    if item.model is not None:
        message.model = item.model
    if item.input_tokens is not None:
        message.input_tokens = item.input_tokens
    if item.output_tokens is not None:
        message.output_tokens = item.output_tokens
    return message


def model_usage_item_from_proto(message: pb.ModelUsageItem) -> ModelUsageItem:
    raw = message.step_raw if message.HasField("step_raw") else None
    return ModelUsageItem(
        step=_closed_from_proto(
            message.step, raw, _MODEL_USAGE_STEP_FROM_PROTO, "step"
        ),
        model=message.model if message.HasField("model") else None,
        num_predictions=message.num_predictions,
        num_failed_predictions=message.num_failed_predictions,
        input_tokens=(
            message.input_tokens if message.HasField("input_tokens") else None
        ),
        output_tokens=(
            message.output_tokens if message.HasField("output_tokens") else None
        ),
    )


def document_completed_to_proto(
    item: DocumentCompletedItem,
) -> pb.DocumentCompletedItem:
    message = pb.DocumentCompletedItem(source=item.source)
    status = _CONVERSION_STATUS_TO_PROTO.get(item.status.value)
    if status is None:
        message.status_raw = item.status.value
    else:
        message.status = status
    if item.document_type is not None:
        tag, raw = _input_format_to_proto(item.document_type)
        message.document_type = tag
        if raw is not None:
            message.document_type_raw = raw
    for name in ("num_pages", "num_characters", "num_tables", "num_pictures"):
        value = getattr(item, name)
        if value is not None:
            setattr(message, name, value)
    if item.processing_time is not None:
        message.processing_time = item.processing_time
    if item.doc_hash is not None:
        message.doc_hash = item.doc_hash
    if item.error is not None:
        message.error = item.error
    if item.model_usage is not None:
        message.model_usage.SetInParent()
        message.model_usage.items.extend(
            model_usage_item_to_proto(u) for u in item.model_usage
        )
    return message


def document_completed_from_proto(
    message: pb.DocumentCompletedItem,
) -> DocumentCompletedItem:
    data: dict[str, object] = {
        "source": message.source,
        "status": _status_from_proto(message),
    }
    if message.HasField("document_type") or message.HasField("document_type_raw"):
        data["document_type"] = _input_format_from_proto(
            message.document_type,
            message.document_type_raw
            if message.HasField("document_type_raw")
            else None,
        )
    for name in (
        "num_pages",
        "num_characters",
        "num_tables",
        "num_pictures",
        "processing_time",
        "doc_hash",
        "error",
    ):
        if message.HasField(name):
            data[name] = getattr(message, name)
    if message.HasField("model_usage"):
        data["model_usage"] = [
            model_usage_item_from_proto(u) for u in message.model_usage.items
        ]
    return DocumentCompletedItem.model_validate(data)


# -------------------- extraction result --------------------


def _scope_to_proto(scope: Union[DocumentScope, PageScope]) -> pb.ExtractionScope:
    message = pb.ExtractionScope()
    if isinstance(scope, PageScope):
        message.page.page_no = scope.page_no
    elif isinstance(scope, DocumentScope):
        message.document.SetInParent()
    else:
        raise TypeError(f"unknown extraction scope {type(scope).__name__}")
    return message


def _scope_from_proto(message: pb.ExtractionScope) -> Union[DocumentScope, PageScope]:
    kind = message.WhichOneof("kind")
    if kind == "page":
        return PageScope(page_no=message.page.page_no)
    if kind == "document":
        return DocumentScope()
    raise ValueError("ExtractionScope has no kind set")


def inference_metadata_to_proto(
    meta: VlmInferenceMetadata,
) -> pb.VlmInferenceMetadata:
    message = pb.VlmInferenceMetadata(generation_time=meta.generation_time)
    for name in ("num_tokens", "input_tokens", "output_tokens"):
        value = getattr(meta, name)
        if value is not None:
            setattr(message, name, value)
    if meta.usage is not None:
        message.usage.CopyFrom(json_object_to_proto(meta.usage))
    reason = _STOP_REASON_TO_PROTO.get(meta.stop_reason.value)
    if reason is None:
        message.stop_reason_raw = meta.stop_reason.value
    else:
        message.stop_reason = reason
    return message


def inference_metadata_from_proto(
    message: pb.VlmInferenceMetadata,
) -> VlmInferenceMetadata:
    raw = message.stop_reason_raw if message.HasField("stop_reason_raw") else None
    if message.stop_reason == 0 and raw is None:
        stop_reason = VlmStopReason.UNSPECIFIED
    else:
        stop_reason = VlmStopReason(
            _closed_from_proto(
                message.stop_reason, raw, _STOP_REASON_FROM_PROTO, "stop_reason"
            )
        )
    data: dict[str, object] = {
        "generation_time": message.generation_time,
        "stop_reason": stop_reason,
    }
    for name in ("num_tokens", "input_tokens", "output_tokens"):
        if message.HasField(name):
            data[name] = getattr(message, name)
    if message.HasField("usage"):
        data["usage"] = json_object_from_proto(message.usage)
    return VlmInferenceMetadata.model_validate(data)


def extraction_item_to_proto(item: ExtractionItem) -> pb.ExtractionItem:
    message = pb.ExtractionItem(
        scope=_scope_to_proto(item.scope),
        errors=[error_item_to_proto(e) for e in item.errors],
    )
    if item.extracted_data is not None:
        message.extracted_data.CopyFrom(json_object_to_proto(item.extracted_data))
    if item.raw_text is not None:
        message.raw_text = item.raw_text
    status = _VALIDATION_STATUS_TO_PROTO.get(item.validation_status)
    if status is None:
        message.validation_status_raw = item.validation_status
    else:
        message.validation_status = status
    if item.inference_metadata is not None:
        message.inference_metadata.CopyFrom(
            inference_metadata_to_proto(item.inference_metadata)
        )
    return message


def extraction_item_from_proto(message: pb.ExtractionItem) -> ExtractionItem:
    raw = (
        message.validation_status_raw
        if message.HasField("validation_status_raw")
        else None
    )
    data: dict[str, object] = {
        "scope": _scope_from_proto(message.scope),
        "errors": [error_item_from_proto(e) for e in message.errors],
        "validation_status": _closed_from_proto(
            message.validation_status,
            raw,
            _VALIDATION_STATUS_FROM_PROTO,
            "validation_status",
        ),
    }
    if message.HasField("extracted_data"):
        data["extracted_data"] = json_object_from_proto(message.extracted_data)
    if message.HasField("raw_text"):
        data["raw_text"] = message.raw_text
    if message.HasField("inference_metadata"):
        data["inference_metadata"] = inference_metadata_from_proto(
            message.inference_metadata
        )
    return ExtractionItem.model_validate(data)


def extraction_document_to_proto(
    doc: ExtractionDocumentResult,
) -> pb.ExtractionDocumentResult:
    message = pb.ExtractionDocumentResult(
        version=doc.version,
        source_index=doc.source_index,
        source_uri=doc.source_uri,
        filename=doc.filename,
        errors=[error_item_to_proto(e) for e in doc.errors],
        items=[extraction_item_to_proto(i) for i in doc.items],
    )
    status = _CONVERSION_STATUS_TO_PROTO.get(doc.status.value)
    if status is None:
        message.status_raw = doc.status.value
    else:
        message.status = status
    return message


def extraction_document_from_proto(
    message: pb.ExtractionDocumentResult,
) -> ExtractionDocumentResult:
    return ExtractionDocumentResult(
        version=message.version,
        source_index=message.source_index,
        source_uri=message.source_uri,
        filename=message.filename,
        status=_status_from_proto(message),
        errors=[error_item_from_proto(e) for e in message.errors],
        items=[extraction_item_from_proto(i) for i in message.items],
    )


def extraction_task_result_to_proto(
    result: ExtractionTaskResult,
) -> pb.ExtractionTaskResult:
    return pb.ExtractionTaskResult(
        documents=[extraction_document_to_proto(d) for d in result.documents]
    )


def extraction_task_result_from_proto(
    message: pb.ExtractionTaskResult,
) -> ExtractionTaskResult:
    return ExtractionTaskResult(
        documents=[extraction_document_from_proto(d) for d in message.documents]
    )


def extract_document_response_to_proto(
    response: ExtractDocumentResponse,
) -> pb.ExtractDocumentResponse:
    return pb.ExtractDocumentResponse(
        num_converted=response.num_converted,
        num_succeeded=response.num_succeeded,
        num_partially_succeeded=response.num_partially_succeeded,
        num_failed=response.num_failed,
        version=response.version,
        documents=[extraction_document_to_proto(d) for d in response.documents],
        processing_time=response.processing_time,
    )


def extract_document_response_from_proto(
    message: pb.ExtractDocumentResponse,
) -> ExtractDocumentResponse:
    return ExtractDocumentResponse(
        num_converted=message.num_converted,
        num_succeeded=message.num_succeeded,
        num_partially_succeeded=message.num_partially_succeeded,
        num_failed=message.num_failed,
        version=message.version,
        documents=[extraction_document_from_proto(d) for d in message.documents],
        processing_time=message.processing_time,
    )


def extract_document_response_from_task_result(task_result) -> ExtractDocumentResponse:
    """Build the REST extract envelope from a finished DoclingTaskResult."""
    result = task_result.result
    if not isinstance(result, ExtractionTaskResult):
        raise TypeError(
            f"Extract task produced {type(result).__name__}; expected ExtractionTaskResult."
        )
    return ExtractDocumentResponse(
        documents=result.documents,
        processing_time=task_result.processing_time,
        num_converted=task_result.num_converted,
        num_succeeded=task_result.num_succeeded,
        num_partially_succeeded=task_result.num_partially_succeeded,
        num_failed=task_result.num_failed,
    )


# -------------------- extraction request (proto -> service model) --------------------

_OUTPUT_MODE_FROM = {
    pb.EXTRACTION_OUTPUT_MODE_PROMPT_ONLY: "prompt_only",
    pb.EXTRACTION_OUTPUT_MODE_SCHEMA_CONSTRAINED: "schema_constrained",
}
_CHANNEL_FROM = {
    pb.EXTRACTION_CHANNEL_SELECTION_AUTO: "auto",
    pb.EXTRACTION_CHANNEL_SELECTION_IMAGE: "image",
    pb.EXTRACTION_CHANNEL_SELECTION_TEXT: "text",
    pb.EXTRACTION_CHANNEL_SELECTION_IMAGE_AND_TEXT: "image_and_text",
}
_RAW_TEXT_FROM = {
    pb.EXTRACTION_RAW_TEXT_POLICY_ON_FAILURE: "on_failure",
    pb.EXTRACTION_RAW_TEXT_POLICY_ALWAYS: "always",
}
_EXTRACTION_PRESET_FROM = {
    pb.EXTRACTION_PRESET_LIFT: "lift",
    pb.EXTRACTION_PRESET_NUEXTRACT_3: "nuextract_3",
    pb.EXTRACTION_PRESET_NUEXTRACT_2B: "nuextract_2b",
    pb.EXTRACTION_PRESET_GRANITE_VISION_4_1: "granite_vision_4_1",
}
_PROMPT_STYLE_FROM = {
    pb.EXTRACTION_PROMPT_STYLE_NUEXTRACT: "nuextract",
    pb.EXTRACTION_PROMPT_STYLE_GRANITE_VISION: "granite_vision",
}
_PROMPT_STYLE_TO = {v: k for k, v in _PROMPT_STYLE_FROM.items()}
_PREPARATION_FROM = {
    pb.EXTRACTION_PREPARATION_NUEXTRACT: "nuextract",
    pb.EXTRACTION_PREPARATION_GENERIC_CHAT: "generic_chat",
}
_PREPARATION_TO = {v: k for k, v in _PREPARATION_FROM.items()}
_LOCAL_PREPROCESSING_FROM = {
    pb.EXTRACTION_LOCAL_PREPROCESSING_PROCESSOR: "processor",
    pb.EXTRACTION_LOCAL_PREPROCESSING_TOKENIZER_QWEN: "tokenizer_qwen",
}
_LOCAL_PREPROCESSING_TO = {v: k for k, v in _LOCAL_PREPROCESSING_FROM.items()}
_OUTPUT_MODE_TO = {v: k for k, v in _OUTPUT_MODE_FROM.items()}
_CHANNEL_TO = {v: k for k, v in _CHANNEL_FROM.items()}
_RAW_TEXT_TO = {v: k for k, v in _RAW_TEXT_FROM.items()}
_EXTRACTION_PRESET_TO = {v: k for k, v in _EXTRACTION_PRESET_FROM.items()}


def _required_enum(table: dict, value: int, field: str) -> str:
    try:
        return table[value]
    except KeyError:
        raise ValueError(f"{field} is unspecified or unknown ({value})") from None


def _accelerator_device_from_proto(tag: int, field: str):
    from docling.datamodel.accelerator_options import AcceleratorDevice

    try:
        name = pb.AcceleratorDevice.Name(tag)
    except ValueError:
        raise ValueError(f"{field} is unspecified or unknown ({tag})") from None
    member = name.removeprefix("ACCELERATOR_DEVICE_")
    try:
        return AcceleratorDevice[member]
    except KeyError:
        raise ValueError(f"{field} is unspecified or unknown ({tag})") from None


def _accelerator_device_to_proto(device) -> int:
    name = f"ACCELERATOR_DEVICE_{device.name}"
    if name not in pb.AcceleratorDevice.keys():
        raise ValueError(f"supported_devices value {device!r} has no proto enum")
    return pb.AcceleratorDevice.Value(name)


def _transformers_model_type_to_proto(value) -> int:
    name = f"TRANSFORMERS_MODEL_TYPE_{value.name}"
    if name not in pb.TransformersModelType.keys():
        raise ValueError(f"transformers_model_type {value!r} has no proto enum")
    return pb.TransformersModelType.Value(name)


def _vlm_engine_type_to_proto(engine) -> int:
    name = f"VLM_ENGINE_TYPE_{engine.name}"
    if name not in pb.VlmEngineType.keys():
        raise ValueError(f"engine_type {engine!r} has no proto enum")
    return pb.VlmEngineType.Value(name)


def _response_format_to_proto(value) -> int:
    name = f"RESPONSE_FORMAT_{value.name}"
    if name not in pb.ResponseFormat.keys():
        raise ValueError(f"response_format {value!r} has no proto enum")
    return pb.ResponseFormat.Value(name)


def _enum_or_raw(table: dict, value: int, raw: str, field: str) -> str:
    if value == 0:
        if not raw:
            raise ValueError(f"{field} is unspecified")
        return raw
    mapped = _required_enum(table, value, field)
    if raw and raw != mapped:
        raise ValueError(f"{field} ({mapped}) and {field}_raw ({raw}) disagree")
    return mapped


def extraction_spec_to_proto(spec) -> pb.ExtractionSpec:
    message = pb.ExtractionSpec()
    if spec.json_schema is not None:
        message.json_schema.CopyFrom(json_object_to_proto(spec.json_schema))
    if spec.native_template is not None:
        message.native_template.CopyFrom(json_object_to_proto(spec.native_template))
    if spec.instructions is not None:
        message.instructions = spec.instructions
    return message


def extraction_spec_from_proto(message: pb.ExtractionSpec):
    from docling.datamodel.extraction import ExtractionSpec as _ExtractionSpec

    data: dict = {}
    if message.HasField("json_schema"):
        data["json_schema"] = json_object_from_proto(message.json_schema)
    if message.HasField("native_template"):
        data["native_template"] = json_object_from_proto(message.native_template)
    if message.HasField("instructions"):
        data["instructions"] = message.instructions
    return _ExtractionSpec(**data)


def _extraction_model_spec_data_from_proto(spec: pb.ExtractionVlmModelSpec) -> dict:
    from docling_serve.grpc.mapping import (
        _map_transformers_model_type,
        _to_vlm_model_spec,
    )

    field = "extraction_custom_config"
    if not spec.base.name or not spec.base.default_repo_id:
        raise ValueError(f"{field}.model_spec.base requires name and default_repo_id")
    base = _to_vlm_model_spec(spec.base)
    spec_data: dict = {
        name: getattr(base, name)
        for name in type(base).model_fields
        if name in base.model_fields_set
    }
    if spec.HasField("prompt_style") or spec.HasField("prompt_style_raw"):
        spec_data["prompt_style"] = _enum_or_raw(
            _PROMPT_STYLE_FROM,
            spec.prompt_style,
            spec.prompt_style_raw,
            f"{field}.model_spec.prompt_style",
        )
    for name in (
        "accepts_image",
        "accepts_text",
        "requires_output_schema",
        "torch_dtype",
        "max_input_tokens",
    ):
        if spec.HasField(name):
            spec_data[name] = getattr(spec, name)
    if spec.HasField("transformers_model_type"):
        mapped_type = _map_transformers_model_type(spec.transformers_model_type)
        if mapped_type is None:
            raise ValueError(
                f"{field}.model_spec.transformers_model_type is unspecified or "
                f"unknown ({spec.transformers_model_type})"
            )
        spec_data["transformers_model_type"] = mapped_type
    if spec.HasField("preparation"):
        spec_data["preparation"] = _required_enum(
            _PREPARATION_FROM,
            spec.preparation,
            f"{field}.model_spec.preparation",
        )
    if spec.HasField("local_preprocessing"):
        spec_data["local_preprocessing"] = _required_enum(
            _LOCAL_PREPROCESSING_FROM,
            spec.local_preprocessing,
            f"{field}.model_spec.local_preprocessing",
        )
    if spec.supported_devices:
        spec_data["supported_devices"] = [
            _accelerator_device_from_proto(tag, f"{field}.model_spec.supported_devices")
            for tag in spec.supported_devices
        ]
    for name in ("extra_processor_kwargs", "extra_chat_template_kwargs"):
        if spec.HasField(name):
            spec_data[name] = json_object_from_proto(getattr(spec, name))
    return spec_data


def extraction_vlm_options_from_proto(message: pb.ExtractionVlmOptions):
    from docling.datamodel.extraction_options import (
        ExtractionVlmModelSpec,
        ExtractionVlmOptions,
    )

    from docling_serve.grpc.mapping import (
        AutoInlineVlmEngineOptions,
        BaseVlmEngineOptions,
        MlxVlmEngineOptions,
        TransformersVlmEngineOptions,
        VllmVlmEngineOptions,
        VlmEngineType,
        _map_vlm_engine_type,
        _to_base_vlm_engine_options,
    )

    field = "extraction_custom_config"
    if (
        not message.HasField("engine_options")
        or _map_vlm_engine_type(message.engine_options.engine_type) is None
    ):
        raise ValueError(f"{field}.engine_options.engine_type is required")
    if not message.HasField("model_spec"):
        raise ValueError(f"{field}.model_spec.base requires name and default_repo_id")
    spec_data = _extraction_model_spec_data_from_proto(message.model_spec)
    engine_options = _to_base_vlm_engine_options(message.engine_options)
    if type(engine_options) is BaseVlmEngineOptions:
        # ExtractionVlmOptions requires the concrete inline engine class
        # (e.g. TransformersVlmEngineOptions); defaults match the base.
        concrete = {
            VlmEngineType.AUTO_INLINE: AutoInlineVlmEngineOptions,
            VlmEngineType.TRANSFORMERS: TransformersVlmEngineOptions,
            VlmEngineType.MLX: MlxVlmEngineOptions,
            VlmEngineType.VLLM: VllmVlmEngineOptions,
        }.get(engine_options.engine_type)
        if concrete is not None:
            engine_options = concrete()
    data: dict = {
        "engine_options": engine_options,
        "model_spec": ExtractionVlmModelSpec(**spec_data),
    }
    if message.HasField("output_mode"):
        data["output_mode"] = _required_enum(
            _OUTPUT_MODE_FROM, message.output_mode, f"{field}.output_mode"
        )
    if message.HasField("scale"):
        data["scale"] = message.scale
    if message.HasField("max_size"):
        data["max_size"] = message.max_size
    return ExtractionVlmOptions(**data)


def extract_options_from_proto(message: pb.ExtractDocumentsOptions):
    from docling.datamodel.service.options import ExtractDocumentsOptions

    data: dict = {}
    if message.HasField("extraction_output_mode"):
        data["extraction_output_mode"] = _required_enum(
            _OUTPUT_MODE_FROM, message.extraction_output_mode, "extraction_output_mode"
        )
    if message.HasField("extraction_preset") or message.HasField(
        "extraction_preset_raw"
    ):
        data["extraction_preset"] = _enum_or_raw(
            _EXTRACTION_PRESET_FROM,
            message.extraction_preset,
            message.extraction_preset_raw,
            "extraction_preset",
        )
    if message.HasField("extraction_custom_config"):
        data["extraction_custom_config"] = extraction_vlm_options_from_proto(
            message.extraction_custom_config
        )
    if message.HasField("extraction_input_channels"):
        data["extraction_input_channels"] = _required_enum(
            _CHANNEL_FROM,
            message.extraction_input_channels,
            "extraction_input_channels",
        )
    if message.HasField("page_range"):
        end = message.page_range.end
        # IntSpan is int32, so its maximum is the wire form of an open end.
        data["page_range"] = (
            message.page_range.start,
            sys.maxsize if end == _INT32_MAX else end,
        )
    if message.HasField("extraction_raw_text"):
        data["extraction_raw_text"] = _required_enum(
            _RAW_TEXT_FROM, message.extraction_raw_text, "extraction_raw_text"
        )
    return ExtractDocumentsOptions(**data)


def extract_sources_request_from_proto(message: pb.ExtractDocumentRequest):
    """Map ExtractDocumentRequest to the REST ExtractSourcesRequest model."""
    from docling.datamodel.service.requests import ExtractSourcesRequest

    from docling_serve.grpc.mapping import to_callbacks, to_task_sources, to_task_target

    if not message.HasField("extraction_spec"):
        raise ValueError("extraction_spec is required")
    data: dict = {
        "extraction_spec": extraction_spec_from_proto(message.extraction_spec),
        "sources": to_task_sources(message.sources),
        "options": extract_options_from_proto(message.options),
        "callbacks": to_callbacks(message.callbacks),
    }
    if message.HasField("target"):
        data["target"] = to_task_target(message.target)
    return ExtractSourcesRequest(**data)


class _UnmappedConfigError(ValueError):
    """A custom config value has no wire form.

    The text holds neither the value nor the name of a free-form option.
    """


def _hide_input_values(encode):
    """Keep custom config values out of the errors of an encoder.

    Pydantic, protobuf and codec errors quote their input, and a custom config
    can hold credentials. The replacement is raised outside the ``except``
    block so the original is not reachable through ``__context__``.
    """

    @functools.wraps(encode)
    def wrapper(config):
        try:
            return encode(config)
        except _UnmappedConfigError:
            raise
        except ValidationError as exc:
            # Two levels name declared fields; deeper ones can be input keys.
            reason = ", ".join(
                f"{'.'.join(str(part) for part in error['loc'][:2]) or 'config'}: "
                f"{error['type']}"
                for error in exc.errors(include_input=False, include_url=False)
            )
        except Exception as exc:
            reason = type(exc).__name__
        raise _UnmappedConfigError(
            f"extraction_custom_config cannot be encoded ({reason})"
        )

    return wrapper


def _fill_scalar_map(target, values: dict, field: str) -> None:
    """Copy an option dict into a map<string, ScalarValue>, keys unchanged.

    Raises on a value ScalarValue cannot hold (list, dict, integer outside
    64 bits): flattening it would send the model options it does not know.
    """
    from docling_serve.grpc.mapping import _python_to_scalar_value

    for position, (key, value) in enumerate(values.items(), start=1):
        # A ScalarValue without a kind reads back as None.
        scalar = pb.ScalarValue() if value is None else _python_to_scalar_value(value)
        if scalar is None:
            raise _UnmappedConfigError(
                f"{field}: option {position} ({type(value).__name__}) "
                "has no ScalarValue form"
            )
        target[key].CopyFrom(scalar)


def _fill_engine_model_config(target: pb.EngineModelConfig, config, field: str) -> None:
    from docling_serve.grpc.mapping import _TORCH_DTYPE_FROM_PROTO

    if config.repo_id is not None:
        target.repo_id = config.repo_id
    if config.revision is not None:
        target.revision = config.revision
    if config.torch_dtype is not None:
        if config.torch_dtype == "":
            raise _UnmappedConfigError(f"{field}.torch_dtype is empty")
        tags = {name: tag for tag, name in _TORCH_DTYPE_FROM_PROTO.items()}
        if config.torch_dtype in tags:
            target.torch_dtype = tags[config.torch_dtype]
        else:
            target.torch_dtype_raw = config.torch_dtype
    if config.extra_config:
        _fill_scalar_map(
            target.extra_config, config.extra_config, f"{field}.extra_config"
        )
    if config.min_engine_version is not None:
        target.min_engine_version = config.min_engine_version


def _vlm_model_spec_to_proto(spec) -> pb.VlmModelSpec:
    if spec.supported_engines is not None and not spec.supported_engines:
        # An empty repeated field reads back as None: every engine supported.
        raise _UnmappedConfigError("an empty supported_engines has no proto form")
    message = pb.VlmModelSpec(
        name=spec.name,
        default_repo_id=spec.default_repo_id,
        revision=spec.revision,
        prompt=spec.prompt,
        response_format=_response_format_to_proto(spec.response_format),
        trust_remote_code=spec.trust_remote_code,
        temperature=spec.temperature,
        max_new_tokens=spec.max_new_tokens,
    )
    if spec.supported_engines:
        message.supported_engines.extend(
            _vlm_engine_type_to_proto(engine) for engine in spec.supported_engines
        )
    for engine, config in spec.engine_overrides.items():
        entry = message.engine_overrides.add()
        entry.engine_type = _vlm_engine_type_to_proto(engine)
        _fill_engine_model_config(
            entry.config, config, f"engine_overrides[{engine.value}]"
        )
    for engine, config in spec.api_overrides.items():
        entry = message.api_overrides.add()
        entry.engine_type = _vlm_engine_type_to_proto(engine)
        if config.params:
            _fill_scalar_map(
                entry.config.params,
                config.params,
                f"api_overrides[{engine.value}].params",
            )
        if config.timeout is not None:
            entry.config.timeout = config.timeout
        if config.concurrency is not None:
            entry.config.concurrency = config.concurrency
    if spec.stop_strings:
        message.stop_strings.extend(spec.stop_strings)
    if spec.extra_generation_config:
        _fill_scalar_map(
            message.extra_generation_config,
            spec.extra_generation_config,
            "extra_generation_config",
        )
    return message


@_hide_input_values
def extraction_vlm_model_spec_to_proto(spec) -> pb.ExtractionVlmModelSpec:
    message = pb.ExtractionVlmModelSpec(
        base=_vlm_model_spec_to_proto(spec),
        accepts_image=spec.accepts_image,
        accepts_text=spec.accepts_text,
        requires_output_schema=spec.requires_output_schema,
        transformers_model_type=_transformers_model_type_to_proto(
            spec.transformers_model_type
        ),
        preparation=_PREPARATION_TO[spec.preparation],
        local_preprocessing=_LOCAL_PREPROCESSING_TO[spec.local_preprocessing],
        supported_devices=[
            _accelerator_device_to_proto(device) for device in spec.supported_devices
        ],
    )
    style = spec.prompt_style.value
    tag = _PROMPT_STYLE_TO.get(style)
    if tag is None:
        message.prompt_style_raw = style
    else:
        message.prompt_style = tag
    if spec.torch_dtype is not None:
        message.torch_dtype = spec.torch_dtype
    if spec.max_input_tokens is not None:
        message.max_input_tokens = spec.max_input_tokens
    if spec.extra_processor_kwargs:
        message.extra_processor_kwargs.CopyFrom(
            json_object_to_proto(spec.extra_processor_kwargs)
        )
    if spec.extra_chat_template_kwargs:
        message.extra_chat_template_kwargs.CopyFrom(
            json_object_to_proto(spec.extra_chat_template_kwargs)
        )
    return message


def extraction_vlm_model_spec_from_proto(message: pb.ExtractionVlmModelSpec):
    from docling.datamodel.extraction_options import ExtractionVlmModelSpec

    return ExtractionVlmModelSpec(**_extraction_model_spec_data_from_proto(message))


def _engine_options_to_proto(engine_options) -> pb.BaseVlmEngineOptions:
    """Encode engine_type and trust_remote_code, all the proto carries.

    Raises when another option differs from the default the receiver would
    apply. Messages name fields only: API headers can hold credentials.
    """
    engine_type = engine_options.engine_type
    if VlmEngineType.is_api_variant(engine_type):
        raise _UnmappedConfigError(
            f"engine_options for the {engine_type.value} engine are not mapped to proto"
        )
    defaults = type(engine_options)(engine_type=engine_type)
    unmapped = [
        name
        for name in type(engine_options).model_fields
        if name not in ("engine_type", "trust_remote_code")
        and getattr(engine_options, name) != getattr(defaults, name)
    ]
    if unmapped:
        raise _UnmappedConfigError(
            f"engine_options fields {', '.join(unmapped)} are not mapped to proto"
        )
    message = pb.BaseVlmEngineOptions(
        engine_type=_vlm_engine_type_to_proto(engine_options.engine_type)
    )
    trust = getattr(engine_options, "trust_remote_code", None)
    if trust is not None and "trust_remote_code" in engine_options.model_fields_set:
        message.trust_remote_code = trust
    return message


@_hide_input_values
def extraction_vlm_options_to_proto(options) -> pb.ExtractionVlmOptions:
    """Encode ExtractionVlmOptions, or a dict that validates as one."""
    from docling.datamodel.extraction_options import ExtractionVlmOptions

    if isinstance(options, dict):
        options = ExtractionVlmOptions.model_validate(options)
    message = pb.ExtractionVlmOptions(
        engine_options=_engine_options_to_proto(options.engine_options),
        model_spec=extraction_vlm_model_spec_to_proto(options.model_spec),
        output_mode=_OUTPUT_MODE_TO[options.output_mode],
        scale=options.scale,
    )
    if options.max_size is not None:
        message.max_size = options.max_size
    return message


def extract_options_to_proto(options) -> pb.ExtractDocumentsOptions:
    from docling.datamodel.service.options import ExtractDocumentsOptions

    message = pb.ExtractDocumentsOptions(
        extraction_output_mode=_OUTPUT_MODE_TO[options.extraction_output_mode],
        extraction_raw_text=_RAW_TEXT_TO[options.extraction_raw_text],
    )
    if options.extraction_preset is not None:
        if options.extraction_preset == "":
            raise ValueError("extraction_preset is empty")
        tag = _EXTRACTION_PRESET_TO.get(options.extraction_preset)
        if tag is None:
            message.extraction_preset_raw = options.extraction_preset
        else:
            message.extraction_preset = tag
    if options.extraction_custom_config is not None:
        message.extraction_custom_config.CopyFrom(
            extraction_vlm_options_to_proto(options.extraction_custom_config)
        )
    if options.extraction_input_channels is not None:
        message.extraction_input_channels = _CHANNEL_TO[
            options.extraction_input_channels.value
        ]
    default_page_range = ExtractDocumentsOptions.model_fields["page_range"].default
    if options.page_range != default_page_range:
        start, end = options.page_range
        # IntSpan is int32, so its maximum is the wire form of an open end.
        wire_end = _INT32_MAX if end == sys.maxsize else end
        if start > _INT32_MAX or wire_end > _INT32_MAX:
            raise ValueError("page_range does not fit the int32 IntSpan")
        message.page_range.start = start
        message.page_range.end = wire_end
    return message


def _source_to_proto(source) -> pb.Source:
    kind = source.kind
    if kind == "file":
        return pb.Source(
            file=pb.FileSource(
                base64_string=source.base64_string, filename=source.filename
            )
        )
    if kind == "http":
        return pb.Source(
            http=pb.HttpSource(url=str(source.url), headers=dict(source.headers))
        )
    raise ValueError(f"extract request source kind {kind!r} is not mapped to proto")


def _target_to_proto(target) -> pb.Target:
    kind = target.kind
    if kind == "inbody":
        return pb.Target(inbody=pb.InBodyTarget())
    raise ValueError(f"extract request target kind {kind!r} is not mapped to proto")


def extract_sources_request_to_proto(request) -> pb.ExtractDocumentRequest:
    message = pb.ExtractDocumentRequest(
        extraction_spec=extraction_spec_to_proto(request.extraction_spec),
        sources=[_source_to_proto(source) for source in request.sources],
        options=extract_options_to_proto(request.options),
        callbacks=[
            pb.CallbackSpec(
                url=str(callback.url),
                headers=dict(callback.headers),
                ca_cert=callback.ca_cert,
            )
            for callback in request.callbacks
        ],
    )
    if request.target is not None:
        message.target.CopyFrom(_target_to_proto(request.target))
    return message


def set_extract_result(message, task_result) -> None:
    """Fill GetExtractResultResponse.result from a finished extract task."""
    from docling.datamodel.service.responses import (
        ExtractionTaskResult as _ExtractionTaskResult,
        PresignedArtifactResult,
        RemoteTargetResult,
    )

    from docling_serve.grpc.mapping import (
        UnexpectedResultType,
        presigned_result_to_proto,
        remote_target_result_to_proto,
    )

    result = task_result.result
    if isinstance(result, _ExtractionTaskResult):
        message.response.CopyFrom(
            extract_document_response_to_proto(
                extract_document_response_from_task_result(task_result)
            )
        )
    elif isinstance(result, RemoteTargetResult):
        message.remote_target.CopyFrom(remote_target_result_to_proto(task_result))
    elif isinstance(result, PresignedArtifactResult):
        message.presigned_artifacts.CopyFrom(presigned_result_to_proto(task_result))
    else:
        raise UnexpectedResultType(
            f"Extract task produced {type(result).__name__}; expected an extraction result."
        )
