from __future__ import annotations

import enum
import json
import logging
import re
import unicodedata
from collections.abc import Iterable
from typing import Optional

from pydantic import BaseModel

from docling.datamodel.backend_options import PdfBackendOptions
from docling.datamodel.base_models import (
    InputFormat,
    OutputFormat,
    QualityGrade,
)
from docling.datamodel.pipeline_options import (
    NUMBERING_KEYWORD_FAMILIES,
    NUMBERING_NUMERAL_SCHEMES,
    CodeFormulaVlmOptions,
    DocLangOptions,
    HeadingHierarchyOptions,
    NemotronParseOptions,
    PdfBackend,
    PictureDescriptionVlmEngineOptions,
    ProcessingPipeline,
    TableFormerMode,
    VlmConvertOptions,
)
from docling.datamodel.pipeline_options_vlm_model import (
    InferenceFramework,
    ResponseFormat,
    TransformersModelType,
)
from docling.datamodel.service.callbacks import CallbackSpec
from docling.datamodel.service.options import (
    PictureDescriptionApi,
    PictureDescriptionLocal,
    VlmModelApi,
    VlmModelLocal,
)
from docling.datamodel.service.requests import (
    AzureBlobSourceRequest,
    BatchConvertSourcesRequest,
    FileSourceRequest,
    GenericSourceRequest,
    GenericTargetRequest,
    GoogleCloudStorageSourceRequest,
    GoogleDriveSourceRequest,
    HttpSourceRequest,
    S3SourceRequest,
)
from docling.datamodel.service.responses import (
    ArtifactRef,
    ChunkedDocumentResult,
    ConfidenceScores,
    DocumentArtifactItem,
    DocumentResultItem,
    FailureCategory,
    FailurePhase,
    PresignedArtifactResult,
    PublicFailureInfo,
    RemoteTargetResult,
    ZipArchiveResult,
)
from docling.datamodel.service.sources import (
    GoogleCloudStorageServiceAccountInfo,
    GoogleDriveCredentials,
)
from docling.datamodel.service.targets import (
    AzureBlobTarget,
    GoogleCloudStorageTarget,
    GoogleDriveTarget,
    InBodyTarget,
    PresignedUrlTarget,
    PutTarget,
    S3Target,
    ZipTarget,
)
from docling.datamodel.stage_model_specs import (
    ApiModelConfig,
    EngineModelConfig,
    VlmModelSpec,
)
from docling.datamodel.vlm_engine_options import (
    AutoInlineVlmEngineOptions,
    MlxVlmEngineOptions,
    TransformersVlmEngineOptions,
    VllmVlmEngineOptions,
)
from docling.datamodel.vlm_model_specs import VlmModelType
from docling.datamodel.vlm_prompts import DocLangTask
from docling.models.inference_engines.vlm.base import (
    BaseVlmEngineOptions,
    VlmEngineType,
)
from docling.utils.profiling import ProfilingItem
from docling_core.proto.gen.ai.docling.core.v1 import docling_document_pb2
from docling_core.types.doc import ImageRefMode
from docling_core.types.doc.common.constants import FIRST_SUPPORTED_MINOR
from docling_core.types.doc.labels import PictureClassificationLabel
from docling_jobkit.datamodel.chunking import (
    HierarchicalChunkerOptions,
    HybridChunkerOptions,
)
from docling_jobkit.datamodel.exportable_document import project_document_dict
from docling_jobkit.datamodel.result import DoclingTaskResult
from docling_jobkit.datamodel.task import Task
from docling_jobkit.datamodel.task_meta import TaskProcessingMeta, TaskStatus, TaskType

from docling_serve.capabilities import CapabilitiesResponse, ExtractionCapabilities
from docling_serve.datamodel.convert import ConvertDocumentsRequestOptions
from docling_serve.settings import docling_serve_settings

from .docling_document_converter import docling_document_to_proto
from .gen.ai.docling.serve.v1 import docling_serve_types_pb2
from .ocr_mapping import apply_typed_ocr_options

_log = logging.getLogger(__name__)

# Enum names whose lowercased suffix is not the registry id.
_PRESET_NAME_OVERRIDES = {
    "OCR_PRESET_NEMOTRON_OCR": "nemotron-ocr",
}

_PRESET_SPECS: tuple[tuple[str, object, str], ...] = (
    (
        "vlm_pipeline_preset",
        docling_serve_types_pb2.VlmPipelinePreset,
        "VLM_PIPELINE_PRESET_",
    ),
    (
        "picture_description_preset",
        docling_serve_types_pb2.PictureDescriptionPreset,
        "PICTURE_DESCRIPTION_PRESET_",
    ),
    (
        "code_formula_preset",
        docling_serve_types_pb2.CodeFormulaPreset,
        "CODE_FORMULA_PRESET_",
    ),
    ("ocr_preset", docling_serve_types_pb2.OcrPreset, "OCR_PRESET_"),
    (
        "table_structure_preset",
        docling_serve_types_pb2.TableStructurePreset,
        "TABLE_STRUCTURE_PRESET_",
    ),
    ("layout_preset", docling_serve_types_pb2.LayoutPreset, "LAYOUT_PRESET_"),
    (
        "picture_classification_preset",
        docling_serve_types_pb2.PictureClassificationPreset,
        "PICTURE_CLASSIFICATION_PRESET_",
    ),
    ("chunking_preset", docling_serve_types_pb2.ChunkingPreset, "CHUNKING_PRESET_"),
    (
        "chart_extraction_preset",
        docling_serve_types_pb2.ChartExtractionPreset,
        "CHART_EXTRACTION_PRESET_",
    ),
    ("asr_preset", docling_serve_types_pb2.AsrPreset, "ASR_PRESET_"),
)


def _tag_to_value(enum_cls, prefix: str) -> dict[int, str]:
    values: dict[int, str] = {}
    for name, number in enum_cls.items():
        if number == 0:
            continue
        values[number] = _PRESET_NAME_OVERRIDES.get(
            name, name.removeprefix(prefix).lower()
        )
    return values


def _closed_string(
    proto,
    field: str,
    tag_to_value: dict[int, str],
    *,
    raw_field: Optional[str] = None,
) -> Optional[str]:
    """Resolve an optional enum plus its ``*_raw`` companion to one string.

    A known tag wins and must agree with raw when both are set. An unknown
    non-zero tag returns raw. Tag 0 with raw returns raw. An empty raw string
    is an error. Absent on both sides returns None so the model default stays.
    """
    raw_name = raw_field or f"{field}_raw"
    has_enum = proto.HasField(field)
    has_raw = proto.HasField(raw_name)
    raw = getattr(proto, raw_name) if has_raw else None
    if has_raw and raw == "":
        raise ValueError(f"{field}_raw is empty")
    if not has_enum:
        return raw
    tag = getattr(proto, field)
    if tag == 0:
        return raw
    value = tag_to_value.get(tag)
    if value is None:
        if raw:
            return raw
        raise ValueError(f"{field} tag {tag} is unknown and {field}_raw is absent")
    if raw is not None and raw != value:
        raise ValueError(f"{field} and {field}_raw disagree")
    return value


def _preset_from_proto(proto, field: str) -> Optional[str]:
    for name, enum_cls, prefix in _PRESET_SPECS:
        if name == field:
            return _closed_string(proto, field, _tag_to_value(enum_cls, prefix))
    raise KeyError(field)


def _has_preset(proto, field: str) -> bool:
    return proto.HasField(field) or proto.HasField(f"{field}_raw")


_TORCH_DTYPE_FROM_PROTO = {
    docling_serve_types_pb2.TORCH_DTYPE_FLOAT32: "float32",
    docling_serve_types_pb2.TORCH_DTYPE_FLOAT16: "float16",
    docling_serve_types_pb2.TORCH_DTYPE_BFLOAT16: "bfloat16",
}

_NEMOTRON_PASSES_FROM_PROTO = {
    docling_serve_types_pb2.NEMOTRON_PARSE_PASSES_SINGLE: "single",
    docling_serve_types_pb2.NEMOTRON_PARSE_PASSES_DOUBLE: "double",
    docling_serve_types_pb2.NEMOTRON_PARSE_PASSES_TRIPLE: "triple",
}

_NEMOTRON_REGIONS_FROM_PROTO = {
    docling_serve_types_pb2.NEMOTRON_PARSE_TRIPLE_REGIONS_DETECTOR: "detector",
    docling_serve_types_pb2.NEMOTRON_PARSE_TRIPLE_REGIONS_UNION: "union",
}

_NUMBERING_SCHEME_FROM_PROTO = {
    docling_serve_types_pb2.NUMBERING_SCHEME_PART: "part",
    docling_serve_types_pb2.NUMBERING_SCHEME_CHAPTER: "chapter",
    docling_serve_types_pb2.NUMBERING_SCHEME_DIVISION: "division",
    docling_serve_types_pb2.NUMBERING_SCHEME_SUBDIVISION: "subdivision",
    docling_serve_types_pb2.NUMBERING_SCHEME_ARTICLE: "article",
    docling_serve_types_pb2.NUMBERING_SCHEME_ROMAN_U: "roman_u",
    docling_serve_types_pb2.NUMBERING_SCHEME_ARABIC: "arabic",
    docling_serve_types_pb2.NUMBERING_SCHEME_ALPHA_U: "alpha_u",
    docling_serve_types_pb2.NUMBERING_SCHEME_ALPHA_L: "alpha_l",
    docling_serve_types_pb2.NUMBERING_SCHEME_ROMAN_L: "roman_l",
}


# -------------------- Proto -> Python domain --------------------


def _enum_name(enum_cls, value: int) -> Optional[str]:
    if value == 0:
        return None
    try:
        return enum_cls.Name(value)
    except Exception:
        return None


def _known_tag(mapper, enum_cls, value: int, field: str):
    """Map a non-zero request tag, or raise. A tag never becomes a default.

    A number the proto does not name is unknown. A tag the proto names but
    the installed docling does not have is unsupported. Both are errors.
    """
    mapped = mapper(value)
    if mapped is not None:
        return mapped
    name = _enum_name(enum_cls, value)
    if name is None:
        raise ValueError(f"{field} tag {value} is unknown")
    raise ValueError(f"{field} {name} is not supported by the installed docling engine")


def _optional_tag(mapper, enum_cls, value: int, field: str):
    """Map an optional enum. UNSPECIFIED (0) is None, so the default stays."""
    if value == 0:
        return None
    return _known_tag(mapper, enum_cls, value, field)


def _repeated_tags(mapper, enum_cls, values, field: str) -> list:
    """Map a repeated enum. UNSPECIFIED and unknown entries are errors."""
    mapped = []
    for value in values:
        if value == 0:
            raise ValueError(f"{field} contains UNSPECIFIED")
        mapped.append(_known_tag(mapper, enum_cls, value, field))
    return mapped


def _map_input_format(value: int) -> Optional[InputFormat]:
    name = _enum_name(docling_serve_types_pb2.InputFormat, value)
    if not name:
        return None
    mapping = {
        "INPUT_FORMAT_ASCIIDOC": InputFormat.ASCIIDOC,
        "INPUT_FORMAT_AUDIO": InputFormat.AUDIO,
        "INPUT_FORMAT_CSV": InputFormat.CSV,
        "INPUT_FORMAT_DOCX": InputFormat.DOCX,
        "INPUT_FORMAT_HTML": InputFormat.HTML,
        "INPUT_FORMAT_IMAGE": InputFormat.IMAGE,
        "INPUT_FORMAT_JSON_DOCLING": InputFormat.JSON_DOCLING,
        "INPUT_FORMAT_MD": InputFormat.MD,
        "INPUT_FORMAT_METS_GBS": InputFormat.METS_GBS,
        "INPUT_FORMAT_PDF": InputFormat.PDF,
        "INPUT_FORMAT_PPTX": InputFormat.PPTX,
        "INPUT_FORMAT_XLSX": InputFormat.XLSX,
        "INPUT_FORMAT_XML_JATS": InputFormat.XML_JATS,
        "INPUT_FORMAT_XML_USPTO": InputFormat.XML_USPTO,
        "INPUT_FORMAT_LATEX": InputFormat.LATEX,
        "INPUT_FORMAT_VTT": InputFormat.VTT,
        "INPUT_FORMAT_XML_XBRL": InputFormat.XML_XBRL,
        "INPUT_FORMAT_DOC": InputFormat.DOC,
        "INPUT_FORMAT_PPT": InputFormat.PPT,
        "INPUT_FORMAT_XLS": InputFormat.XLS,
        "INPUT_FORMAT_ODT": InputFormat.ODT,
        "INPUT_FORMAT_ODS": InputFormat.ODS,
        "INPUT_FORMAT_ODP": InputFormat.ODP,
        "INPUT_FORMAT_XML_DOCLANG": InputFormat.XML_DOCLANG,
        "INPUT_FORMAT_DCLX": InputFormat.DCLX,
        "INPUT_FORMAT_EMAIL": InputFormat.EMAIL,
        "INPUT_FORMAT_EPUB": InputFormat.EPUB,
        "INPUT_FORMAT_VIDEO": InputFormat.VIDEO,
        "INPUT_FORMAT_BOXNOTE": InputFormat.BOXNOTE,
        "INPUT_FORMAT_IWORK_PAGES": InputFormat.IWORK_PAGES,
        "INPUT_FORMAT_IWORK_KEYNOTE": InputFormat.IWORK_KEYNOTE,
        "INPUT_FORMAT_IWORK_NUMBERS": InputFormat.IWORK_NUMBERS,
        "INPUT_FORMAT_EBCDIC": InputFormat.EBCDIC,
        "INPUT_FORMAT_RTF": InputFormat.RTF,
        "INPUT_FORMAT_MHTML": InputFormat.MHTML,
        "INPUT_FORMAT_AFP": InputFormat.AFP,
        "INPUT_FORMAT_CALENDAR": InputFormat.CALENDAR,
        "INPUT_FORMAT_MEDIAWIKI": InputFormat.MEDIAWIKI,
    }
    return mapping.get(name)


