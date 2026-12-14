"""Typed protobuf mappers for the serve v1.43.0 additions.

Covers extraction results (ExtractionTaskResult and the recursive JsonValue),
model usage on DocumentCompletedItem, and extraction capabilities. Every value
keeps its type: JSON integers and floats stay distinct, optional fields keep
their presence, and closed vocabularies are enums with a *_raw companion only
for values this build does not know.
"""

from __future__ import annotations

import math
from typing import Optional, Union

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
    ExtractionDocumentResult,
    ExtractionTaskResult,
)

from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2 as pb

JsonScalar = Union[None, bool, int, float, str]
JsonData = Union[JsonScalar, list["JsonData"], dict[str, "JsonData"]]

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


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