def _map_output_format(value: int) -> Optional[OutputFormat]:
    name = _enum_name(docling_serve_types_pb2.OutputFormat, value)
    if not name:
        return None
    mapping = {
        "OUTPUT_FORMAT_DOCTAGS": OutputFormat.DOCTAGS,
        "OUTPUT_FORMAT_HTML": OutputFormat.HTML,
        "OUTPUT_FORMAT_HTML_SPLIT_PAGE": OutputFormat.HTML_SPLIT_PAGE,
        "OUTPUT_FORMAT_JSON": OutputFormat.JSON,
        "OUTPUT_FORMAT_MARKDOWN": OutputFormat.MARKDOWN,
        "OUTPUT_FORMAT_TEXT": OutputFormat.TEXT,
        "OUTPUT_FORMAT_YAML": OutputFormat.YAML,
        "OUTPUT_FORMAT_VTT": OutputFormat.VTT,
        "OUTPUT_FORMAT_DOCLANG": OutputFormat.DOCLANG,
        "OUTPUT_FORMAT_DCLX": OutputFormat.DCLX,
        "OUTPUT_FORMAT_CHUNKS": OutputFormat.CHUNKS,
        "OUTPUT_FORMAT_LATEX": OutputFormat.LATEX,
    }
    return mapping.get(name)


def _map_image_ref_mode(value: int) -> Optional[ImageRefMode]:
    name = _enum_name(docling_serve_types_pb2.ImageRefMode, value)
    if not name:
        return None
    mapping = {
        "IMAGE_REF_MODE_EMBEDDED": ImageRefMode.EMBEDDED,
        "IMAGE_REF_MODE_PLACEHOLDER": ImageRefMode.PLACEHOLDER,
        "IMAGE_REF_MODE_REFERENCED": ImageRefMode.REFERENCED,
    }
    return mapping.get(name)


def _map_ocr_engine(value: int) -> Optional[str]:
    name = _enum_name(docling_serve_types_pb2.OcrEngine, value)
    if not name:
        return None
    mapping = {
        "OCR_ENGINE_AUTO": "auto",
        "OCR_ENGINE_EASYOCR": "easyocr",
        "OCR_ENGINE_OCRMAC": "ocrmac",
        "OCR_ENGINE_RAPIDOCR": "rapidocr",
        "OCR_ENGINE_TESSEROCR": "tesserocr",
        "OCR_ENGINE_TESSERACT": "tesseract",
        "OCR_ENGINE_TESSERACT_CLI": "tesseract_cli",
    }
    return mapping.get(name)


def _map_pdf_backend(value: int) -> Optional[PdfBackend]:
    name = _enum_name(docling_serve_types_pb2.PdfBackend, value)
    if not name:
        return None
    # REST string values (slim 2.128+): THREADED_DOCLING_PARSE == "docling_parse",
    # deprecated DOCLING_PARSE == "_docling_parse". Proto tags are unchanged.
    mapping = {
        "PDF_BACKEND_PYPDFIUM2": PdfBackend.PYPDFIUM2,
        "PDF_BACKEND_DOCLING_PARSE": PdfBackend.DOCLING_PARSE,
        "PDF_BACKEND_DLPARSE_V1": PdfBackend.DLPARSE_V1,
        "PDF_BACKEND_DLPARSE_V2": PdfBackend.DLPARSE_V2,
        "PDF_BACKEND_DLPARSE_V4": PdfBackend.DLPARSE_V4,
        "PDF_BACKEND_THREADED_DOCLING_PARSE": PdfBackend.THREADED_DOCLING_PARSE,
    }
    return mapping.get(name)


def _map_table_mode(value: int) -> Optional[TableFormerMode]:
    name = _enum_name(docling_serve_types_pb2.TableFormerMode, value)
    if not name:
        return None
    mapping = {
        "TABLE_FORMER_MODE_FAST": TableFormerMode.FAST,
        "TABLE_FORMER_MODE_ACCURATE": TableFormerMode.ACCURATE,
    }
    return mapping.get(name)


def _map_pipeline(value: int) -> Optional[ProcessingPipeline]:
    name = _enum_name(docling_serve_types_pb2.ProcessingPipeline, value)
    if not name:
        return None
    mapping = {
        "PROCESSING_PIPELINE_ASR": ProcessingPipeline.ASR,
        "PROCESSING_PIPELINE_LEGACY": ProcessingPipeline.LEGACY,
        "PROCESSING_PIPELINE_STANDARD": ProcessingPipeline.STANDARD,
        "PROCESSING_PIPELINE_VLM": ProcessingPipeline.VLM,
    }
    # docling-slim 2.126+; keep the proto tag even when the pin cannot resolve yet.
    native = getattr(ProcessingPipeline, "NATIVE", None)
    if native is not None:
        mapping["PROCESSING_PIPELINE_NATIVE"] = native
    return mapping.get(name)


def _map_vlm_model_type(value: int) -> Optional[VlmModelType]:
    name = _enum_name(docling_serve_types_pb2.VlmModelType, value)
    if not name:
        return None
    mapping = {
        "VLM_MODEL_TYPE_SMOLDOCLING": VlmModelType.SMOLDOCLING,
        "VLM_MODEL_TYPE_SMOLDOCLING_VLLM": VlmModelType.SMOLDOCLING_VLLM,
        "VLM_MODEL_TYPE_GRANITE_VISION": VlmModelType.GRANITE_VISION,
        "VLM_MODEL_TYPE_GRANITE_VISION_VLLM": VlmModelType.GRANITE_VISION_VLLM,
        "VLM_MODEL_TYPE_GRANITE_VISION_OLLAMA": VlmModelType.GRANITE_VISION_OLLAMA,
        "VLM_MODEL_TYPE_GOT_OCR_2": VlmModelType.GOT_OCR_2,
        "VLM_MODEL_TYPE_GRANITEDOCLING": VlmModelType.GRANITEDOCLING,
        "VLM_MODEL_TYPE_GRANITEDOCLING_VLLM": VlmModelType.GRANITEDOCLING_VLLM,
        "VLM_MODEL_TYPE_DEEPSEEKOCR_OLLAMA": VlmModelType.DEEPSEEKOCR_OLLAMA,
        "VLM_MODEL_TYPE_NANONETS_OCR2": VlmModelType.NANONETS_OCR2,
        "VLM_MODEL_TYPE_NANONETS_OCR2_VLLM": VlmModelType.NANONETS_OCR2_VLLM,
        "VLM_MODEL_TYPE_NANONETS_OCR2_LMSTUDIO": VlmModelType.NANONETS_OCR2_LMSTUDIO,
        "VLM_MODEL_TYPE_GLMOCR": VlmModelType.GLMOCR,
        "VLM_MODEL_TYPE_GLMOCR_VLLM": VlmModelType.GLMOCR_VLLM,
        "VLM_MODEL_TYPE_LIGHTONOCR": VlmModelType.LIGHTONOCR,
        "VLM_MODEL_TYPE_LIGHTONOCR_VLLM": VlmModelType.LIGHTONOCR_VLLM,
    }
    return mapping.get(name)


def _map_response_format(value: int) -> Optional[ResponseFormat]:
    """Map a known ResponseFormat tag. UNSPECIFIED and unknown tags are None.

    Callers that received an explicit tag must not drop None; see
    ``_apply_response_format``.
    """
    name = _enum_name(docling_serve_types_pb2.ResponseFormat, value)
    if not name or name == "RESPONSE_FORMAT_UNSPECIFIED":
        return None
    member = name.removeprefix("RESPONSE_FORMAT_")
    try:
        return ResponseFormat[member]
    except KeyError:
        return None


def _apply_response_format(data: dict, proto, *, field_label: str) -> None:
    """Copy response_format onto a VLM model dict. Nothing is dropped.

    Unset leaves the model default. An explicit UNSPECIFIED tag requires
    ``response_format_raw``. A known tag wins, and a raw companion must match
    it or the request is rejected. Raw alone is assigned as a string so
    Pydantic validates it.
    """
    has_enum = proto.HasField("response_format")
    raw = proto.response_format_raw if proto.HasField("response_format_raw") else ""
    if not has_enum:
        if raw:
            data["response_format"] = raw
        return
    mapped = _map_response_format(proto.response_format)
    if mapped is None:
        # Unknown non-zero tags keep response_format_raw when the client sent it.
        if raw:
            data["response_format"] = raw
            return
        if proto.response_format == docling_serve_types_pb2.RESPONSE_FORMAT_UNSPECIFIED:
            raise ValueError(f"{field_label}.response_format is unspecified")
        raise ValueError(f"{field_label}.response_format is not a known format")
    if raw and raw != mapped.value:
        raise ValueError(
            f"{field_label}.response_format and response_format_raw disagree"
        )
    data["response_format"] = mapped


_TARGET_DOCUMENT_VERSION_RE = re.compile(r"^\d{1,9}\.\d{1,9}\.\d{1,9}$")


def validate_target_document_version(value: Optional[str]) -> Optional[str]:
    """Accept a document schema version or return None when it is absent.

    The pattern is the jobkit ``Task.target_document_version`` constraint.
    Versions older than ``1.{FIRST_SUPPORTED_MINOR}.0`` are rejected, matching
    the REST ``Accept-Docling-Document-Version`` check. An empty string is
    treated as absent.
    """
    if not value:
        return None
    if _TARGET_DOCUMENT_VERSION_RE.fullmatch(value) is None:
        raise ValueError(f"unparseable target_document_version '{value}'")
    major_s, minor_s, _patch = value.split(".")
    if (int(major_s), int(minor_s)) < (1, FIRST_SUPPORTED_MINOR):
        raise ValueError(
            f"unsupported target_document_version '{value}'; "
            f"oldest supported is 1.{FIRST_SUPPORTED_MINOR}.0"
        )
    return value


def _map_inference_framework(value: int) -> Optional[InferenceFramework]:
    name = _enum_name(docling_serve_types_pb2.InferenceFramework, value)
    if not name:
        return None
    mapping = {
        "INFERENCE_FRAMEWORK_MLX": InferenceFramework.MLX,
        "INFERENCE_FRAMEWORK_TRANSFORMERS": InferenceFramework.TRANSFORMERS,
        "INFERENCE_FRAMEWORK_VLLM": InferenceFramework.VLLM,
    }
    return mapping.get(name)


def _map_transformers_model_type(value: int) -> Optional[TransformersModelType]:
    name = _enum_name(docling_serve_types_pb2.TransformersModelType, value)
    if not name:
        return None
    mapping = {
        "TRANSFORMERS_MODEL_TYPE_AUTOMODEL": TransformersModelType.AUTOMODEL,
        "TRANSFORMERS_MODEL_TYPE_AUTOMODEL_IMAGETEXTTOTEXT": TransformersModelType.AUTOMODEL_IMAGETEXTTOTEXT,
        "TRANSFORMERS_MODEL_TYPE_AUTOMODEL_CAUSALLM": TransformersModelType.AUTOMODEL_CAUSALLM,
    }
    return mapping.get(name)


def _scalar_value_to_python(value: docling_serve_types_pb2.ScalarValue):
    """Decode a ScalarValue oneof to a Python scalar (no JSON)."""
    kind = value.WhichOneof("kind")
    if kind == "string_value":
        return value.string_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        return value.double_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "uint_value":
        return value.uint_value
    return None


def _scalar_map_to_dict(proto_map) -> dict:
    return {k: _scalar_value_to_python(v) for k, v in proto_map.items()}


_INT64_MAX = (1 << 63) - 1
_INT64_MIN = -(1 << 63)
_UINT64_MAX = (1 << 64) - 1


def _python_to_scalar_value(value) -> Optional[docling_serve_types_pb2.ScalarValue]:
    """Encode a Python scalar as a ScalarValue; None for non-scalar values."""
    message = docling_serve_types_pb2.ScalarValue()
    if isinstance(value, bool):
        message.bool_value = value
    elif isinstance(value, int):
        if _INT64_MIN <= value <= _INT64_MAX:
            message.int_value = value
        elif 0 <= value <= _UINT64_MAX:
            message.uint_value = value
        else:
            return None
    elif isinstance(value, float):
        message.double_value = value
    elif isinstance(value, str):
        message.string_value = value
    else:
        return None
    return message


def _flatten_scalar_map(
    values: dict, out: dict[str, docling_serve_types_pb2.ScalarValue], prefix: str = ""
) -> None:
    """Flatten nested dicts / models / sequences into dotted-key scalars.

    Chunk metadata is ``dict[str, Any]`` upstream and today holds a
    ``DocumentOrigin`` model plus flags. Flattening keeps every leaf typed on
    the wire instead of stringifying the structure.
    """
    for key, value in values.items():
        path = f"{prefix}{key}"
        if value is None:
            continue
        if isinstance(value, BaseModel):
            _flatten_scalar_map(value.model_dump(), out, f"{path}.")
        elif isinstance(value, dict):
            _flatten_scalar_map(value, out, f"{path}.")
        elif isinstance(value, (list, tuple)):
            _flatten_scalar_map(
                {str(i): item for i, item in enumerate(value)}, out, f"{path}."
            )
        else:
            if isinstance(value, enum.Enum):
                value = value.value
            scalar = _python_to_scalar_value(value)
            if scalar is None:
                # Remaining leaves are URL / datetime style objects whose
                # canonical form is their text (matches Pydantic JSON mode).
                scalar = _python_to_scalar_value(str(value))
            out[path] = scalar


def _dict_to_scalar_map(
    values: Optional[dict],
) -> dict[str, docling_serve_types_pb2.ScalarValue]:
    out: dict[str, docling_serve_types_pb2.ScalarValue] = {}
    if values:
        _flatten_scalar_map(values, out)
    return out


def _map_picture_classification_labels(values) -> list[PictureClassificationLabel]:
    out: list[PictureClassificationLabel] = []
    for value in values:
        name = _enum_name(docling_serve_types_pb2.PictureClassificationLabel, value)
        if not name or name.endswith("_UNSPECIFIED"):
            continue
        member = name.removeprefix("PICTURE_CLASSIFICATION_LABEL_")
        try:
            out.append(PictureClassificationLabel[member])
        except KeyError:
            continue
    return out


def _map_vlm_engine_type(value: int) -> Optional[VlmEngineType]:
    name = _enum_name(docling_serve_types_pb2.VlmEngineType, value)
    if not name:
        return None
    mapping = {
        "VLM_ENGINE_TYPE_TRANSFORMERS": VlmEngineType.TRANSFORMERS,
        "VLM_ENGINE_TYPE_MLX": VlmEngineType.MLX,
        "VLM_ENGINE_TYPE_VLLM": VlmEngineType.VLLM,
        "VLM_ENGINE_TYPE_API": VlmEngineType.API,
        "VLM_ENGINE_TYPE_API_OLLAMA": VlmEngineType.API_OLLAMA,
        "VLM_ENGINE_TYPE_API_LMSTUDIO": VlmEngineType.API_LMSTUDIO,
        "VLM_ENGINE_TYPE_API_OPENAI": VlmEngineType.API_OPENAI,
        "VLM_ENGINE_TYPE_AUTO_INLINE": VlmEngineType.AUTO_INLINE,
    }
    return mapping.get(name)


def _to_service_account_info(proto) -> GoogleCloudStorageServiceAccountInfo:
    data = {
        "project_id": proto.project_id,
        "private_key_id": proto.private_key_id,
        "private_key": proto.private_key,
        "client_email": proto.client_email,
        "client_id": proto.client_id,
        "auth_uri": proto.auth_uri,
        "token_uri": proto.token_uri,
        "auth_provider_x509_cert_url": proto.auth_provider_x509_cert_url,
        "client_x509_cert_url": proto.client_x509_cert_url,
    }
    if proto.HasField("universe_domain"):
        data["universe_domain"] = proto.universe_domain
    return GoogleCloudStorageServiceAccountInfo.model_validate(data)


def _to_google_drive_credentials(proto) -> GoogleDriveCredentials:
    return GoogleDriveCredentials.model_validate(
        {
            "client_id": proto.client_id,
            "project_id": proto.project_id,
            "auth_uri": proto.auth_uri,
            "token_uri": proto.token_uri,
            "auth_provider_x509_cert_url": proto.auth_provider_x509_cert_url,
            "client_secret": proto.client_secret,
            "redirect_uris": list(proto.redirect_uris),
        }
    )


def _to_engine_model_config(proto) -> EngineModelConfig:
    data: dict = {}
    if proto.HasField("repo_id"):
        data["repo_id"] = proto.repo_id
    if proto.HasField("revision"):
        data["revision"] = proto.revision
    torch_dtype = _closed_string(proto, "torch_dtype", _TORCH_DTYPE_FROM_PROTO)
    if torch_dtype is not None:
        data["torch_dtype"] = torch_dtype
    if proto.extra_config:
        data["extra_config"] = _scalar_map_to_dict(proto.extra_config)
    if proto.HasField("min_engine_version"):
        data["min_engine_version"] = proto.min_engine_version
    return EngineModelConfig.model_validate(data)


def _to_api_model_config(proto) -> ApiModelConfig:
    data: dict = {}
    if proto.params:
        data["params"] = _scalar_map_to_dict(proto.params)
    if proto.HasField("timeout"):
        data["timeout"] = proto.timeout
    if proto.HasField("concurrency"):
        data["concurrency"] = proto.concurrency
    return ApiModelConfig.model_validate(data)


def _required_vlm_engine_type(value: int, field: str) -> VlmEngineType:
    engine = _map_vlm_engine_type(value)
    if engine is None:
        raise ValueError(f"{field} is unspecified or unknown ({value})")
    return engine


def _to_vlm_model_spec(proto) -> VlmModelSpec:
    data: dict = {
        "name": proto.name,
        "default_repo_id": proto.default_repo_id,
    }
    if proto.HasField("revision"):
        data["revision"] = proto.revision
    if proto.HasField("prompt"):
        data["prompt"] = proto.prompt
    _apply_response_format(data, proto, field_label="VlmModelSpec")
    if proto.supported_engines:
        # A dropped tag widens the restriction: no list means every engine.
        data["supported_engines"] = {
            _required_vlm_engine_type(value, "VlmModelSpec.supported_engines")
            for value in proto.supported_engines
        }
    if proto.engine_overrides:
        data["engine_overrides"] = {
            _required_vlm_engine_type(
                entry.engine_type, "VlmModelSpec.engine_overrides.engine_type"
            ): _to_engine_model_config(entry.config)
            for entry in proto.engine_overrides
        }
    if proto.api_overrides:
        data["api_overrides"] = {
            _required_vlm_engine_type(
                entry.engine_type, "VlmModelSpec.api_overrides.engine_type"
            ): _to_api_model_config(entry.config)
            for entry in proto.api_overrides
        }
    if proto.HasField("trust_remote_code"):
        data["trust_remote_code"] = proto.trust_remote_code
    if proto.stop_strings:
        data["stop_strings"] = list(proto.stop_strings)
    if proto.HasField("temperature"):
        data["temperature"] = proto.temperature
    if proto.HasField("max_new_tokens"):
        data["max_new_tokens"] = proto.max_new_tokens
    if proto.extra_generation_config:
        data["extra_generation_config"] = _scalar_map_to_dict(
            proto.extra_generation_config
        )
    return VlmModelSpec.model_validate(data)


def _to_base_vlm_engine_options(proto) -> BaseVlmEngineOptions:
    """Map engine options. trust_remote_code applies only to inline engines.

    Unset trust keeps ``BaseVlmEngineOptions`` so defaults do not change.
    A set flag instantiates the concrete inline subclass. API engines reject
    the flag. An unknown engine is rejected. An omitted engine means
    transformers, unless the flag is set.
    """
    engine = _map_vlm_engine_type(proto.engine_type)
    has_trust = proto.HasField("trust_remote_code")
    if engine is None:
        if has_trust:
            raise ValueError("trust_remote_code requires a known VLM engine_type")
        if proto.engine_type != docling_serve_types_pb2.VLM_ENGINE_TYPE_UNSPECIFIED:
            raise ValueError(f"VLM engine_type is unknown ({proto.engine_type})")
        return BaseVlmEngineOptions(engine_type=VlmEngineType.TRANSFORMERS)
    if not has_trust:
        return BaseVlmEngineOptions(engine_type=engine)
    if VlmEngineType.is_api_variant(engine):
        raise ValueError("trust_remote_code is not supported for API VLM engines")
    concrete = {
        VlmEngineType.AUTO_INLINE: AutoInlineVlmEngineOptions,
        VlmEngineType.TRANSFORMERS: TransformersVlmEngineOptions,
        VlmEngineType.MLX: MlxVlmEngineOptions,
        VlmEngineType.VLLM: VllmVlmEngineOptions,
    }.get(engine)
    if concrete is None:
        raise ValueError("trust_remote_code is not supported for this VLM engine")
    return concrete(trust_remote_code=proto.trust_remote_code)


def _to_vlm_convert_options(proto) -> VlmConvertOptions:
    data: dict = {
        "engine_options": _to_base_vlm_engine_options(proto.engine_options),
        "model_spec": _to_vlm_model_spec(proto.model_spec),
    }
    if proto.HasField("scale"):
        data["scale"] = proto.scale
    if proto.HasField("max_size"):
        data["max_size"] = proto.max_size
    if proto.HasField("batch_size"):
        data["batch_size"] = proto.batch_size
    if proto.HasField("force_backend_text"):
        data["force_backend_text"] = proto.force_backend_text
    if proto.HasField("nemotron_parse"):
        data["nemotron_parse"] = _to_nemotron_parse_options(proto.nemotron_parse)
    if proto.HasField("doclang"):
        data["doclang"] = _to_doclang_options(proto.doclang)
    return VlmConvertOptions.model_validate(data)


_DOCLANG_TASK_FROM_PROTO: dict[int, DocLangTask] = {
    number: DocLangTask(name.removeprefix("DOC_LANG_TASK_").lower())
    for name, number in docling_serve_types_pb2.DocLangTask.items()
    if number != 0
}


def _to_doclang_tasks(selection) -> list[DocLangTask]:
    """DocLangTaskSelection to DocLangOptions.tasks (never None, never empty).

    values and values_raw are mutually exclusive. An unspecified or unknown
    tag, and a raw name the installed docling does not know, are rejected.
    """
    values = list(selection.values)
    raw = list(selection.values_raw)
    if values and raw:
        raise ValueError(
            "doclang_tasks.values and doclang_tasks.values_raw are mutually exclusive"
        )
    if not values and not raw:
        raise ValueError(
            "doclang_tasks must name at least one task; omit doclang_tasks to "
            "convert the full page"
        )
    tasks: list[DocLangTask] = []
    for tag in values:
        task = _DOCLANG_TASK_FROM_PROTO.get(tag)
        if task is None:
            raise ValueError(f"doclang_tasks.values tag {tag} is not a known task")
        tasks.append(task)
    for name in raw:
        try:
            tasks.append(DocLangTask(name))
        except ValueError:
            raise ValueError(
                f"doclang_tasks.values_raw {name!r} is not a known DocLangTask"
            ) from None
    return tasks


def _to_doclang_options(proto) -> DocLangOptions:
    data: dict = {}
    if proto.HasField("doclang_tasks"):
        data["tasks"] = _to_doclang_tasks(proto.doclang_tasks)
    return DocLangOptions.model_validate(data)


_DOCLING_PARSE_ONLY_PDF_BACKEND_FIELDS: tuple[str, ...] = (
    "enforce_same_font",
    "do_char_normalization",
)


def to_pdf_backend_options(
    proto_options: Optional[docling_serve_types_pb2.ConvertDocumentOptions],
    *,
    pdf_backend: Optional[PdfBackend] = None,
) -> Optional[PdfBackendOptions]:
    """Validate and map ConvertDocumentOptions.pdf_backend_options to PdfBackendOptions.

    Returns ``None`` when omitted or when no scalar fields inside
    ``pdf_backend_options`` are set. Non-docling-parse backends (``pypdfium2``)
    reject explicit docling-parse-only fields even when equal to the library
    default.
    """
    if proto_options is None or not proto_options.HasField("pdf_backend_options"):
        return None
    proto = proto_options.pdf_backend_options

    effective_backend = pdf_backend
    if effective_backend is None and proto_options.HasField("pdf_backend"):
        effective_backend = _optional_tag(
            _map_pdf_backend,
            docling_serve_types_pb2.PdfBackend,
            proto_options.pdf_backend,
            "pdf_backend",
        )

    if effective_backend == PdfBackend.PYPDFIUM2:
        for field in _DOCLING_PARSE_ONLY_PDF_BACKEND_FIELDS:
            if proto.HasField(field):
                raise ValueError(
                    f"pdf_backend_options.{field} applies only to docling-parse "
                    "backends, not pypdfium2"
                )

    data: dict[str, object] = {}
    if proto.HasField("password"):
        data["password"] = proto.password
    for field in _DOCLING_PARSE_ONLY_PDF_BACKEND_FIELDS:
        if proto.HasField(field):
            data[field] = getattr(proto, field)

    if not data:
        return None
    return PdfBackendOptions.model_validate(data)


def _to_nemotron_parse_options(proto) -> NemotronParseOptions:
    data: dict = {}
    passes = _closed_string(proto, "passes", _NEMOTRON_PASSES_FROM_PROTO)
    if passes is not None:
        data["passes"] = passes
    regions = _closed_string(proto, "triple_regions", _NEMOTRON_REGIONS_FROM_PROTO)
    if regions is not None:
        data["triple_regions"] = regions
    if proto.HasField("crop_batch_size"):
        data["crop_batch_size"] = proto.crop_batch_size
    return NemotronParseOptions.model_validate(data)


def _to_picture_description_vlm_engine_options(
    proto,
) -> PictureDescriptionVlmEngineOptions:
    data: dict = {
        "engine_options": _to_base_vlm_engine_options(proto.engine_options),
        "model_spec": _to_vlm_model_spec(proto.model_spec),
    }
    if proto.HasField("batch_size"):
        data["batch_size"] = proto.batch_size
    if proto.HasField("scale"):
        data["scale"] = proto.scale
    if proto.HasField("picture_area_threshold"):
        data["picture_area_threshold"] = proto.picture_area_threshold
    if proto.classification_allow:
        data["classification_allow"] = _map_picture_classification_labels(
            proto.classification_allow
        )
    if proto.classification_deny:
        data["classification_deny"] = _map_picture_classification_labels(
            proto.classification_deny
        )
    if proto.HasField("classification_min_confidence"):
        data["classification_min_confidence"] = proto.classification_min_confidence
    if proto.HasField("prompt"):
        data["prompt"] = proto.prompt
    if proto.generation_config:
        data["generation_config"] = _scalar_map_to_dict(proto.generation_config)
    return PictureDescriptionVlmEngineOptions.model_validate(data)


def _to_code_formula_vlm_options(proto) -> CodeFormulaVlmOptions:
    data: dict = {
        "engine_options": _to_base_vlm_engine_options(proto.engine_options),
        "model_spec": _to_vlm_model_spec(proto.model_spec),
    }
    if proto.HasField("scale"):
        data["scale"] = proto.scale
    if proto.HasField("max_size"):
        data["max_size"] = proto.max_size
    if proto.HasField("extract_code"):
        data["extract_code"] = proto.extract_code
    if proto.HasField("extract_formulas"):
        data["extract_formulas"] = proto.extract_formulas
    if proto.HasField("expansion_factor"):
        data["expansion_factor"] = proto.expansion_factor
    if proto.HasField("stop_on_repetition"):
        data["stop_on_repetition"] = proto.stop_on_repetition
    return CodeFormulaVlmOptions.model_validate(data)


def _to_chart_extraction_vlm_engine_options(proto):  # noqa: C901
    from docling.datamodel.chart_extraction_options import (
        ChartExtractionOutputFormat,
        ChartExtractionVlmEngineOptions,
    )

    if (
        not proto.HasField("engine_options")
        or proto.engine_options.engine_type
        == docling_serve_types_pb2.VLM_ENGINE_TYPE_UNSPECIFIED
    ):
        raise ValueError(
            "chart_extraction_custom_config.engine_options.engine_type is required"
        )
    engine = _map_vlm_engine_type(proto.engine_options.engine_type)
    if engine is None:
        raise ValueError(
            "chart_extraction_custom_config.engine_options.engine_type is not a known engine"
        )
    if (
        not proto.HasField("model_spec")
        or not proto.model_spec.name
        or not proto.model_spec.default_repo_id
    ):
        raise ValueError(
            "chart_extraction_custom_config.model_spec requires name and default_repo_id"
        )
    data: dict = {
        "engine_options": _to_base_vlm_engine_options(proto.engine_options),
        "model_spec": _to_vlm_model_spec(proto.model_spec),
    }
    if proto.HasField("chart2csv"):
        data["chart2csv"] = proto.chart2csv
    if proto.HasField("chart2summary"):
        data["chart2summary"] = proto.chart2summary
    if proto.HasField("chart2code"):
        data["chart2code"] = proto.chart2code
    if proto.HasField("output_format"):
        if (
            proto.output_format
            == docling_serve_types_pb2.CHART_EXTRACTION_OUTPUT_FORMAT_UNSPECIFIED
        ):
            if not proto.output_format_raw:
                raise ValueError(
                    "chart_extraction_custom_config.output_format is unspecified"
                )
            data["output_format"] = proto.output_format_raw
        elif (
            proto.output_format
            == docling_serve_types_pb2.CHART_EXTRACTION_OUTPUT_FORMAT_GRANITE_VISION_CHARTS
        ):
            if proto.output_format_raw and proto.output_format_raw != (
                ChartExtractionOutputFormat.GRANITE_VISION_CHARTS.value
            ):
                raise ValueError(
                    "chart_extraction_custom_config.output_format and output_format_raw disagree"
                )
            data["output_format"] = ChartExtractionOutputFormat.GRANITE_VISION_CHARTS
        elif (
            proto.output_format
            == docling_serve_types_pb2.CHART_EXTRACTION_OUTPUT_FORMAT_GRANITE_VISION_CHART2CSV
        ):
            if proto.output_format_raw and proto.output_format_raw != (
                ChartExtractionOutputFormat.GRANITE_VISION_CHART2CSV.value
            ):
                raise ValueError(
                    "chart_extraction_custom_config.output_format and output_format_raw disagree"
                )
            data["output_format"] = ChartExtractionOutputFormat.GRANITE_VISION_CHART2CSV
        else:
            raise ValueError(
                "chart_extraction_custom_config.output_format is not a known format"
            )
    elif proto.output_format_raw:
        data["output_format"] = proto.output_format_raw
    if proto.HasField("use_natural_language_prompts"):
        data["use_natural_language_prompts"] = proto.use_natural_language_prompts
    if proto.HasField("scale"):
        if not proto.scale > 0:
            raise ValueError(
                "chart_extraction_custom_config.scale must be greater than 0"
            )
        data["scale"] = proto.scale
    return ChartExtractionVlmEngineOptions.model_validate(data)


def _to_vlm_model_local(proto) -> VlmModelLocal:
    data: dict = {}
    if proto.HasField("repo_id"):
        data["repo_id"] = proto.repo_id
    if proto.HasField("prompt"):
        data["prompt"] = proto.prompt
    if proto.HasField("scale"):
        data["scale"] = proto.scale
    _apply_response_format(data, proto, field_label="VlmModelLocal")
    if proto.HasField("inference_framework"):
        val = _optional_tag(
            _map_inference_framework,
            docling_serve_types_pb2.InferenceFramework,
            proto.inference_framework,
            "vlm_pipeline_model_local.inference_framework",
        )
        if val is not None:
            data["inference_framework"] = val
    if proto.HasField("transformers_model_type"):
        val = _optional_tag(
            _map_transformers_model_type,
            docling_serve_types_pb2.TransformersModelType,
            proto.transformers_model_type,
            "vlm_pipeline_model_local.transformers_model_type",
        )
        if val is not None:
            data["transformers_model_type"] = val
    if proto.extra_generation_config:
        data["extra_generation_config"] = _scalar_map_to_dict(
            proto.extra_generation_config
        )
    if proto.HasField("temperature"):
        data["temperature"] = proto.temperature
    return VlmModelLocal.model_validate(data)


def _to_vlm_model_api(proto) -> VlmModelApi:
    data: dict = {}
    if proto.HasField("url"):
        data["url"] = proto.url
    if proto.headers:
        data["headers"] = dict(proto.headers)
    if proto.params:
        data["params"] = _scalar_map_to_dict(proto.params)
    if proto.HasField("timeout"):
        data["timeout"] = proto.timeout
    if proto.HasField("concurrency"):
        data["concurrency"] = proto.concurrency
    if proto.HasField("prompt"):
        data["prompt"] = proto.prompt
    if proto.HasField("scale"):
        data["scale"] = proto.scale
    _apply_response_format(data, proto, field_label="VlmModelApi")
    if proto.HasField("temperature"):
        data["temperature"] = proto.temperature
    return VlmModelApi.model_validate(data)


def _s3_credential_fields(message, label: str) -> dict:
    """Both keys, or neither. A single key or an empty key is an error."""
    has_access = message.HasField("access_key")
    has_secret = message.HasField("secret_key")
    if has_access != has_secret:
        raise ValueError(
            f"{label}: access_key and secret_key must be provided together"
        )
    if not has_access:
        return {}
    if not message.access_key or not message.secret_key:
        raise ValueError(
            f"{label}: access_key and secret_key must be non-empty when set"
        )
    return {
        "access_key": message.access_key,
        "secret_key": message.secret_key,
    }


def to_task_sources(  # noqa: C901
    proto_sources: Iterable[docling_serve_types_pb2.Source],
):
    sources = []
    for i, source in enumerate(proto_sources):
        kind = source.WhichOneof("source")
        if kind == "file":
            file_src = source.file
            sources.append(
                FileSourceRequest(
                    base64_string=file_src.base64_string,
                    filename=file_src.filename,
                )
            )
        elif kind == "http":
            http_src = source.http
            sources.append(
                HttpSourceRequest(
                    url=http_src.url,
                    headers=dict(http_src.headers),
                )
            )
        elif kind == "s3":
            s3_src = source.s3
            data = {
                "endpoint": s3_src.endpoint,
                "bucket": s3_src.bucket,
            }
            if s3_src.HasField("key_prefix"):
                data["key_prefix"] = s3_src.key_prefix
            if s3_src.HasField("verify_ssl"):
                data["verify_ssl"] = s3_src.verify_ssl
            data.update(_s3_credential_fields(s3_src, "S3Source"))
            if s3_src.HasField("max_num_elements"):
                data["max_num_elements"] = s3_src.max_num_elements
            if s3_src.HasField("region"):
                data["region"] = s3_src.region
            sources.append(S3SourceRequest.model_validate(data))
        elif kind == "azure_blob":
            az = source.azure_blob
            data = {
                "account_name": az.account_name,
                "container": az.container,
                "connection_string": az.connection_string,
            }
            if az.HasField("blob_prefix"):
                data["blob_prefix"] = az.blob_prefix
            if az.HasField("max_num_elements"):
                data["max_num_elements"] = az.max_num_elements
            sources.append(AzureBlobSourceRequest.model_validate(data))
        elif kind == "google_cloud_storage":
            gcs = source.google_cloud_storage
            data = {"bucket": gcs.bucket}
            if gcs.HasField("key_prefix"):
                data["key_prefix"] = gcs.key_prefix
            if gcs.HasField("max_num_elements"):
                data["max_num_elements"] = gcs.max_num_elements
            if gcs.HasField("project"):
                data["project"] = gcs.project
            if gcs.HasField("service_account_key"):
                data["service_account_key"] = _to_service_account_info(
                    gcs.service_account_key
                )
            sources.append(GoogleCloudStorageSourceRequest.model_validate(data))
        elif kind == "google_drive":
            gd = source.google_drive
            data = {"path_id": gd.path_id}
            if gd.HasField("token_path"):
                data["token_path"] = gd.token_path
            if gd.HasField("refresh_token"):
                data["refresh_token"] = gd.refresh_token
            if gd.HasField("credentials_path"):
                data["credentials_path"] = gd.credentials_path
            if gd.HasField("credentials"):
                data["credentials"] = _to_google_drive_credentials(gd.credentials)
            sources.append(GoogleDriveSourceRequest.model_validate(data))
        elif kind == "generic":
            gen = source.generic
            payload = {"kind": gen.kind}
            payload.update(_scalar_map_to_dict(gen.attributes))
            sources.append(GenericSourceRequest.model_validate(payload))
        else:
            raise ValueError(
                f"Source at index {i} has no variant set "
                "(expected file, http, s3, azure_blob, google_cloud_storage, "
                "google_drive, or generic)."
            )
    return sources


def to_task_target(  # noqa: C901
    proto_target: Optional[docling_serve_types_pb2.Target],
):
    if proto_target is None:
        return InBodyTarget()
    kind = proto_target.WhichOneof("target")
    if kind == "zip":
        return ZipTarget()
    if kind == "put":
        return PutTarget(url=proto_target.put.url)
    if kind == "s3":
        s3_tgt = proto_target.s3
        data = {
            "endpoint": s3_tgt.endpoint,
            "bucket": s3_tgt.bucket,
        }
        if s3_tgt.HasField("key_prefix"):
            data["key_prefix"] = s3_tgt.key_prefix
        if s3_tgt.HasField("verify_ssl"):
            data["verify_ssl"] = s3_tgt.verify_ssl
        data.update(_s3_credential_fields(s3_tgt, "S3Target"))
        if s3_tgt.HasField("max_num_elements"):
            data["max_num_elements"] = s3_tgt.max_num_elements
        if s3_tgt.HasField("region"):
            data["region"] = s3_tgt.region
        return S3Target.model_validate(data)
    if kind == "presigned_url":
        return PresignedUrlTarget()
    if kind == "azure_blob":
        az = proto_target.azure_blob
        data = {
            "account_name": az.account_name,
            "container": az.container,
            "connection_string": az.connection_string,
        }
        if az.HasField("blob_prefix"):
            data["blob_prefix"] = az.blob_prefix
        if az.HasField("max_num_elements"):
            data["max_num_elements"] = az.max_num_elements
        return AzureBlobTarget.model_validate(data)
    if kind == "google_cloud_storage":
        gcs = proto_target.google_cloud_storage
        data = {"bucket": gcs.bucket}
        if gcs.HasField("key_prefix"):
            data["key_prefix"] = gcs.key_prefix
        if gcs.HasField("max_num_elements"):
            data["max_num_elements"] = gcs.max_num_elements
        if gcs.HasField("project"):
            data["project"] = gcs.project
        if gcs.HasField("service_account_key"):
            data["service_account_key"] = _to_service_account_info(
                gcs.service_account_key
            )
        return GoogleCloudStorageTarget.model_validate(data)
    if kind == "google_drive":
        gd = proto_target.google_drive
        data = {"path_id": gd.path_id}
        if gd.HasField("token_path"):
            data["token_path"] = gd.token_path
        if gd.HasField("refresh_token"):
            data["refresh_token"] = gd.refresh_token
        if gd.HasField("credentials_path"):
            data["credentials_path"] = gd.credentials_path
        if gd.HasField("credentials"):
            data["credentials"] = _to_google_drive_credentials(gd.credentials)
        return GoogleDriveTarget.model_validate(data)
    if kind == "generic":
        gen = proto_target.generic
        payload = {"kind": gen.kind}
        payload.update(_scalar_map_to_dict(gen.attributes))
        return GenericTargetRequest.model_validate(payload)
    return InBodyTarget()


def to_callbacks(
    proto_callbacks: Iterable[docling_serve_types_pb2.CallbackSpec],
) -> list[CallbackSpec]:
    callbacks: list[CallbackSpec] = []
    for spec in proto_callbacks:
        data: dict[str, object] = {"url": spec.url}
        if spec.headers:
            data["headers"] = dict(spec.headers)
        if spec.ca_cert:
            data["ca_cert"] = spec.ca_cert
        callbacks.append(CallbackSpec.model_validate(data))
    return callbacks


def to_batch_convert_request(
    proto: docling_serve_types_pb2.BatchConvertDocumentRequest,
) -> BatchConvertSourcesRequest:
    """Build the REST batch request model so policy validation is shared.

    Unlike the convert/chunk RPCs, batch goes through the Pydantic request
    model: ``BatchConvertSourcesRequest`` rejects inline sources and in-body
    targets itself, which is exactly the REST contract.
    """
    data: dict[str, object] = {
        "sources": to_task_sources(proto.sources),
        "options": to_convert_options(
            proto.options if proto.HasField("options") else None
        ),
    }
    if proto.HasField("target"):
        data["target"] = to_task_target(proto.target)
    if proto.targets:
        data["targets"] = [to_task_target(t) for t in proto.targets]
    if proto.callbacks:
        data["callbacks"] = to_callbacks(proto.callbacks)
    return BatchConvertSourcesRequest.model_validate(data)


def requested_output_formats(
    proto_options: Optional[docling_serve_types_pb2.ConvertDocumentOptions],
) -> set[OutputFormat]:
    if not proto_options or not proto_options.to_formats:
        return set()
    return set(
        _repeated_tags(
            _map_output_format,
            docling_serve_types_pb2.OutputFormat,
            proto_options.to_formats,
            "to_formats",
        )
    )


def caption_placement_from_options(
    proto_options: Optional[docling_serve_types_pb2.ConvertDocumentOptions],
):
    """Return the core CaptionPlacement when the request sets one.

    Unset keeps the engine markdown. UNSPECIFIED and unknown values fail.
    """
    if proto_options is None or not proto_options.HasField("caption_placement"):
        return None
    from docling_core.types.doc.base import CaptionPlacement

    value = proto_options.caption_placement
    if value == docling_serve_types_pb2.CAPTION_PLACEMENT_STANDARD:
        return CaptionPlacement.STANDARD
    if value == docling_serve_types_pb2.CAPTION_PLACEMENT_LAYOUT:
        return CaptionPlacement.LAYOUT
    raise ValueError("caption_placement is unspecified or unknown")


def to_convert_options(  # noqa: C901
    proto_options: Optional[docling_serve_types_pb2.ConvertDocumentOptions],
) -> ConvertDocumentsRequestOptions:
    data: dict[str, object] = {}
    if not proto_options:
        return ConvertDocumentsRequestOptions()

    if proto_options.from_formats:
        data["from_formats"] = _repeated_tags(
            _map_input_format,
            docling_serve_types_pb2.InputFormat,
            proto_options.from_formats,
            "from_formats",
        )

    if proto_options.to_formats:
        data["to_formats"] = _repeated_tags(
            _map_output_format,
            docling_serve_types_pb2.OutputFormat,
            proto_options.to_formats,
            "to_formats",
        )

    if proto_options.HasField("image_export_mode"):
        val = _optional_tag(
            _map_image_ref_mode,
            docling_serve_types_pb2.ImageRefMode,
            proto_options.image_export_mode,
            "image_export_mode",
        )
        if val is not None:
            data["image_export_mode"] = val

    if proto_options.HasField("do_ocr"):
        data["do_ocr"] = proto_options.do_ocr

    if proto_options.HasField("force_ocr"):
        data["force_ocr"] = proto_options.force_ocr

    if proto_options.HasField("pdf_backend"):
        val = _optional_tag(
            _map_pdf_backend,
            docling_serve_types_pb2.PdfBackend,
            proto_options.pdf_backend,
            "pdf_backend",
        )
        if val is not None:
            data["pdf_backend"] = val

    if proto_options.HasField("pdf_backend_options"):
        to_pdf_backend_options(
            proto_options,
            pdf_backend=data.get("pdf_backend"),  # type: ignore[arg-type]
        )

    if proto_options.HasField("table_mode"):
        val = _optional_tag(
            _map_table_mode,
            docling_serve_types_pb2.TableFormerMode,
            proto_options.table_mode,
            "table_mode",
        )
        if val is not None:
            data["table_mode"] = val

    if proto_options.HasField("table_cell_matching"):
        data["table_cell_matching"] = proto_options.table_cell_matching

    if proto_options.HasField("pipeline"):
        val = _map_pipeline(proto_options.pipeline)
        if val is not None:
            data["pipeline"] = val
        else:
            # A tag this proto knows but the installed engine lacks (e.g. NATIVE on
            # docling-slim < 2.126) must not fall through to the default pipeline.
            name = _enum_name(
                docling_serve_types_pb2.ProcessingPipeline, proto_options.pipeline
            )
            if name is not None:
                raise ValueError(
                    f"Pipeline {name} is not supported by the installed docling engine."
                )

    if proto_options.HasField("page_range"):
        span = proto_options.page_range
        data["page_range"] = (span.start, span.end)

    if proto_options.HasField("document_timeout"):
        data["document_timeout"] = proto_options.document_timeout

    if proto_options.HasField("abort_on_error"):
        data["abort_on_error"] = proto_options.abort_on_error

    if proto_options.HasField("do_table_structure"):
        data["do_table_structure"] = proto_options.do_table_structure

    if proto_options.HasField("include_images"):
        data["include_images"] = proto_options.include_images

    if proto_options.HasField("images_scale"):
        data["images_scale"] = proto_options.images_scale

    if proto_options.HasField("md_page_break_placeholder"):
        data["md_page_break_placeholder"] = proto_options.md_page_break_placeholder

    if proto_options.HasField("md_compact_tables"):
        data["md_compact_tables"] = proto_options.md_compact_tables

    if proto_options.HasField("do_code_enrichment"):
        data["do_code_enrichment"] = proto_options.do_code_enrichment

    if proto_options.HasField("do_formula_enrichment"):
        data["do_formula_enrichment"] = proto_options.do_formula_enrichment

    if proto_options.HasField("do_picture_classification"):
        data["do_picture_classification"] = proto_options.do_picture_classification

    if proto_options.HasField("do_picture_description"):
        data["do_picture_description"] = proto_options.do_picture_description

    if proto_options.HasField("picture_description_area_threshold"):
        data["picture_description_area_threshold"] = (
            proto_options.picture_description_area_threshold
        )

    if proto_options.HasField("picture_description_local"):
        local = proto_options.picture_description_local
        local_data = {"repo_id": local.repo_id}
        if local.HasField("prompt"):
            local_data["prompt"] = local.prompt
        if local.generation_config:
            local_data["generation_config"] = _scalar_map_to_dict(
                local.generation_config
            )
        if local.classification_allow:
            local_data["classification_allow"] = _map_picture_classification_labels(
                local.classification_allow
            )
        if local.classification_deny:
            local_data["classification_deny"] = _map_picture_classification_labels(
                local.classification_deny
            )
        if local.HasField("classification_min_confidence"):
            local_data["classification_min_confidence"] = (
                local.classification_min_confidence
            )
        data["picture_description_local"] = PictureDescriptionLocal.model_validate(
            local_data
        )

    if proto_options.HasField("picture_description_api"):
        api = proto_options.picture_description_api
        api_data = {"url": api.url}
        if api.headers:
            api_data["headers"] = dict(api.headers)
        if api.params:
            api_data["params"] = _scalar_map_to_dict(api.params)
        if api.HasField("timeout"):
            api_data["timeout"] = api.timeout
        if api.HasField("concurrency"):
            api_data["concurrency"] = api.concurrency
        if api.HasField("prompt"):
            api_data["prompt"] = api.prompt
        if api.classification_allow:
            api_data["classification_allow"] = _map_picture_classification_labels(
                api.classification_allow
            )
        if api.classification_deny:
            api_data["classification_deny"] = _map_picture_classification_labels(
                api.classification_deny
            )
        if api.HasField("classification_min_confidence"):
            api_data["classification_min_confidence"] = (
                api.classification_min_confidence
            )
        data["picture_description_api"] = PictureDescriptionApi.model_validate(api_data)

    if proto_options.HasField("vlm_pipeline_model"):
        val = _optional_tag(
            _map_vlm_model_type,
            docling_serve_types_pb2.VlmModelType,
            proto_options.vlm_pipeline_model,
            "vlm_pipeline_model",
        )
        if val is not None:
            data["vlm_pipeline_model"] = val

    if proto_options.HasField("vlm_pipeline_model_local"):
        data["vlm_pipeline_model_local"] = _to_vlm_model_local(
            proto_options.vlm_pipeline_model_local
        )

    if proto_options.HasField("vlm_pipeline_model_api"):
        data["vlm_pipeline_model_api"] = _to_vlm_model_api(
            proto_options.vlm_pipeline_model_api
        )

    if proto_options.HasField("do_chart_extraction"):
        data["do_chart_extraction"] = proto_options.do_chart_extraction

    for preset_field in (
        "vlm_pipeline_preset",
        "picture_description_preset",
        "code_formula_preset",
    ):
        preset_id = _preset_from_proto(proto_options, preset_field)
        if preset_id is not None:
            data[preset_field] = preset_id

    if proto_options.HasField("vlm_pipeline_custom_config"):
        data["vlm_pipeline_custom_config"] = _to_vlm_convert_options(
            proto_options.vlm_pipeline_custom_config
        )

    if proto_options.HasField("picture_description_custom_config"):
        data["picture_description_custom_config"] = (
            _to_picture_description_vlm_engine_options(
                proto_options.picture_description_custom_config
            )
        )

    if proto_options.HasField("code_formula_custom_config"):
        data["code_formula_custom_config"] = _to_code_formula_vlm_options(
            proto_options.code_formula_custom_config
        )

    has_chart_preset = _has_preset(proto_options, "chart_extraction_preset")
    has_chart_config = proto_options.HasField("chart_extraction_custom_config")
    if has_chart_preset and has_chart_config:
        raise ValueError(
            "Cannot specify both chart_extraction_preset and "
            "chart_extraction_custom_config."
        )
    if has_chart_preset:
        chart_preset = _preset_from_proto(proto_options, "chart_extraction_preset")
        if not chart_preset:
            raise ValueError("chart_extraction_preset is empty")
        data["chart_extraction_preset"] = chart_preset
    if has_chart_config:
        data["chart_extraction_custom_config"] = (
            _to_chart_extraction_vlm_engine_options(
                proto_options.chart_extraction_custom_config
            )
        )

    if proto_options.table_structure_custom_config:
        data["table_structure_custom_config"] = _scalar_map_to_dict(
            proto_options.table_structure_custom_config
        )

    if proto_options.layout_custom_config:
        data["layout_custom_config"] = _scalar_map_to_dict(
            proto_options.layout_custom_config
        )

    ocr_engine = None
    if proto_options.HasField("ocr_engine"):
        ocr_engine = _optional_tag(
            _map_ocr_engine,
            docling_serve_types_pb2.OcrEngine,
            proto_options.ocr_engine,
            "ocr_engine",
        )
    ocr_preset = _preset_from_proto(proto_options, "ocr_preset")
    ocr_custom = (
        _scalar_map_to_dict(proto_options.ocr_custom_config)
        if proto_options.ocr_custom_config
        else {}
    )
    if not apply_typed_ocr_options(
        proto_options,
        data,
        ocr_custom,
        ocr_engine=ocr_engine,
        ocr_lang=list(proto_options.ocr_lang),
        ocr_preset=ocr_preset,
    ):
        if ocr_engine is not None:
            data["ocr_engine"] = ocr_engine
        if proto_options.ocr_lang:
            data["ocr_lang"] = list(proto_options.ocr_lang)
        if ocr_preset is not None:
            data["ocr_preset"] = ocr_preset
        if ocr_custom:
            data["ocr_custom_config"] = ocr_custom

    for preset_field in (
        "table_structure_preset",
        "layout_preset",
        "picture_classification_preset",
        "asr_preset",
    ):
        preset_id = _preset_from_proto(proto_options, preset_field)
        if preset_id is not None:
            data[preset_field] = preset_id

    if proto_options.picture_classification_custom_config:
        data["picture_classification_custom_config"] = _scalar_map_to_dict(
            proto_options.picture_classification_custom_config
        )

    if proto_options.HasField("include_page_images"):
        data["include_page_images"] = proto_options.include_page_images

    if proto_options.HasField("do_pdf_heading_hierarchy"):
        data["do_pdf_heading_hierarchy"] = proto_options.do_pdf_heading_hierarchy

    if proto_options.HasField("pdf_heading_hierarchy_options"):
        data["pdf_heading_hierarchy_options"] = _to_heading_hierarchy_options(
            proto_options.pdf_heading_hierarchy_options
        )

    chunking_preset = _preset_from_proto(proto_options, "chunking_preset")
    if chunking_preset is not None:
        data["chunking_preset"] = chunking_preset

    chunking_arm = proto_options.WhichOneof("chunking_options")
    if chunking_arm == "hierarchical_chunking":
        data["chunking_options"] = to_hierarchical_chunk_options(
            proto_options.hierarchical_chunking
        )
    elif chunking_arm == "hybrid_chunking":
        data["chunking_options"] = to_hybrid_chunk_options(
            proto_options.hybrid_chunking
        )

    known = set(ConvertDocumentsRequestOptions.model_fields)
    return ConvertDocumentsRequestOptions.model_validate(
        {key: value for key, value in data.items() if key in known}
    )


def _numbering_schemes_from_proto(proto) -> list[str]:
    """Map numbering_schemes plus numbering_schemes_raw to family ids.

    Enum tags are the typed path. An unknown tag keeps the raw string at the
    same index. Raw alone is the whole list, including schemes this enum does
    not name.
    """
    tags = list(proto.numbering_schemes)
    raws = list(proto.numbering_schemes_raw)
    if not tags:
        return raws
    schemes: list[str] = []
    for index, tag in enumerate(tags):
        if tag == 0:
            raise ValueError("numbering_schemes contains UNSPECIFIED")
        mapped = _NUMBERING_SCHEME_FROM_PROTO.get(tag)
        companion = raws[index] if index < len(raws) else ""
        if mapped is None:
            if companion:
                schemes.append(companion)
                continue
            raise ValueError(
                f"numbering_schemes tag {tag} is unknown and "
                "numbering_schemes_raw has no companion"
            )
        if companion and companion != mapped:
            raise ValueError("numbering_schemes and numbering_schemes_raw disagree")
        schemes.append(mapped)
    if len(raws) > len(tags):
        raise ValueError("numbering_schemes_raw is longer than numbering_schemes")
    return schemes


def _numbering_keywords_from_proto(proto) -> dict[str, list[str]]:
    """Map numbering_keywords to the Pydantic family -> words dict.

    A family is one of the keyword families, or a name also present in
    numbering_schemes. Numeral schemes are rejected. An empty family, an
    empty word, a repeated family, or the same word in two families is an
    error. An empty list is the model default and is not passed through.
    """
    if not proto.numbering_keywords:
        return {}
    schemes = set(_numbering_schemes_from_proto(proto))
    allowed = set(NUMBERING_KEYWORD_FAMILIES) | schemes
    reserved = {*NUMBERING_NUMERAL_SCHEMES, "dotted"}
    owner: dict[str, str] = {}
    cleaned: dict[str, list[str]] = {}
    for entry in proto.numbering_keywords:
        family = entry.family
        if not family.strip():
            raise ValueError("numbering_keywords has an empty family name")
        if family in reserved:
            raise ValueError(
                f"numbering_keywords cannot add words to the numeral scheme {family!r}"
            )
        if family not in allowed:
            raise ValueError(
                f"numbering_keywords family {family!r} must be one of "
                f"{', '.join(NUMBERING_KEYWORD_FAMILIES)} "
                "or listed in numbering_schemes"
            )
        if family in cleaned:
            raise ValueError(
                f"numbering_keywords lists the family {family!r} more than once"
            )
        words = [word.strip() for word in entry.words]
        for word in words:
            if not word:
                raise ValueError(
                    f"numbering_keywords[{family!r}] contains an empty word"
                )
            key = unicodedata.normalize("NFC", word).casefold()
            previous = owner.get(key)
            if previous is not None and previous != family:
                raise ValueError(
                    f"numbering_keywords lists {word!r} in the families "
                    f"{previous!r} and {family!r}"
                )
            owner[key] = family
        cleaned[family] = words
    return cleaned


def _numbering_number_words_from_proto(proto) -> list[str]:
    words = [word.strip() for word in proto.numbering_number_words]
    if any(not word for word in words):
        raise ValueError("numbering_number_words contains an empty word")
    return words


def _to_heading_hierarchy_options(
    proto: docling_serve_types_pb2.HeadingHierarchyOptions,
) -> HeadingHierarchyOptions:
    data: dict[str, object] = {}
    if proto.HasField("enabled"):
        data["enabled"] = proto.enabled
    if proto.HasField("use_bookmarks"):
        data["use_bookmarks"] = proto.use_bookmarks
    if proto.HasField("use_numbering"):
        data["use_numbering"] = proto.use_numbering
    if proto.HasField("use_style"):
        data["use_style"] = proto.use_style
    numbering_schemes = _numbering_schemes_from_proto(proto)
    if numbering_schemes:
        data["numbering_schemes"] = numbering_schemes
    if proto.HasField("max_level"):
        data["max_level"] = proto.max_level
    if proto.HasField("bookmark_match_threshold"):
        data["bookmark_match_threshold"] = proto.bookmark_match_threshold
    if proto.HasField("use_font_style"):
        data["use_font_style"] = proto.use_font_style
    if proto.HasField("style_size_tolerance"):
        data["style_size_tolerance"] = proto.style_size_tolerance
    keywords = _numbering_keywords_from_proto(proto)
    if keywords:
        data["numbering_keywords"] = keywords
    number_words = _numbering_number_words_from_proto(proto)
    if number_words:
        data["numbering_number_words"] = number_words
    known = set(HeadingHierarchyOptions.model_fields)
    unknown = sorted(key for key in data if key not in known)
    if unknown:
        raise ValueError(
            "installed HeadingHierarchyOptions does not accept " + ", ".join(unknown)
        )
    return HeadingHierarchyOptions.model_validate(data)


def to_hierarchical_chunk_options(
    proto_options: Optional[docling_serve_types_pb2.HierarchicalChunkerOptions],
) -> HierarchicalChunkerOptions:
    if not proto_options:
        return HierarchicalChunkerOptions()
    data: dict[str, object] = {
        "use_markdown_tables": proto_options.use_markdown_tables,
        "include_raw_text": proto_options.include_raw_text,
    }
    if proto_options.HasField("use_markdown_images"):
        data["use_markdown_images"] = proto_options.use_markdown_images
    if proto_options.HasField("image_placeholder"):
        data["image_placeholder"] = proto_options.image_placeholder
    return HierarchicalChunkerOptions(**data)


def to_hybrid_chunk_options(
    proto_options: Optional[docling_serve_types_pb2.HybridChunkerOptions],
) -> HybridChunkerOptions:
    if not proto_options:
        return HybridChunkerOptions()
    data: dict[str, object] = {
        "use_markdown_tables": proto_options.use_markdown_tables,
        "include_raw_text": proto_options.include_raw_text,
    }
    if proto_options.HasField("max_tokens"):
        data["max_tokens"] = proto_options.max_tokens
    if proto_options.HasField("tokenizer"):
        data["tokenizer"] = proto_options.tokenizer
    if proto_options.HasField("merge_peers"):
        data["merge_peers"] = proto_options.merge_peers
    if proto_options.HasField("use_markdown_images"):
        data["use_markdown_images"] = proto_options.use_markdown_images
    if proto_options.HasField("image_placeholder"):
        data["image_placeholder"] = proto_options.image_placeholder
    return HybridChunkerOptions(**data)


# -------------------- Python domain -> Proto --------------------


def _docling_document_to_proto(doc) -> docling_document_pb2.DoclingDocument:
    return docling_document_to_proto(doc)


_COMPONENT_TYPE_TO_PROTO = {
    "document_backend": (
        docling_serve_types_pb2.DoclingComponentType.DOCLING_COMPONENT_TYPE_DOCUMENT_BACKEND
    ),
    "model": docling_serve_types_pb2.DoclingComponentType.DOCLING_COMPONENT_TYPE_MODEL,
    "doc_assembler": (
        docling_serve_types_pb2.DoclingComponentType.DOCLING_COMPONENT_TYPE_DOC_ASSEMBLER
    ),
    "user_input": (
        docling_serve_types_pb2.DoclingComponentType.DOCLING_COMPONENT_TYPE_USER_INPUT
    ),
    "pipeline": (
        docling_serve_types_pb2.DoclingComponentType.DOCLING_COMPONENT_TYPE_PIPELINE
    ),
}

_CONVERSION_STATUS_TO_PROTO = {
    "pending": docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_PENDING,
    "started": docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_STARTED,
    "failure": docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_FAILURE,
    "success": docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_SUCCESS,
    "partial_success": (
        docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_PARTIAL_SUCCESS
    ),
    "skipped": docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_SKIPPED,
}


def _conversion_status_enum_and_raw(status) -> tuple[int, Optional[str]]:
    """Map a docling ConversionStatus (or string) to proto enum + raw fallback.

    Follows the *_raw discriminator contract: a recognized value sets only the
    enum tag; an unrecognized value sets UNSPECIFIED and carries the original
    string in the raw companion.
    """
    value = getattr(status, "value", status)
    value = str(value)
    enum_val = _CONVERSION_STATUS_TO_PROTO.get(value)
    if enum_val is None:
        return (
            docling_serve_types_pb2.ConversionStatus.CONVERSION_STATUS_UNSPECIFIED,
            value,
        )
    return enum_val, None


def _error_item_to_proto(error) -> docling_serve_types_pb2.ErrorItem:
    component = getattr(error.component_type, "value", error.component_type)
    component = str(component)
    message = docling_serve_types_pb2.ErrorItem(
        error_message=error.error_message,
        module_name=error.module_name,
    )
    enum_val = _COMPONENT_TYPE_TO_PROTO.get(component)
    if enum_val is None:
        message.component_type_raw = component
    else:
        message.component_type = enum_val
    # ErrorItem.category / page_no were added upstream in docling; older
    # engines may still emit items without them.
    category = getattr(error, "category", None)
    if category is not None:
        message.category, category_raw = _enum_and_raw(
            category, _FAILURE_CATEGORY_TO_PROTO
        )
        if category_raw is not None:
            message.category_raw = category_raw
    page_no = getattr(error, "page_no", None)
    if page_no is not None:
        message.page_no = page_no
    return message


def _timings_to_proto(timings: dict[str, ProfilingItem]) -> dict[str, float]:
    return {key: item.total() for key, item in timings.items()}


def _profiling_item_to_proto(
    item: ProfilingItem,
) -> docling_serve_types_pb2.ProfilingItem:
    scope_text = str(
        item.scope.value if isinstance(item.scope, enum.Enum) else item.scope
    )
    scope_map = {
        "page": docling_serve_types_pb2.ProfilingScope.PROFILING_SCOPE_PAGE,
        "document": docling_serve_types_pb2.ProfilingScope.PROFILING_SCOPE_DOCUMENT,
    }
    scope_tag = scope_map.get(scope_text)
    message = docling_serve_types_pb2.ProfilingItem(
        count=int(item.count),
        times=list(item.times or []),
        start_timestamps=[
            ts.isoformat().replace("+00:00", "Z")
            if hasattr(ts, "isoformat")
            else str(ts)
            for ts in (item.start_timestamps or [])
        ],
    )
    if scope_tag is not None:
        message.scope = scope_tag
    else:
        message.scope_raw = scope_text
    return message


def _profiling_to_proto(
    timings: dict[str, ProfilingItem],
) -> dict[str, docling_serve_types_pb2.ProfilingItem]:
    return {key: _profiling_item_to_proto(item) for key, item in timings.items()}


def _enum_and_raw(
    value: enum.Enum | str, mapping: dict[str, int]
) -> tuple[int, Optional[str]]:
    """Generic *_raw contract: known value -> enum tag; unknown -> (0, raw)."""
    text = str(value.value if isinstance(value, enum.Enum) else value)
    tag = mapping.get(text)
    if tag is None:
        return 0, text
    return tag, None


_QUALITY_GRADE_TO_PROTO = {
    QualityGrade.POOR.value: docling_serve_types_pb2.QualityGrade.QUALITY_GRADE_POOR,
    QualityGrade.FAIR.value: docling_serve_types_pb2.QualityGrade.QUALITY_GRADE_FAIR,
    QualityGrade.GOOD.value: docling_serve_types_pb2.QualityGrade.QUALITY_GRADE_GOOD,
    QualityGrade.EXCELLENT.value: (
        docling_serve_types_pb2.QualityGrade.QUALITY_GRADE_EXCELLENT
    ),
    # Pydantic's explicit "unspecified" member is the proto zero value.
    QualityGrade.UNSPECIFIED.value: (
        docling_serve_types_pb2.QualityGrade.QUALITY_GRADE_UNSPECIFIED
    ),
}

_FAILURE_CATEGORY_TO_PROTO = {
    member.value: getattr(
        docling_serve_types_pb2.FailureCategory, f"FAILURE_CATEGORY_{member.name}"
    )
    for member in FailureCategory
}

_FAILURE_PHASE_TO_PROTO = {
    member.value: getattr(
        docling_serve_types_pb2.FailurePhase, f"FAILURE_PHASE_{member.name}"
    )
    for member in FailurePhase
}

_ARTIFACT_TYPE_TO_PROTO = {
    "json": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_JSON,
    "html": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_HTML,
    "markdown": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_MARKDOWN,
    "text": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_TEXT,
    "doctags": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_DOCTAGS,
    "doclang": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_DOCLANG,
    "dclx": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_DCLX,
    "resource_bundle": (
        docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_RESOURCE_BUNDLE
    ),
    "chunks": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_CHUNKS,
    "extraction": docling_serve_types_pb2.ArtifactType.ARTIFACT_TYPE_EXTRACTION,
}

_TASK_TYPE_TO_PROTO = {
    TaskType.CONVERT.value: docling_serve_types_pb2.TaskType.TASK_TYPE_CONVERT,
    TaskType.CHUNK.value: docling_serve_types_pb2.TaskType.TASK_TYPE_CHUNK,
    TaskType.EXTRACT.value: docling_serve_types_pb2.TaskType.TASK_TYPE_EXTRACT,
}


def confidence_to_proto(
    scores: ConfidenceScores,
) -> docling_serve_types_pb2.ConfidenceScores:
    message = docling_serve_types_pb2.ConfidenceScores()
    for name in (
        "parse_score",
        "layout_score",
        "table_score",
        "ocr_score",
        "mean_score",
        "low_score",
    ):
        value = getattr(scores, name)
        if value is not None:
            setattr(message, name, value)
    message.mean_grade, mean_raw = _enum_and_raw(
        scores.mean_grade, _QUALITY_GRADE_TO_PROTO
    )
    if mean_raw is not None:
        message.mean_grade_raw = mean_raw
    message.low_grade, low_raw = _enum_and_raw(
        scores.low_grade, _QUALITY_GRADE_TO_PROTO
    )
    if low_raw is not None:
        message.low_grade_raw = low_raw
    # docling 2.140: per-page snapshots. None and {} both mean "no page
    # scores" and share the empty map (proto has no null map).
    for page_no, page_scores in (scores.pages or {}).items():
        message.pages[page_no].CopyFrom(confidence_to_proto(page_scores))
    return message


_QUALITY_GRADE_FROM_PROTO = {
    tag: value for value, tag in _QUALITY_GRADE_TO_PROTO.items()
}


def _quality_grade_from_proto(tag: int, raw: Optional[str], field: str) -> QualityGrade:
    """Inverse of the *_raw contract for QualityGrade.

    A known tag wins. An unknown non-zero tag keeps ``raw`` when that string is
    a grade this build knows. A grade this build does not know is a ValueError
    that names the raw string. It is not a KeyError on the tag.
    """
    if tag != 0:
        value = _QUALITY_GRADE_FROM_PROTO.get(tag)
        if value is None:
            if raw:
                try:
                    return QualityGrade(raw)
                except ValueError as exc:
                    raise ValueError(
                        f"ConfidenceScores.{field} tag {tag} is unknown and "
                        f"{field}_raw={raw!r} is not a QualityGrade"
                    ) from exc
            raise ValueError(
                f"ConfidenceScores.{field} tag {tag} is unknown and "
                f"{field}_raw is absent"
            )
        if raw is not None and raw != value:
            raise ValueError(f"ConfidenceScores.{field} and {field}_raw disagree")
        return QualityGrade(value)
    if raw:
        try:
            return QualityGrade(raw)
        except ValueError as exc:
            raise ValueError(
                f"ConfidenceScores.{field}_raw={raw!r} is not a QualityGrade"
            ) from exc
    return QualityGrade.UNSPECIFIED


def confidence_from_proto(
    message: docling_serve_types_pb2.ConfidenceScores,
) -> ConfidenceScores:
    """Proto -> Pydantic ConfidenceScores (the inverse of confidence_to_proto)."""
    scores: dict[str, float] = {}
    for name in (
        "parse_score",
        "layout_score",
        "table_score",
        "ocr_score",
        "mean_score",
        "low_score",
    ):
        if message.HasField(name):
            scores[name] = getattr(message, name)
    return ConfidenceScores(
        **scores,
        mean_grade=_quality_grade_from_proto(
            message.mean_grade,
            message.mean_grade_raw if message.HasField("mean_grade_raw") else None,
            "mean_grade",
        ),
        low_grade=_quality_grade_from_proto(
            message.low_grade,
            message.low_grade_raw if message.HasField("low_grade_raw") else None,
            "low_grade",
        ),
        pages={
            page_no: confidence_from_proto(page)
            for page_no, page in message.pages.items()
        },
    )


def public_failure_to_proto(
    failure: PublicFailureInfo,
) -> docling_serve_types_pb2.PublicFailureInfo:
    message = docling_serve_types_pb2.PublicFailureInfo(
        message=failure.message,
        retryable=failure.retryable,
        details=dict(failure.details),
    )
    message.category, category_raw = _enum_and_raw(
        failure.category, _FAILURE_CATEGORY_TO_PROTO
    )
    if category_raw is not None:
        message.category_raw = category_raw
    message.phase, phase_raw = _enum_and_raw(failure.phase, _FAILURE_PHASE_TO_PROTO)
    if phase_raw is not None:
        message.phase_raw = phase_raw
    return message


def artifact_ref_to_proto(ref: ArtifactRef) -> docling_serve_types_pb2.ArtifactRef:
    message = docling_serve_types_pb2.ArtifactRef(
        mime_type=ref.mime_type,
        uri=str(ref.uri),
    )
    message.artifact_type, raw = _enum_and_raw(
        ref.artifact_type, _ARTIFACT_TYPE_TO_PROTO
    )
    if raw is not None:
        message.artifact_type_raw = raw
    if ref.url_expires_at is not None:
        message.url_expires_at = ref.url_expires_at.isoformat()
    return message


def document_artifact_item_to_proto(
    item: DocumentArtifactItem,
) -> docling_serve_types_pb2.DocumentArtifactItem:
    status_enum, status_raw = _conversion_status_enum_and_raw(item.status)
    message = docling_serve_types_pb2.DocumentArtifactItem(
        source_index=item.source_index,
        source_uri=item.source_uri,
        filename=item.filename,
        status=status_enum,
        errors=[_error_item_to_proto(err) for err in item.errors],
        timings=_timings_to_proto(item.timings),
        profiling=_profiling_to_proto(item.timings),
        artifacts=[artifact_ref_to_proto(ref) for ref in item.artifacts],
    )
    if status_raw is not None:
        message.status_raw = status_raw
    if item.confidence is not None:
        message.confidence.CopyFrom(confidence_to_proto(item.confidence))
    return message


def _json_export(doc, target_document_version: Optional[str]) -> str:
    """JSON export, down-projected when a target schema version is set.

    A projected dict is serialized as-is. Revalidating it as DoclingDocument
    would put the current schema version back.
    """
    projected = project_document_dict(doc.json_content, target_document_version)
    if projected is None:
        return doc.json_content.model_dump_json()
    return json.dumps(projected, ensure_ascii=False)


def _build_exports(  # noqa: C901
    doc,
    requested_formats: Optional[set[OutputFormat]],
    caption_placement=None,
    target_document_version: Optional[str] = None,
) -> Optional[docling_serve_types_pb2.DocumentExports]:
    def wants(fmt: OutputFormat) -> bool:
        return requested_formats is None or fmt in requested_formats

    exports = docling_serve_types_pb2.DocumentExports()
    has_any = False

    if wants(OutputFormat.JSON) and doc.json_content is not None:
        exports.json = _json_export(doc, target_document_version)
        has_any = True
    if wants(OutputFormat.MARKDOWN):
        if caption_placement is not None:
            if doc.json_content is None:
                raise ValueError(
                    "caption_placement requires the DoclingDocument; "
                    "json_content is missing"
                )
            exports.md = doc.json_content.export_to_markdown(
                caption_placement=caption_placement
            )
            has_any = True
        elif doc.md_content is not None:
            exports.md = doc.md_content
            has_any = True
    if wants(OutputFormat.HTML) and doc.html_content is not None:
        exports.html = doc.html_content
        has_any = True
    if wants(OutputFormat.TEXT) and doc.text_content is not None:
        exports.text = doc.text_content
        has_any = True
    if wants(OutputFormat.DOCTAGS) and doc.doctags_content is not None:
        exports.doctags = doc.doctags_content
        has_any = True
    if wants(OutputFormat.DOCLANG) and doc.doclang_content is not None:
        exports.doclang = doc.doclang_content
        has_any = True
    # ExportDocumentResponse has no latex/yaml/vtt/html_split slots (jobkit
    # in-body model); REST artifact targets write those formats to disk, and
    # for in-body gRPC we serialize on demand from the DoclingDocument.
    if wants(OutputFormat.LATEX) and doc.json_content is not None:
        from docling_core.transforms.serializer.latex import LaTeXDocSerializer

        exports.latex = LaTeXDocSerializer(doc=doc.json_content).serialize().text
        has_any = True
    if wants(OutputFormat.YAML) and doc.json_content is not None:
        from io import StringIO

        import yaml

        stream = StringIO()
        yaml.dump(
            doc.json_content.export_to_dict(),
            stream,
            default_flow_style=False,
        )
        exports.yaml = stream.getvalue()
        has_any = True
    if wants(OutputFormat.VTT) and doc.json_content is not None:
        exports.vtt = doc.json_content.export_to_vtt()
        has_any = True
    if wants(OutputFormat.HTML_SPLIT_PAGE) and doc.json_content is not None:
        exports.html_split_page = doc.json_content.export_to_html(split_page_view=True)
        has_any = True
    if wants(OutputFormat.DCLX) and doc.json_content is not None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as staging:
            archive = Path(staging) / "document.dclx"
            doc.json_content.save_as_doclang_archive(archive)
            exports.dclx = archive.read_bytes()
            has_any = True

    return exports if has_any else None


def export_document_to_proto(
    doc,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
    target_document_version: Optional[str] = None,
) -> docling_serve_types_pb2.ExportDocumentResponse:
    message = docling_serve_types_pb2.ExportDocumentResponse(filename=doc.filename)
    # doc.json_content is the live Pydantic DoclingDocument object (not a JSON string).
    # It's named "json_content" in docling_jobkit because REST serializes it as JSON.
    # For gRPC, we convert it field-by-field into the native protobuf representation.
    # target_document_version projects only the JSON export, not message.doc.
    if doc.json_content is not None:
        message.doc.CopyFrom(_docling_document_to_proto(doc.json_content))
    exports = _build_exports(
        doc,
        requested_formats,
        caption_placement=caption_placement,
        target_document_version=target_document_version,
    )
    if exports is not None:
        message.exports.CopyFrom(exports)
    return message


def document_response_to_proto(
    doc,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
    target_document_version: Optional[str] = None,
) -> docling_serve_types_pb2.DocumentResponse:
    message = docling_serve_types_pb2.DocumentResponse(filename=doc.filename)
    # See export_document_to_proto for why this field is called json_content.
    if doc.json_content is not None:
        message.doc.CopyFrom(_docling_document_to_proto(doc.json_content))
    exports = _build_exports(
        doc,
        requested_formats,
        caption_placement=caption_placement,
        target_document_version=target_document_version,
    )
    if exports is not None:
        message.exports.CopyFrom(exports)
    return message


def convert_result_to_proto(
    result: DocumentResultItem,
    processing_time: float,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
    target_document_version: Optional[str] = None,
) -> docling_serve_types_pb2.ConvertDocumentResponse:
    status_enum, status_raw = _conversion_status_enum_and_raw(result.status)
    response = docling_serve_types_pb2.ConvertDocumentResponse(
        document=document_response_to_proto(
            result.document,
            requested_formats,
            caption_placement=caption_placement,
            target_document_version=target_document_version,
        ),
        errors=[_error_item_to_proto(err) for err in result.errors],
        processing_time=processing_time,
        status=status_enum,
        timings=_timings_to_proto(result.timings),
        profiling=_profiling_to_proto(result.timings),
    )
    if status_raw is not None:
        response.status_raw = status_raw
    if result.confidence is not None:
        response.confidence.CopyFrom(confidence_to_proto(result.confidence))
    return response


def zip_result_to_proto(
    result: ZipArchiveResult,
) -> docling_serve_types_pb2.ZipArchiveResult:
    message = docling_serve_types_pb2.ZipArchiveResult(content=result.content)
    # Copy only a filename the caller set. None stays unset. "" is a real name.
    if "filename" in result.model_fields_set and result.filename is not None:
        message.filename = result.filename
    return message


def remote_target_result_to_proto(
    task_result: DoclingTaskResult,
) -> docling_serve_types_pb2.RemoteTargetResult:
    return docling_serve_types_pb2.RemoteTargetResult(
        processing_time=task_result.processing_time,
        num_converted=task_result.num_converted,
        num_succeeded=task_result.num_succeeded,
        num_partially_succeeded=task_result.num_partially_succeeded,
        num_failed=task_result.num_failed,
    )


def presigned_result_to_proto(
    task_result: DoclingTaskResult,
) -> docling_serve_types_pb2.PresignedArtifactResult:
    result = task_result.result
    assert isinstance(result, PresignedArtifactResult)
    return docling_serve_types_pb2.PresignedArtifactResult(
        processing_time=task_result.processing_time,
        num_converted=task_result.num_converted,
        num_succeeded=task_result.num_succeeded,
        num_partially_succeeded=task_result.num_partially_succeeded,
        num_failed=task_result.num_failed,
        documents=[document_artifact_item_to_proto(item) for item in result.documents],
    )


def task_failure_to_proto(
    failure: PublicFailureInfo,
) -> docling_serve_types_pb2.TaskFailureResult:
    return docling_serve_types_pb2.TaskFailureResult(
        failure=public_failure_to_proto(failure)
    )


class UnexpectedResultType(TypeError):
    """The orchestrator produced a result arm this RPC cannot carry."""


def set_convert_result(
    message,
    task_result: DoclingTaskResult,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
    target_document_version: Optional[str] = None,
) -> None:
    """Fill the convert result oneof on any wrapper that declares it.

    ``message`` is ConvertSourceResponse / GetConvertResultResponse /
    ConvertSourceStreamResponse; they share the arm names. Dispatch mirrors
    ``docling_serve.response_preparation.prepare_response``.
    """
    result = task_result.result
    if isinstance(result, DocumentResultItem):
        message.response.CopyFrom(
            convert_result_to_proto(
                result,
                task_result.processing_time,
                requested_formats,
                caption_placement=caption_placement,
                target_document_version=target_document_version,
            )
        )
    elif isinstance(result, ZipArchiveResult):
        message.zip_archive.CopyFrom(zip_result_to_proto(result))
    elif isinstance(result, RemoteTargetResult):
        message.remote_target.CopyFrom(remote_target_result_to_proto(task_result))
    elif isinstance(result, PresignedArtifactResult):
        message.presigned_artifacts.CopyFrom(presigned_result_to_proto(task_result))
    else:
        raise UnexpectedResultType(
            f"Convert task produced {type(result).__name__}; expected a convert result."
        )


def set_chunk_result(
    message,
    task_result: DoclingTaskResult,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
) -> None:
    """Fill the chunk result oneof (ChunkDocumentResponse | TaskFailureResult)."""
    result = task_result.result
    if isinstance(result, ChunkedDocumentResult):
        message.response.CopyFrom(
            chunk_result_to_proto(
                result,
                task_result.processing_time,
                requested_formats,
                caption_placement=caption_placement,
            )
        )
    else:
        raise UnexpectedResultType(
            f"Chunk task produced {type(result).__name__}; expected a chunk result."
        )


def chunk_result_to_proto(
    result: ChunkedDocumentResult,
    processing_time: float,
    requested_formats: Optional[set[OutputFormat]] = None,
    caption_placement=None,
) -> docling_serve_types_pb2.ChunkDocumentResponse:
    chunks = []
    for chunk in result.chunks:
        message = docling_serve_types_pb2.Chunk(
            filename=chunk.filename,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            headings=chunk.headings or [],
            captions=chunk.captions or [],
            doc_items=chunk.doc_items or [],
            page_numbers=chunk.page_numbers or [],
            metadata=_dict_to_scalar_map(chunk.metadata),
        )
        if chunk.raw_text is not None:
            message.raw_text = chunk.raw_text
        if chunk.num_tokens is not None:
            message.num_tokens = chunk.num_tokens
        chunks.append(message)

    documents = []
    for doc in result.documents:
        status_enum, status_raw = _conversion_status_enum_and_raw(doc.status)
        document = docling_serve_types_pb2.Document(
            kind=doc.kind,
            content=export_document_to_proto(
                doc.document,
                requested_formats,
                caption_placement=caption_placement,
            ),
            status=status_enum,
            errors=[_error_item_to_proto(err) for err in doc.errors],
            timings=_timings_to_proto(doc.timings),
            profiling=_profiling_to_proto(doc.timings),
        )
        if status_raw is not None:
            document.status_raw = status_raw
        if doc.confidence is not None:
            document.confidence.CopyFrom(confidence_to_proto(doc.confidence))
        documents.append(document)

    return docling_serve_types_pb2.ChunkDocumentResponse(
        chunks=chunks,
        documents=documents,
        processing_time=processing_time,
        chunking_info=_dict_to_scalar_map(result.chunking_info or {}),
    )


def task_meta_to_proto(
    meta: TaskProcessingMeta,
) -> docling_serve_types_pb2.TaskStatusMetadata:
    return docling_serve_types_pb2.TaskStatusMetadata(
        num_docs=meta.num_docs,
        num_processed=meta.num_processed,
        num_succeeded=meta.num_succeeded,
        num_partially_succeeded=meta.num_partially_succeeded,
        num_failed=meta.num_failed,
    )


def task_status_to_proto(
    task: Task, position: Optional[int]
) -> docling_serve_types_pb2.TaskStatusPollResponse:
    response = docling_serve_types_pb2.TaskStatusPollResponse(
        task_id=task.task_id,
        task_status=_task_status_enum(task.task_status),
    )
    response.task_type, task_type_raw = _enum_and_raw(
        task.task_type, _TASK_TYPE_TO_PROTO
    )
    if task_type_raw is not None:
        response.task_type_raw = task_type_raw
    if task.processing_meta is not None:
        response.task_meta.CopyFrom(task_meta_to_proto(task.processing_meta))
    if position is not None:
        response.task_position = position
    if task.error_message is not None:
        response.error_message = task.error_message
    if task.failure is not None:
        response.failure.CopyFrom(public_failure_to_proto(task.failure))
    return response


# -------------------- Progress kinds (stream envelope) --------------------


def progress_set_num_docs(num_docs: int) -> docling_serve_types_pb2.TaskProgress:
    return docling_serve_types_pb2.TaskProgress(
        set_num_docs=docling_serve_types_pb2.ProgressSetNumDocs(num_docs=num_docs)
    )


def progress_update_processed(
    meta: TaskProcessingMeta,
) -> docling_serve_types_pb2.TaskProgress:
    # ``docs`` stays empty: the orchestrator's TaskProcessingMeta carries
    # counters only; per-source items arrive through callbacks (Phase 2).
    return docling_serve_types_pb2.TaskProgress(
        update_processed=docling_serve_types_pb2.ProgressUpdateProcessed(
            num_processed=meta.num_processed,
            num_succeeded=meta.num_succeeded,
            num_partially_succeeded=meta.num_partially_succeeded,
            num_failed=meta.num_failed,
        )
    )


def progress_task_completed(task: Task) -> docling_serve_types_pb2.TaskProgress:
    completed = docling_serve_types_pb2.ProgressTaskCompleted(
        task_status=_task_status_enum(task.task_status)
    )
    if task.failure is not None:
        completed.failure.CopyFrom(public_failure_to_proto(task.failure))
    return docling_serve_types_pb2.TaskProgress(task_completed=completed)


def _task_status_enum(status: TaskStatus | str) -> int:
    if isinstance(status, str):
        try:
            status = TaskStatus(status)
        except Exception:
            return docling_serve_types_pb2.TaskStatus.TASK_STATUS_UNSPECIFIED
    mapping = {
        TaskStatus.PENDING: docling_serve_types_pb2.TaskStatus.TASK_STATUS_PENDING,
        TaskStatus.STARTED: docling_serve_types_pb2.TaskStatus.TASK_STATUS_STARTED,
        TaskStatus.SUCCESS: docling_serve_types_pb2.TaskStatus.TASK_STATUS_SUCCESS,
        TaskStatus.FAILURE: docling_serve_types_pb2.TaskStatus.TASK_STATUS_FAILURE,
    }
    return mapping.get(
        status, docling_serve_types_pb2.TaskStatus.TASK_STATUS_UNSPECIFIED
    )


def clear_response_to_proto(
    status: str = "ok",
) -> docling_serve_types_pb2.ClearResponse:
    return docling_serve_types_pb2.ClearResponse(status=status)


_PRESET_SOURCE_TO_PROTO: dict[str, int] = {
    "default": docling_serve_types_pb2.PresetSource.PRESET_SOURCE_DEFAULT,
    "docling": docling_serve_types_pb2.PresetSource.PRESET_SOURCE_DOCLING,
    "custom": docling_serve_types_pb2.PresetSource.PRESET_SOURCE_CUSTOM,
}

_INPUT_FORMAT_VALUE_TO_PROTO: dict[str, int] = {
    InputFormat.DOCX.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_DOCX,
    InputFormat.DOC.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_DOC,
    InputFormat.RTF.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_RTF,
    InputFormat.PPTX.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_PPTX,
    InputFormat.PPT.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_PPT,
    InputFormat.HTML.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_HTML,
    InputFormat.MHTML.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_MHTML,
    InputFormat.IMAGE.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_IMAGE,
    InputFormat.PDF.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_PDF,
    InputFormat.ASCIIDOC.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_ASCIIDOC,
    InputFormat.MD.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_MD,
    InputFormat.CSV.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_CSV,
    InputFormat.XLSX.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XLSX,
    InputFormat.XLS.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XLS,
    InputFormat.ODT.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_ODT,
    InputFormat.ODS.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_ODS,
    InputFormat.ODP.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_ODP,
    InputFormat.XML_USPTO.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XML_USPTO,
    InputFormat.XML_JATS.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XML_JATS,
    InputFormat.XML_XBRL.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XML_XBRL,
    InputFormat.XML_DOCLANG.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_XML_DOCLANG,
    InputFormat.DCLX.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_DCLX,
    InputFormat.METS_GBS.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_METS_GBS,
    InputFormat.MEDIAWIKI.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_MEDIAWIKI,
    InputFormat.JSON_DOCLING.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_JSON_DOCLING,
    InputFormat.AUDIO.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_AUDIO,
    InputFormat.VIDEO.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_VIDEO,
    InputFormat.VTT.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_VTT,
    InputFormat.LATEX.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_LATEX,
    InputFormat.EMAIL.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_EMAIL,
    InputFormat.EPUB.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_EPUB,
    InputFormat.BOXNOTE.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_BOXNOTE,
    InputFormat.IWORK_PAGES.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_IWORK_PAGES,
    InputFormat.IWORK_KEYNOTE.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_IWORK_KEYNOTE,
    InputFormat.IWORK_NUMBERS.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_IWORK_NUMBERS,
    InputFormat.EBCDIC.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_EBCDIC,
    InputFormat.AFP.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_AFP,
    InputFormat.CALENDAR.value: docling_serve_types_pb2.InputFormat.INPUT_FORMAT_CALENDAR,
}

_OUTPUT_FORMAT_VALUE_TO_PROTO: dict[str, int] = {
    OutputFormat.DOCTAGS.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_DOCTAGS,
    OutputFormat.HTML.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_HTML,
    OutputFormat.HTML_SPLIT_PAGE.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_HTML_SPLIT_PAGE,
    OutputFormat.JSON.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_JSON,
    OutputFormat.MARKDOWN.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_MARKDOWN,
    OutputFormat.TEXT.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_TEXT,
    OutputFormat.YAML.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_YAML,
    OutputFormat.VTT.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_VTT,
    OutputFormat.DOCLANG.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_DOCLANG,
    OutputFormat.DCLX.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_DCLX,
    OutputFormat.CHUNKS.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_CHUNKS,
    OutputFormat.LATEX.value: docling_serve_types_pb2.OutputFormat.OUTPUT_FORMAT_LATEX,
}

_IMAGE_REF_MODE_VALUE_TO_PROTO: dict[str, int] = {
    ImageRefMode.EMBEDDED.value: docling_serve_types_pb2.ImageRefMode.IMAGE_REF_MODE_EMBEDDED,
    ImageRefMode.PLACEHOLDER.value: docling_serve_types_pb2.ImageRefMode.IMAGE_REF_MODE_PLACEHOLDER,
    ImageRefMode.REFERENCED.value: docling_serve_types_pb2.ImageRefMode.IMAGE_REF_MODE_REFERENCED,
}

_PIPELINE_VALUE_TO_PROTO: dict[str, int] = {
    ProcessingPipeline.LEGACY.value: docling_serve_types_pb2.ProcessingPipeline.PROCESSING_PIPELINE_LEGACY,
    ProcessingPipeline.STANDARD.value: docling_serve_types_pb2.ProcessingPipeline.PROCESSING_PIPELINE_STANDARD,
    ProcessingPipeline.VLM.value: docling_serve_types_pb2.ProcessingPipeline.PROCESSING_PIPELINE_VLM,
    ProcessingPipeline.ASR.value: docling_serve_types_pb2.ProcessingPipeline.PROCESSING_PIPELINE_ASR,
}
if getattr(ProcessingPipeline, "NATIVE", None) is not None:
    _PIPELINE_VALUE_TO_PROTO[ProcessingPipeline.NATIVE.value] = (
        docling_serve_types_pb2.ProcessingPipeline.PROCESSING_PIPELINE_NATIVE
    )


def _lookup_enum(mapping: dict[str, int], value: str, label: str) -> int:
    tag = mapping.get(value)
    if tag is None:
        raise ValueError(f"Unsupported {label} value in capabilities: {value!r}")
    return tag


def _stage_capabilities_to_proto(stage) -> docling_serve_types_pb2.StageCapabilities:
    pb_presets = []
    for preset in stage.presets:
        pb_preset = docling_serve_types_pb2.PresetInfo(
            id=preset.id,
            name=preset.name,
            source=_lookup_enum(
                _PRESET_SOURCE_TO_PROTO, preset.source, "preset source"
            ),
        )
        if preset.description is not None:
            pb_preset.description = preset.description
        pb_presets.append(pb_preset)
    pb_stage = docling_serve_types_pb2.StageCapabilities(
        option=stage.option,
        default=stage.default,
        presets=pb_presets,
    )
    if stage.custom_config_option is not None:
        pb_stage.custom_config_option = stage.custom_config_option
    return pb_stage


def _extraction_capabilities_to_proto(
    ext: ExtractionCapabilities,
) -> docling_serve_types_pb2.ExtractionCapabilities:
    stage = _stage_capabilities_to_proto(ext)
    pb_ext = docling_serve_types_pb2.ExtractionCapabilities(
        option=stage.option,
        default=stage.default,
        presets=list(stage.presets),
        input=docling_serve_types_pb2.ExtractionInputCapabilities(
            allow_native_template=ext.input.allow_native_template,
            allow_instructions=ext.input.allow_instructions,
            max_instructions_length=ext.input.max_instructions_length,
            max_schema_size=ext.input.max_schema_size,
            max_schema_keys=ext.input.max_schema_keys,
            max_schema_depth=ext.input.max_schema_depth,
            formats=[
                _lookup_enum(
                    _INPUT_FORMAT_VALUE_TO_PROTO, fmt, "extraction input format"
                )
                for fmt in ext.input.formats
            ],
        ),
    )
    if stage.HasField("custom_config_option"):
        pb_ext.custom_config_option = stage.custom_config_option
    return pb_ext


def capabilities_to_proto(
    caps: CapabilitiesResponse,
) -> docling_serve_types_pb2.CapabilitiesResponse:
    """Convert Pydantic CapabilitiesResponse to typed protobuf without loss."""
    limits = docling_serve_types_pb2.LimitsCapabilities(
        max_document_timeout=caps.limits.max_document_timeout,
        max_images_scale=caps.limits.max_images_scale,
        max_sources_per_request=caps.limits.max_sources_per_request,
        max_callbacks_per_request=caps.limits.max_callbacks_per_request,
    )
    if caps.limits.max_num_pages is not None:
        limits.max_num_pages = caps.limits.max_num_pages
    if caps.limits.max_file_size is not None:
        limits.max_file_size = caps.limits.max_file_size

    features = docling_serve_types_pb2.FeatureCapabilities(
        api_key_required=caps.features.api_key_required,
        artifact_storage=caps.features.artifact_storage,
        callbacks=caps.features.callbacks,
        websocket=caps.features.websocket,
    )

    stages: dict[str, docling_serve_types_pb2.StageCapabilities] = {
        stage_name: _stage_capabilities_to_proto(stage)
        for stage_name, stage in caps.stages.items()
    }

    pb_caps = docling_serve_types_pb2.CapabilitiesResponse(
        versions=caps.versions or {},
        stages=stages,
        sources=caps.sources,
        targets=docling_serve_types_pb2.TargetCapabilities(
            allowed=caps.targets.allowed,
            default=caps.targets.default,
        ),
        output_formats=[
            _lookup_enum(_OUTPUT_FORMAT_VALUE_TO_PROTO, fmt, "output_format")
            for fmt in caps.output_formats
        ],
        image_export_modes=[
            _lookup_enum(_IMAGE_REF_MODE_VALUE_TO_PROTO, mode, "image_export_mode")
            for mode in caps.image_export_modes
        ],
        pipelines=docling_serve_types_pb2.PipelineCapabilities(
            allowed=[
                _lookup_enum(_PIPELINE_VALUE_TO_PROTO, pipe, "pipeline")
                for pipe in caps.pipelines.allowed
            ],
            default=_lookup_enum(
                _PIPELINE_VALUE_TO_PROTO, caps.pipelines.default, "default pipeline"
            ),
        ),
        limits=limits,
        features=features,
    )
    if caps.extraction is not None:
        pb_caps.extraction.CopyFrom(_extraction_capabilities_to_proto(caps.extraction))
    return pb_caps


def with_single_use_cleanup(orchestrator, task_id: str) -> None:
    if not docling_serve_settings.single_use_results:
        return

    import asyncio

    async def _remove_task_impl():
        await asyncio.sleep(docling_serve_settings.result_removal_delay)
        await orchestrator.delete_task(task_id=task_id)

    asyncio.create_task(_remove_task_impl())  # noqa: RUF006
