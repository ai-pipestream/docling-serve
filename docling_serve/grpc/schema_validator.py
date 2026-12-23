"""Startup schema validator for DoclingDocument.

Compares the Pydantic DoclingDocument model against the protobuf descriptor
at startup. Raises RuntimeError on incompatible type mismatches (not in
allowlist). Logs warnings for missing fields. Logs info for allowed coercions.

See docs/grpc/schema_validation.md for the full specification.
"""

import enum
import logging
import types
import typing
from typing import Any, Optional, Union, get_args, get_origin

from google.protobuf import descriptor as descriptor_mod

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Allowed coercions (spec §6)
# ---------------------------------------------------------------------------
ALLOWED_COERCIONS: dict[str, tuple[str, str]] = {
    # REST stores ocr_engine as a free string; proto uses a closed enum (+ presets).
    "ocr_engine": ("string", "optional<enum:OcrEngine>"),
    # Http headers / open scalar bags are Dict[str, Any] in Pydantic.
    "headers": ("map<string,Any>", "map<string,string>"),
    "**.params": ("map<string,Any>", "map<string,message:ScalarValue>"),
    "**.generation_config": ("map<string,Any>", "map<string,message:ScalarValue>"),
    "**.extra_generation_config": (
        "map<string,Any>",
        "map<string,message:ScalarValue>",
    ),
    "**.extra_config": ("map<string,Any>", "map<string,message:ScalarValue>"),
    "ocr_custom_config": (
        "optional<map<string,Any>>",
        "map<string,message:ScalarValue>",
    ),
    # OcrLang is a presence wrapper so an empty language list stays distinct
    # from an omitted one. Proto3 repeated fields have no presence.
    "**.lang": ("list<string>", "message:OcrLang"),
    # Closed literals are strings on the Pydantic model and enums on the wire.
    "RapidOcrOptions.backend": ("string", "optional<enum:RapidOcrBackend>"),
    "RapidOcrOptions.model_size": ("string", "optional<enum:RapidOcrModelSize>"),
    "NemotronOcrOptions.merge_level": (
        "string",
        "optional<enum:NemotronOcrMergeLevel>",
    ),
    "KserveV2OcrOptions.transport": ("string", "optional<enum:KserveV2Transport>"),
    "RapidOcrOptions.rapidocr_params": (
        "map<string,Any>",
        "map<string,message:ScalarValue>",
    ),
    "KserveV2OcrOptions.request_parameters": (
        "map<string,Any>",
        "map<string,message:ScalarValue>",
    ),
    "KserveV2OcrOptions.grpc_channel_args": (
        "list<tuple<string,Any>>",
        "list<message:KserveGrpcChannelArg>",
    ),
    "table_structure_custom_config": (
        "optional<map<string,Any>>",
        "map<string,message:ScalarValue>",
    ),
    "layout_custom_config": (
        "optional<map<string,Any>>",
        "map<string,message:ScalarValue>",
    ),
    "picture_classification_custom_config": (
        "optional<map<string,Any>>",
        "map<string,message:ScalarValue>",
    ),
    # Typed custom configs are Union[Model, dict] in Pydantic; gRPC exposes the typed arm.
    "vlm_pipeline_custom_config": (
        "union<message:VlmConvertOptions,dict>",
        "message:VlmConvertOptions",
    ),
    "picture_description_custom_config": (
        "union<message:PictureDescriptionVlmEngineOptions,dict>",
        "message:PictureDescriptionVlmEngineOptions",
    ),
    "code_formula_custom_config": (
        "union<message:CodeFormulaVlmOptions,dict>",
        "message:CodeFormulaVlmOptions",
    ),
    "chart_extraction_custom_config": (
        "optional<union<message:ChartExtractionVlmEngineOptions,dict>>",
        "message:ChartExtractionVlmEngineOptions",
    ),
    # --- Response side ---------------------------------------------------
    # REST inlines the full ProfilingItem per timing key; gRPC carries the
    # aggregate ProfilingItem.total() seconds (see mapping._timings_to_proto).
    "**.timings": ("map<string,message:ProfilingItem>", "map<string,float>"),
    # ArtifactRef.artifact_type is a Literal[...] on the Pydantic side; the
    # proto uses a closed ArtifactType enum plus artifact_type_raw fallback.
    "**.artifact_type": ("string", "enum:ArtifactType"),
    # Datetimes cross the wire as ISO-8601 strings.
    "**.url_expires_at": ("optional<datetime>", "optional<string>"),
    # Chunk.metadata is an open `dict | None` in Pydantic (chunker-defined);
    # gRPC flattens it into a typed map<string, ScalarValue>.
    "**.metadata": ("optional<dict>", "map<string,message:ScalarValue>"),
    # ChunkedDocumentResult.chunking_info is Optional[dict] (chunker options
    # dump). Carried on the gRPC ChunkDocumentResponse; REST omits it today.
    "**.chunking_info": ("optional<dict>", "map<string,message:ScalarValue>"),
    # TaskStatusResponse.task_status is typed as ConversionStatus upstream
    # (same string vocabulary as TaskStatus: pending/started/success/failure).
    "TaskStatusPollResponse.task_status": (
        "enum:ConversionStatus",
        "enum:TaskStatus",
    ),
    # ProgressTaskCompleted.task_status is Literal["success", "failure"].
    "ProgressTaskCompleted.task_status": ("string", "enum:TaskStatus"),
    # Preset ids are strings on ConvertDocumentsOptions and per-family enums
    # on the wire. Unknown ids stay on the *_raw companion.
    "vlm_pipeline_preset": (
        "optional<string>",
        "optional<enum:VlmPipelinePreset>",
    ),
    "picture_description_preset": (
        "optional<string>",
        "optional<enum:PictureDescriptionPreset>",
    ),
    "code_formula_preset": (
        "optional<string>",
        "optional<enum:CodeFormulaPreset>",
    ),
    "ocr_preset": ("string", "optional<enum:OcrPreset>"),
    "table_structure_preset": (
        "optional<string>",
        "optional<enum:TableStructurePreset>",
    ),
    "layout_preset": ("optional<string>", "optional<enum:LayoutPreset>"),
    "picture_classification_preset": (
        "optional<string>",
        "optional<enum:PictureClassificationPreset>",
    ),
    "chunking_preset": ("optional<string>", "optional<enum:ChunkingPreset>"),
    "chart_extraction_preset": (
        "optional<string>",
        "optional<enum:ChartExtractionPreset>",
    ),
    "asr_preset": ("optional<string>", "optional<enum:AsrPreset>"),
    # ModelUsageItem.step is a plain string upstream so newer steps parse;
    # known steps are the ModelUsageStep enum, others go on step_raw.
    "**.model_usage.step": ("string", "enum:ModelUsageStep"),
    "EngineModelConfig.torch_dtype": (
        "optional<string>",
        "optional<enum:TorchDtype>",
    ),
    "NemotronParseOptions.passes": (
        "string",
        "optional<enum:NemotronParsePasses>",
    ),
    "NemotronParseOptions.triple_regions": (
        "string",
        "optional<enum:NemotronParseTripleRegions>",
    ),
    "**.numbering_schemes": (
        "optional<list<string>>",
        "list<enum:NumberingScheme>",
    ),
    # Pydantic stores keyword markers as dict[str, list[str]]. The wire uses
    # a repeated message so each family stays a typed record, not a map entry
    # whose value would be an untyped list.
    "**.numbering_keywords": (
        "map<string,list<string>>",
        "list<message:NumberingKeyword>",
    ),
    # MediaRef.mimetype is a closed string on the Pydantic model and
    # MediaMimetype on the core document proto. The core converter maps it.
    "tracks.audio.mimetype": ("string", "enum:MediaMimetype"),
    "tracks.video.mimetype": ("string", "enum:MediaMimetype"),
    # CapabilitiesResponse types closed sets as proto enums even where REST
    # models still use str / list[str] / Literal[...].
    "PresetInfo.source": ("string", "enum:PresetSource"),
    "**.presets.source": ("string", "enum:PresetSource"),
    "CapabilitiesResponse.output_formats": (
        "list<string>",
        "list<enum:OutputFormat>",
    ),
    "CapabilitiesResponse.image_export_modes": (
        "list<string>",
        "list<enum:ImageRefMode>",
    ),
    "PipelineCapabilities.allowed": (
        "list<string>",
        "list<enum:ProcessingPipeline>",
    ),
    "CapabilitiesResponse.pipelines.allowed": (
        "list<string>",
        "list<enum:ProcessingPipeline>",
    ),
    "PipelineCapabilities.default": ("string", "enum:ProcessingPipeline"),
    "CapabilitiesResponse.pipelines.default": ("string", "enum:ProcessingPipeline"),
    "ExtractionInputCapabilities.formats": (
        "list<string>",
        "list<enum:InputFormat>",
    ),
    "ExtractionCapabilities.input.formats": (
        "list<string>",
        "list<enum:InputFormat>",
    ),
    "CapabilitiesResponse.extraction.input.formats": (
        "list<string>",
        "list<enum:InputFormat>",
    ),
    # Extraction request/result closed literals and JsonValue objects.
    "extraction_output_mode": ("string", "optional<enum:ExtractionOutputMode>"),
    "ExtractionVlmOptions.output_mode": (
        "string",
        "optional<enum:ExtractionOutputMode>",
    ),
    "extraction_raw_text": ("string", "optional<enum:ExtractionRawTextPolicy>"),
    "extraction_preset": ("optional<string>", "optional<enum:ExtractionPreset>"),
    "extraction_input_channels": (
        "optional<enum:ChannelSelection>",
        "optional<enum:ExtractionChannelSelection>",
    ),
    "ExtractDocumentsOptions.extraction_custom_config": (
        "union<message:ExtractionVlmOptions,dict>",
        "message:ExtractionVlmOptions",
    ),
    "**.json_schema": ("optional<map<string,JsonValue>>", "message:JsonObject"),
    "**.native_template": ("optional<map<string,JsonValue>>", "message:JsonObject"),
    "**.extracted_data": ("optional<map<string,JsonValue>>", "message:JsonObject"),
    "**.usage": ("optional<map<string,JsonValue>>", "message:JsonObject"),
    "**.extra_processor_kwargs": ("dict", "message:JsonObject"),
    "**.extra_chat_template_kwargs": ("map<string,Any>", "message:JsonObject"),
    "**.validation_status": ("string", "enum:ExtractionValidationStatus"),
    "ExtractionVlmModelSpec.preparation": (
        "string",
        "optional<enum:ExtractionPreparation>",
    ),
    "ExtractionVlmModelSpec.local_preprocessing": (
        "string",
        "optional<enum:ExtractionLocalPreprocessing>",
    ),
    "ExtractionVlmModelSpec.engine_overrides": (
        "map<enum:VlmEngineType,message:EngineModelConfig>",
        "list<message:EngineModelConfigEntry>",
    ),
    "ExtractionVlmModelSpec.api_overrides": (
        "map<enum:VlmEngineType,message:ApiModelConfig>",
        "list<message:ApiModelConfigEntry>",
    ),
}

# Pydantic models whose proto counterpart carries a different message name.
# Key = Pydantic class name, Value = proto message name.  Used when a model
# is referenced as a field type so nested references compare by wire shape
# rather than by class name.
_MESSAGE_NAME_EQUIVALENCES: dict[str, str] = {
    "ConvertDocumentsOptions": "ConvertDocumentOptions",
    "ExtractSourcesRequest": "ExtractDocumentRequest",
    "ExportDocumentResponse": "DocumentResponse",
    "DocumentResultItem": "Document",
    "ChunkedDocumentResultItem": "Chunk",
    "TaskProcessingMeta": "TaskStatusMetadata",
}

# Pydantic models that are validated as their own top-level pair in
# validate_serve_types_schema and therefore must not be re-walked when they
# appear nested inside another model (the nested walk would re-report the
# same allowlisted coercions under a different prefix).  ExportDocumentResponse
# is additionally a deliberate structural divergence: REST inlines serialized
# strings (md_content, json_content, ...), gRPC carries a typed DoclingDocument
# plus an Exports message — compared at the message level only.
_NESTED_LEAF_MODELS: set[str] = {
    "ConvertDocumentsOptions",
    "ExportDocumentResponse",
    "ExtractDocumentsOptions",
    "ExtractionSpec",
    "ExtractionVlmOptions",
    "ExtractionVlmModelSpec",
    "ExtractionItem",
    "ExtractionDocumentResult",
    "VlmInferenceMetadata",
    "BaseVlmEngineOptions",
}

# Proto messages that are oneof wrappers around Pydantic-side types.
# Key = proto message name, Value = set of Pydantic message names it wraps.
_ONEOF_WRAPPER_MESSAGES: dict[str, set[str]] = {
    "SourceType": {"TrackSource"},
    "PictureAnnotation": {
        "DescriptionAnnotation",
        "MiscAnnotation",
        "PictureClassificationData",
        "PictureMoleculeData",
        "PictureTabularChartData",
        "PictureLineChartData",
        "PictureBarChartData",
        "PictureStackedBarChartData",
        "PicturePieChartData",
        "PictureScatterChartData",
    },
    "TableAnnotation": {"DescriptionAnnotation", "MiscAnnotation"},
    "BaseTextItem": {
        "TitleItem",
        "SectionHeaderItem",
        "ListItem",
        "CodeItem",
        "FormulaItem",
        "TextItem",
        "FieldHeadingItem",
        "FieldValueItem",
    },
    # Serve request unions: Pydantic uses discriminated unions of the
    # concrete source/target models; gRPC wraps them in a oneof message.
    # Each arm is validated as its own pair in validate_serve_types_schema.
    "Source": {
        "FileSourceRequest",
        "HttpSourceRequest",
        "S3SourceRequest",
        "AzureBlobSourceRequest",
        "GoogleCloudStorageSourceRequest",
        "GoogleDriveSourceRequest",
        "GenericSourceRequest",
    },
    "Target": {
        "InBodyTarget",
        "ZipTarget",
        "S3Target",
        "PutTarget",
        "PresignedUrlTarget",
        "AzureBlobTarget",
        "GoogleCloudStorageTarget",
        "GoogleDriveTarget",
        "GenericTargetRequest",
    },
    "ExtractionScope": {"DocumentScope", "PageScope"},
}

# Pydantic tuple types that map to a named proto message with matching fields.
_TUPLE_MESSAGE_EQUIVALENCES: dict[str, str] = {
    "tuple<int,int>": "IntSpan",
    "tuple<float,float>": "FloatPair",
    "tuple<string,int>": "StringIntPair",
}

# Types that are string-serializable and compatible with proto string.
_STRING_COMPATIBLE_TYPES: set[str] = {"Path", "SecretStr", "HttpUrl", "AnyUrl"}

# ---------------------------------------------------------------------------
# Suppression rulesets
# ---------------------------------------------------------------------------
# Each ruleset below documents a structural divergence between the Pydantic
# model and the proto definition that is *intentional* and *understood*.
# Adding an entry here requires a comment explaining WHY the suppression
# exists.  When either schema changes, the validator will surface any new
# paths that don't fall into a known ruleset — forcing an explicit decision.
#
# See docs/grpc/schema_validation.md for the full specification.
# ---------------------------------------------------------------------------

# Field name aliases between Pydantic and proto.
# Pydantic's RefItem/FineRef use "cref" (aliased from "$ref" in JSON);
# the proto field is simply "ref".  These are the same data.
_FIELD_NAME_ALIASES: dict[str, str] = {
    "cref": "ref",
    "ref": "cref",
    # DocumentResultItem.document has serialization_alias="content"; the
    # proto Document message uses the wire name.
    "document": "content",
    "content": "document",
}

# Messages that wrap a base message field (flatten base fields for comparison).
# Proto text-item variants (TitleItem, SectionHeaderItem, …) contain a
# "base" sub-message (TextItemBase) that holds the common fields.  Pydantic
# uses class inheritance instead.  We flatten through the "base" field so
# paths align: proto "texts.title.base.text" → compared as "texts.text".
#
# CodeItem deliberately does NOT use the wrapper. In Pydantic, CodeItem is
# the only text variant that overrides `meta` (FloatingItem.meta:
# Optional[FloatingMeta] vs NodeItem.meta: Optional[BaseMeta]). Wrapping
# TextItemBase would surface two `meta` slots on the wire (base.meta and
# the override). The proto inlines the base fields instead.  See
# proto/ai/docling/core/v1/docling_document.proto CodeItem for rationale.
_BASE_FIELD_WRAPPERS: dict[str, str] = {
    "TitleItem": "base",
    "SectionHeaderItem": "base",
    "ListItem": "base",
    "FormulaItem": "base",
    "TextItem": "base",
    "FieldHeadingItem": "base",
    "FieldValueItem": "base",
    # OCR engine messages flatten OcrOptionsBase so inherited fields compare
    # at the same path as Pydantic model_fields. A new engine message that
    # embeds OcrOptionsBase is registered at validation time as well.
    "OcrAutoOptions": "base",
    "EasyOcrOptions": "base",
    "TesseractOcrOptions": "base",
    "TesseractCliOcrOptions": "base",
    "RapidOcrOptions": "base",
    "OcrMacOptions": "base",
    "NemotronOcrOptions": "base",
    "KserveV2OcrOptions": "base",
    # ExtractionVlmModelSpec extends VlmModelSpec; the proto embeds the base.
    "ExtractionVlmModelSpec": "base",
}

# Presence wrappers around one repeated field: list[X] | None upstream, where
# None differs from []. Proto3 repeated fields have no presence, so the wire
# carries optional Wrapper { repeated X <field> }. The validator reads the
# wrapper as optional<list<X>> at the wrapper's own path.
_LIST_PRESENCE_WRAPPERS: dict[str, str] = {
    "ModelUsageList": "items",
}

# Proto messages that should be treated as leaf nodes (no recursive descent).
# google.protobuf well-known types (Struct/Value/ListValue) model dynamic
# JSON-like data — Pydantic uses Dict[str, Any] / get_custom_part() instead.
# Tuple-equivalent messages (IntSpan, FloatPair, StringIntPair) are matched
# structurally via _TUPLE_MESSAGE_EQUIVALENCES.
_PROTO_LEAF_MESSAGES: set[str] = {
    "Struct",
    "Value",
    "ListValue",
    "IntSpan",
    "FloatPair",
    "StringIntPair",
    # Serve ScalarValue is a closed scalar oneof; Pydantic uses Dict[str, Any].
    "ScalarValue",
    # Presence wrapper for OCR lang. Compared as a whole via the lang coercion.
    "OcrLang",
    # (key, scalar) pair. Compared as a whole via the grpc_channel_args coercion.
    "KserveGrpcChannelArg",
    # Validated as their own top-level pairs (see _NESTED_LEAF_MODELS).
    "ConvertDocumentOptions",
    "DocumentResponse",
    "ExportDocumentResponse",
    # Typed JSON object. Pydantic uses dict[str, JsonValue].
    "JsonValue",
    "JsonObject",
    "JsonArray",
    # Validated as their own top-level extraction pairs.
    "ExtractDocumentsOptions",
    "ExtractionSpec",
    "ExtractionVlmOptions",
    "ExtractionVlmModelSpec",
    "ExtractionItem",
    "ExtractionDocumentResult",
    "VlmInferenceMetadata",
    "BaseVlmEngineOptions",
}

# Proto paths that exist as named fields on the proto side but are
# computed/derived on the Pydantic side. Each entry documents a path
# prefix whose sub-fields therefore won't appear in `model_fields` even
# though the value IS part of the canonical wire shape.
#
# "*.data.grid" / "*.chart_data.grid":
#   Pydantic's TableData.grid is a `@computed_field` (not a stored field),
#   derived from `table_cells` + cell row/col offsets. Because it's a
#   `@computed_field`, it IS emitted in Pydantic's JSON dump, so the proto
#   surfaces it as an explicit `repeated TableRow grid` field for parity
#   with the JSON wire shape. It does NOT appear in `model_fields`, hence
#   this allowlist entry — but it is not a divergence.
_PROTO_ONLY_PREFIXES: set[str] = {
    "tables.data.grid",
    "pictures.meta.tabular_chart.chart_data.grid",
    # Same grid path surfaced during oneof wrapper member validation
    # (PictureTabularChartData is validated independently with its own prefix).
    "chart_data.grid",
}

# Entry-point field names of the docling-core wire extensions.
# docling-core proto/ai/docling/core/v1/PARITY.md ("Wire Schema Extensions")
# lists these as additive fields the Pydantic dialect has no slot for.
# proto_to_docling_document absorbs them on purpose. A path is this noise
# when any segment is one of these names; every other proto-only path still
# warns. Children of an extension message are covered because the path
# passes through the entry-point name.
_WIRE_EXTENSION_FIELDS: frozenset[str] = frozenset(
    {
        # DoclingDocument
        "source_meta",
        "attachments",
        "outline",
        "meta_tags",
        "structured_data",
        "media",
        "changes",
        "anchors",
        "email",
        "page_styles",
        "named_ranges",
        "pivots",
        "claims",
        # DocumentOrigin
        "web",
        "source_id",
        "mimetype_evidence",
        "field_sources",
        # ProvenanceItem
        "time",
        "byte_range",
        "grid",
        "polygon",
        "line_range",
        # TextItemBase / CodeItem / GroupItem
        "spans",
        "admonition_kind",
        "label_raw",
        "style_name",
        "comment_meta",
        "shape",
        "footnote_meta",
        "index_meta",
        "raw",
        "source_element_name",
        "source_namespace",
        "sheet",
        # Formatting
        "monospace",
        "small_caps",
        "math",
        "mark",
        "small",
        "insertion",
        "abbreviation",
        "quote",
        "overline",
        # TableCell / TableData
        "value",
        "align",
        "valign",
        "columns",
        "row_prov",
        "record_layout",
        # PageItem
        "unit",
        "quality",
        "page_label",
        "media_size",
        "user_unit",
        # PictureItem / ImageRef / PictureMeta / BaseMeta
        "hyperlink",
        "target",
        "chart",
        "size_raw",
        "accessibility_title",
        "alternatives",
        # FieldItem
        "field_name",
        "options",
        "selected_index",
        "span",
        "parameters",
        # SourceType / PictureAnnotation
        "collector",
        "generation",
        "barcode",
    }
)


def _is_documented_wire_extension(path: str) -> bool:
    """True when *path* enters a PARITY.md wire extension field."""
    segments = path.split(".")
    # Wrapper walks prefix the proto message name (TextItem.spans...).
    if segments and segments[0][:1].isupper():
        segments = segments[1:]
    return any(segment in _WIRE_EXTENSION_FIELDS for segment in segments)


# Proto field names that enrich a Pydantic source already represented under a
# different wire name (or that REST omits while jobkit still carries). Matched
# at any nesting depth so Document.profiling and documents.profiling both pass.
_PROTO_ONLY_FIELD_NAMES: set[str] = {
    # Full ProfilingItem samples; `timings` already carries totals from the
    # same Pydantic `dict[str, ProfilingItem]`.
    "profiling",
    # jobkit ChunkedDocumentResult.chunking_info; REST ChunkDocumentResponse
    # drops it in response_preparation.
    "chunking_info",
    # docling-core MarkdownParams.caption_placement. ConvertDocumentsOptions
    # does not carry it; gRPC applies it when re-exporting Markdown.
    "caption_placement",
    # gRPC form of the REST Accept-Docling-Document-Version header.
    # ConvertSourcesRequest and BatchConvertSourcesRequest do not carry it.
    "target_document_version",
    # Typed OCR oneof. Pydantic keeps the engine in ocr_custom_config["kind"]
    # plus the dict. The arm is the kind. Sub-messages are validated on their own.
    "ocr_options",
    # Deprecated computed alias of OcrOptions.mode == FULL_PAGE. Not in
    # model_fields. The mapper still accepts an explicit true or false.
    "force_full_page_ocr",
    # docling PdfBackendOptions (slim 2.153.0 do_char_normalization).
    # ConvertDocumentsOptions has no backend options field; the gRPC server
    # maps this message via mapping.to_pdf_backend_options and forwards it as
    # Task.pdf_backend_options onto PdfFormatOption.backend_options.
    "pdf_backend_options",
}

# Proto-only fields scoped to one message, as "<ProtoMessage>.<field>".
_PROTO_ONLY_QUALIFIED_FIELDS: set[str] = {
    # Declared by the inline engine subclasses (Transformers, MLX, vLLM, auto),
    # not by the BaseVlmEngineOptions base that names the message.
    "BaseVlmEngineOptions.trust_remote_code",
}

# Wire form of Pydantic `extra="allow"` payloads on serve connector models
# (GenericSource.attributes / GenericTarget.attributes). The Pydantic side has
# no declared field for the extras, so the map is matched by type, not name.
_SCALAR_EXTRAS_MAP = "map<string,message:ScalarValue>"

# Pydantic-only discriminator fields that are absorbed into a proto oneof
# tag. Pydantic's discriminated unions (Annotated[Union[...], discriminator=X])
# require a per-variant string field carrying the variant name. Proto
# encodes the same information in the parent `oneof` tag, making the
# per-variant string field redundant on the wire.
#
# Format: { ProtoMessageName: { field_name, ... } }
_PYDANTIC_ONLY_DISCRIMINATORS: dict[str, set[str]] = {
    # TrackSource is wrapped by SourceType (oneof source { TrackSource track = 1 }).
    # The Pydantic side has `kind: Literal["track"]` for the discriminator.
    "TrackSource": {"kind"},
    # Serve source/target kinds are encoded as the parent Source/Target oneof tag.
    "FileSource": {"kind"},
    "HttpSource": {"kind"},
    "S3Source": {"kind"},
    "AzureBlobSource": {"kind"},
    "GoogleCloudStorageSource": {"kind"},
    "GoogleDriveSource": {"kind"},
    "InBodyTarget": {"kind"},
    "ZipTarget": {"kind"},
    "S3Target": {"kind"},
    "PutTarget": {"kind"},
    "PreSignedUrlTarget": {"kind"},
    "AzureBlobTarget": {"kind"},
    "GoogleCloudStorageTarget": {"kind"},
    "GoogleDriveTarget": {"kind"},
    # Task result variants are encoded as the parent `result` oneof tag on
    # ConvertSourceResponse / GetConvertResultResponse.
    "ZipArchiveResult": {"kind"},
    "TaskFailureResult": {"kind"},
    # Progress event kinds are encoded as the TaskProgress oneof tag.
    "ProgressSetNumDocs": {"kind"},
    "ProgressUpdateProcessed": {"kind"},
    "ProgressDocumentCompleted": {"kind"},
    "ProgressTaskCompleted": {"kind"},
    # Extraction result and scope discriminators are encoded on the wire
    # without a kind field (ExtractionTaskResult is documents-only;
    # ExtractionScope uses a oneof).
    "ExtractionTaskResult": {"kind"},
    "DocumentScope": {"kind"},
    "PageScope": {"kind"},
}


# Proto-only field name suffixes for enum fallback fields.
# When a proto enum field (e.g., coord_origin, code_language) encounters
# an unknown value, the raw string is stored in a companion *_raw field.
# These have no Pydantic counterpart by design.
_RAW_FALLBACK_SUFFIXES: set[str] = {
    "coord_origin_raw",
    "code_language_raw",
    "label_raw",
    # LanguageMetaField.code_raw is the forward-compat fallback for the
    # HumanLanguageLabel enum on BaseMeta/FloatingMeta/PictureMeta.language.
    "code_raw",
    # CodeMetaField.language_raw is the forward-compat fallback for the
    # CodeLanguageLabel enum on PictureMeta.code (no "code_" prefix because
    # the field already lives inside the Code* message).
    "language_raw",
    # Formatting.script_raw is the forward-compat fallback for the Script
    # enum (Pydantic Script today: BASELINE, SUB, SUPER — but added for
    # policy uniformity with the other small enums).
    "script_raw",
    "orientation_raw",
    # Serve response enums: ConversionStatus, FailureCategory/FailurePhase,
    # QualityGrade, ArtifactType, TaskType, DoclingComponentType, InputFormat.
    "status_raw",
    "category_raw",
    "phase_raw",
    "mean_grade_raw",
    "low_grade_raw",
    "artifact_type_raw",
    "output_format_raw",
    # ResponseFormat companion. A value the enum does not name yet is carried
    # here so the mapping does not drop it.
    "response_format_raw",
    "task_type_raw",
    "component_type_raw",
    "document_type_raw",
    # OCR closed literals. The Pydantic side is an enum (OcrMode) or a Literal
    # string. The raw companion carries a value the enum does not name yet.
    "mode_raw",
    "backend_raw",
    "model_size_raw",
    "merge_level_raw",
    "transport_raw",
    "vlm_pipeline_preset_raw",
    "picture_description_preset_raw",
    "code_formula_preset_raw",
    "ocr_preset_raw",
    "table_structure_preset_raw",
    "layout_preset_raw",
    "picture_classification_preset_raw",
    "chunking_preset_raw",
    "chart_extraction_preset_raw",
    "asr_preset_raw",
    "step_raw",
    "torch_dtype_raw",
    "passes_raw",
    "triple_regions_raw",
    "numbering_schemes_raw",
    "prompt_style_raw",
    "extraction_preset_raw",
    "validation_status_raw",
    "stop_reason_raw",
}

_WRAPPER_MEMBER_NAMES: set[str] = {
    name for members in _ONEOF_WRAPPER_MESSAGES.values() for name in members
}


def _match_pattern(path: str, pattern: str) -> bool:
    """Check if a dotted path matches an allowlist pattern.

    Supports "**" as a multi-segment wildcard and exact segment matches.
    """
    if pattern.startswith("**."):
        suffix = pattern[3:]
        return path == suffix or path.endswith("." + suffix)
    return path == pattern


def _is_coercion_allowed(
    path: str, pydantic_canonical: str, proto_canonical: str, context: str = ""
) -> bool:
    """Return True if the (pydantic, proto) mismatch at *path* is allowlisted.

    Patterns match either the bare field path or the context-qualified path
    (``"<ProtoMessage>.<path>"``) so a coercion can be scoped to one message.
    """
    qualified = f"{context}{path}"
    for pattern, (allowed_py, allowed_pr) in ALLOWED_COERCIONS.items():
        if _match_pattern(path, pattern) or _match_pattern(qualified, pattern):
            # Map key coercion: "map<int,*>" matches "map<int,...>"
            if allowed_py.startswith("map<") and "*>" in allowed_py:
                py_prefix = allowed_py.split(",")[0]  # "map<int"
                pr_prefix = allowed_pr.split(",")[0]  # "map<string"
                if pydantic_canonical.startswith(
                    py_prefix + ","
                ) and proto_canonical.startswith(pr_prefix + ","):
                    return True
                continue

            py_match = (
                pydantic_canonical == allowed_py
                or (allowed_py == "enum" and pydantic_canonical.startswith("enum:"))
                or (
                    allowed_py == "tuple<int,int>"
                    and pydantic_canonical == "tuple<int,int>"
                )
                or (allowed_py == "int" and pydantic_canonical == "int")
            )
            pr_match = (
                proto_canonical == allowed_pr
                or (allowed_pr == "list<int>" and proto_canonical.startswith("list<"))
                or (
                    allowed_pr == "string"
                    and proto_canonical in ("string", "optional<string>")
                )
            )
            if py_match and pr_match:
                return True
    return False


# ---------------------------------------------------------------------------
# Pydantic type normalization (spec §3)
# ---------------------------------------------------------------------------

# Types that should be treated as "string" even though they're not `str`
_STRING_LIKE_TYPES: set[str] = {
    "AnyUrl",
    "HttpUrl",
    "AnyHttpUrl",
    "FileUrl",
    "PostgresDsn",
    "RedisDsn",
    "MongoDsn",
    "KafkaDsn",
    "Url",
    "MultiHostUrl",
}


def _unwrap_annotated(tp: Any) -> Any:
    """Strip Annotated[...] wrapper, returning the inner type."""
    origin = get_origin(tp)
    if origin is typing.Annotated:
        return get_args(tp)[0]
    return tp


def _resolve_forward_ref(tp: Any) -> Any:
    if isinstance(tp, typing.ForwardRef):
        ref_name = tp.__forward_arg__
        try:
            from docling_core.types.doc import document as doc_module

            resolved = getattr(doc_module, ref_name, None)
            if resolved is not None:
                return resolved
        except Exception:
            pass
    return tp


def _normalize_pydantic_type(tp: Any) -> str:  # noqa: C901
    """Return a canonical string for a Pydantic type annotation."""
    tp = _unwrap_annotated(tp)
    tp = _resolve_forward_ref(tp)

    if tp is Any:
        return "Any"

    if tp is type(None):
        return "none"

    # Primitive types
    if tp is str:
        return "string"
    if tp is int:
        return "int"
    if tp is float:
        return "float"
    if tp is bool:
        return "bool"
    if tp is bytes:
        return "bytes"

    # Enum subclass
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return f"enum:{tp.__name__}"

    # URL-like types → string
    if isinstance(tp, type) and tp.__name__ in _STRING_LIKE_TYPES:
        return "string"

    # BaseModel subclass
    try:
        from pydantic import BaseModel

        if isinstance(tp, type) and issubclass(tp, BaseModel):
            return f"message:{tp.__name__}"
    except ImportError:
        pass

    origin = get_origin(tp)
    args = get_args(tp)

    # Optional[T] → "optional<T>"
    if origin is Union or origin is types.UnionType:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and len(args) == 2:
            return f"optional<{_normalize_pydantic_type(non_none[0])}>"
        inner = ",".join(_normalize_pydantic_type(a) for a in non_none)
        return f"union<{inner}>"

    # List[T] and Set[T] (proto repeated has no set type)
    if origin is list or origin is set:
        if args:
            inner = _normalize_pydantic_type(args[0])
            return f"list<{inner}>"
        return "list<any>"

    # Dict[K, V]
    if origin is dict:
        if args and len(args) == 2:
            k = _normalize_pydantic_type(args[0])
            v = _normalize_pydantic_type(args[1])
            return f"map<{k},{v}>"
        return "map<any,any>"

    # Tuple[T, T] → keep as tuple for allowlist matching
    if origin is tuple:
        if args:
            inner = ",".join(_normalize_pydantic_type(a) for a in args)
            return f"tuple<{inner}>"
        return "tuple<any>"

    # Literal["x"] → string
    if origin is typing.Literal:
        if args:
            enum_args = [a for a in args if isinstance(a, enum.Enum)]
            enum_types = {type(a) for a in enum_args}
            if len(enum_args) == len(args) and len(enum_types) == 1:
                enum_type = next(iter(enum_types))
                return f"enum:{enum_type.__name__}"
        return "string"

    # Fallback: use class name
    if isinstance(tp, type):
        return tp.__name__
    return str(tp)


def _collect_pydantic_fields(  # noqa: C901
    model_cls: Any,
    prefix: str = "",
    max_depth: Optional[int] = None,
    _depth: int = 0,
    _path_stack: Optional[set[type]] = None,
    _skip_wrapper_members: bool = True,
) -> dict[str, str]:
    """Collect Pydantic model fields, returning {dotted.path: canonical_type}.

    Only recurses into BaseModel subfields up to *max_depth* levels.
    """
    from pydantic import BaseModel

    result: dict[str, str] = {}
    if _path_stack is None:
        _path_stack = set()
    if isinstance(model_cls, type):
        if model_cls in _path_stack:
            return result
        _path_stack.add(model_cls)
    for name, field in model_cls.model_fields.items():
        path = f"{prefix}.{name}" if prefix else name
        tp = field.annotation
        canonical = _normalize_pydantic_type(tp)
        result[path] = canonical

        if max_depth is not None and _depth >= max_depth:
            continue

        # Recurse into BaseModel subclasses
        inner_tp = _unwrap_annotated(tp)
        inner_tp = _resolve_forward_ref(inner_tp)
        origin = get_origin(inner_tp)
        if origin is Union or (
            hasattr(types, "UnionType") and origin is types.UnionType
        ):
            args = get_args(inner_tp)
            non_none = [a for a in args if a is not type(None)]
            if len(non_none) == 1:
                inner_tp = non_none[0]

        if isinstance(inner_tp, type) and issubclass(inner_tp, BaseModel):
            if _skip_wrapper_members and inner_tp.__name__ in _WRAPPER_MEMBER_NAMES:
                continue
            if inner_tp.__name__ in _NESTED_LEAF_MODELS:
                continue
            result.update(
                _collect_pydantic_fields(
                    inner_tp,
                    path,
                    max_depth,
                    _depth + 1,
                    _path_stack,
                    _skip_wrapper_members,
                )
            )
            continue

        # List/Dict/Union containing BaseModel types
        origin = get_origin(inner_tp)
        args = get_args(inner_tp)
        if origin is list and args:
            item = _unwrap_annotated(args[0])
            item = _resolve_forward_ref(item)
            if isinstance(item, type) and issubclass(item, BaseModel):
                if _skip_wrapper_members and item.__name__ in _WRAPPER_MEMBER_NAMES:
                    continue
                if item.__name__ in _NESTED_LEAF_MODELS:
                    continue
                result.update(
                    _collect_pydantic_fields(
                        item,
                        path,
                        max_depth,
                        _depth + 1,
                        _path_stack,
                        _skip_wrapper_members,
                    )
                )
            else:
                nested_origin = get_origin(item)
                nested_args = get_args(item)
                if nested_origin is list and nested_args:
                    nested_item = _unwrap_annotated(nested_args[0])
                    nested_item = _resolve_forward_ref(nested_item)
                    if isinstance(nested_item, type) and issubclass(
                        nested_item, BaseModel
                    ):
                        if (
                            _skip_wrapper_members
                            and nested_item.__name__ in _WRAPPER_MEMBER_NAMES
                        ):
                            continue
                        result.update(
                            _collect_pydantic_fields(
                                nested_item,
                                path,
                                max_depth,
                                _depth + 1,
                                _path_stack,
                                _skip_wrapper_members,
                            )
                        )
                elif nested_origin is Union or nested_origin is types.UnionType:
                    for union_item in nested_args:
                        union_item = _unwrap_annotated(union_item)
                        union_item = _resolve_forward_ref(union_item)
                        if isinstance(union_item, type) and issubclass(
                            union_item, BaseModel
                        ):
                            if (
                                _skip_wrapper_members
                                and union_item.__name__ in _WRAPPER_MEMBER_NAMES
                            ):
                                continue
                            result.update(
                                _collect_pydantic_fields(
                                    union_item,
                                    path,
                                    max_depth,
                                    _depth + 1,
                                    _path_stack,
                                    _skip_wrapper_members,
                                )
                            )
        elif origin is dict and args and len(args) == 2:
            val = _unwrap_annotated(args[1])
            val = _resolve_forward_ref(val)
            if isinstance(val, type) and issubclass(val, BaseModel):
                if _skip_wrapper_members and val.__name__ in _WRAPPER_MEMBER_NAMES:
                    continue
                result.update(
                    _collect_pydantic_fields(
                        val,
                        path,
                        max_depth,
                        _depth + 1,
                        _path_stack,
                        _skip_wrapper_members,
                    )
                )
        elif origin is Union or origin is types.UnionType:
            # Don't recurse into union member fields.  Union variants are
            # matched at the type level (_types_compatible handles oneof
            # wrappers).  Recursing would emit "missing in proto" warnings
            # for every sub-field of every variant since proto represents
            # them through a oneof wrapper with different paths.
            pass

    if isinstance(model_cls, type):
        _path_stack.remove(model_cls)

    return result


# ---------------------------------------------------------------------------
# Proto type normalization (spec §4)
# ---------------------------------------------------------------------------
_PROTO_TYPE_MAP = {
    descriptor_mod.FieldDescriptor.TYPE_STRING: "string",
    descriptor_mod.FieldDescriptor.TYPE_BOOL: "bool",
    descriptor_mod.FieldDescriptor.TYPE_BYTES: "bytes",
    descriptor_mod.FieldDescriptor.TYPE_DOUBLE: "float",
    descriptor_mod.FieldDescriptor.TYPE_FLOAT: "float",
    descriptor_mod.FieldDescriptor.TYPE_INT32: "int32",
    descriptor_mod.FieldDescriptor.TYPE_INT64: "int64",
    descriptor_mod.FieldDescriptor.TYPE_SINT32: "int32",
    descriptor_mod.FieldDescriptor.TYPE_SINT64: "int64",
    descriptor_mod.FieldDescriptor.TYPE_SFIXED32: "int32",
    descriptor_mod.FieldDescriptor.TYPE_SFIXED64: "int64",
    descriptor_mod.FieldDescriptor.TYPE_FIXED32: "int32",
    descriptor_mod.FieldDescriptor.TYPE_FIXED64: "int64",
    descriptor_mod.FieldDescriptor.TYPE_UINT32: "int32",
    descriptor_mod.FieldDescriptor.TYPE_UINT64: "int64",
}


def _normalize_proto_field(field: descriptor_mod.FieldDescriptor) -> str:
    """Return a canonical string for a single proto field descriptor."""
    if field.type == descriptor_mod.FieldDescriptor.TYPE_ENUM:
        base = f"enum:{field.enum_type.name}"
    elif field.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE:
        msg = field.message_type
        if msg.GetOptions().map_entry:
            key_f = msg.fields_by_name["key"]
            val_f = msg.fields_by_name["value"]
            return (
                f"map<{_normalize_proto_field(key_f)},{_normalize_proto_field(val_f)}>"
            )
        base = f"message:{msg.name}"
    else:
        base = _PROTO_TYPE_MAP.get(field.type, f"unknown:{field.type}")

    # Repeated (but not map)
    if field.is_repeated and not (
        field.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE
        and field.message_type.GetOptions().map_entry
    ):
        return f"list<{base}>"

    # Optional presence (scalars only; messages always have presence in proto3)
    if field.has_presence and field.type != descriptor_mod.FieldDescriptor.TYPE_MESSAGE:
        return f"optional<{base}>"

    return base


def _collect_proto_fields(  # noqa: C901
    descriptor: descriptor_mod.Descriptor,
    prefix: str = "",
    max_depth: Optional[int] = None,
    _depth: int = 0,
    _path_stack: Optional[set[str]] = None,
) -> dict[str, str]:
    """Collect proto fields, returning {dotted.path: canonical_type}.

    Only recurses into sub-messages up to *max_depth* levels.
    """
    result: dict[str, str] = {}
    if _path_stack is None:
        _path_stack = set()
    if descriptor.full_name in _path_stack:
        return result
    _path_stack.add(descriptor.full_name)

    if descriptor.name in _ONEOF_WRAPPER_MESSAGES:
        _path_stack.remove(descriptor.full_name)
        return result

    # Handle real oneof groups (not synthetic proto3 optional presence)
    oneofs_handled: set[str] = set()
    for oneof in descriptor.oneofs:
        if oneof.name.startswith("_"):
            continue
        if descriptor.name in _ONEOF_WRAPPER_MESSAGES:
            continue
        path = f"{prefix}.{oneof.name}" if prefix else oneof.name
        members = [_normalize_proto_field(f) for f in oneof.fields]
        if len(members) > 1:
            result[path] = f"union<{','.join(members)}>"
            for f in oneof.fields:
                oneofs_handled.add(f.name)

    for field in descriptor.fields:
        if field.name in oneofs_handled:
            continue
        path = f"{prefix}.{field.name}" if prefix else field.name
        if (
            descriptor.name in _BASE_FIELD_WRAPPERS
            and field.name == _BASE_FIELD_WRAPPERS[descriptor.name]
        ):
            if (
                field.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE
                and not field.message_type.GetOptions().map_entry
            ):
                result.update(
                    _collect_proto_fields(
                        field.message_type,
                        prefix,
                        max_depth,
                        _depth + 1,
                        _path_stack,
                    )
                )
            continue

        if (
            field.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE
            and field.message_type.name in _LIST_PRESENCE_WRAPPERS
        ):
            inner = field.message_type.fields_by_name[
                _LIST_PRESENCE_WRAPPERS[field.message_type.name]
            ]
            result[path] = f"optional<{_normalize_proto_field(inner)}>"
            if inner.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE and (
                max_depth is None or _depth < max_depth
            ):
                result.update(
                    _collect_proto_fields(
                        inner.message_type,
                        path,
                        max_depth,
                        _depth + 1,
                        _path_stack,
                    )
                )
            continue

        canonical = _normalize_proto_field(field)
        result[path] = canonical

        # Recurse into messages (handle maps separately)
        if field.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE:
            if field.message_type.GetOptions().map_entry:
                if max_depth is None or _depth < max_depth:
                    val_f = field.message_type.fields_by_name["value"]
                    if (
                        val_f.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE
                        and val_f.message_type.name not in _PROTO_LEAF_MESSAGES
                    ):
                        result.update(
                            _collect_proto_fields(
                                val_f.message_type,
                                path,
                                max_depth,
                                _depth + 1,
                                _path_stack,
                            )
                        )
            elif field.message_type.name in _PROTO_LEAF_MESSAGES:
                pass
            elif max_depth is None or _depth < max_depth:
                result.update(
                    _collect_proto_fields(
                        field.message_type,
                        path,
                        max_depth,
                        _depth + 1,
                        _path_stack,
                    )
                )

    _path_stack.remove(descriptor.full_name)
    return result


# ---------------------------------------------------------------------------
# Type compatibility (spec §5)
# ---------------------------------------------------------------------------
def _types_compatible(  # noqa: C901
    pydantic_canonical: str, proto_canonical: str
) -> bool:
    """Return True if the two canonical types are compatible."""
    if pydantic_canonical == proto_canonical:
        return True

    # int ↔ any int32/int64
    if pydantic_canonical == "int" and proto_canonical in ("int32", "int64"):
        return True

    # float ↔ float/double (proto normalizes both to "float")
    if pydantic_canonical == "float" and proto_canonical == "float":
        return True

    # string ↔ string
    if pydantic_canonical == "string" and proto_canonical in (
        "string",
        "optional<string>",
    ):
        return True

    # optional<T> ↔ T or optional<T>
    if pydantic_canonical.startswith("optional<") and pydantic_canonical.endswith(">"):
        inner = pydantic_canonical[9:-1]
        if _types_compatible(inner, proto_canonical):
            return True
    if proto_canonical.startswith("optional<") and proto_canonical.endswith(">"):
        inner = proto_canonical[9:-1]
        if _types_compatible(pydantic_canonical, inner):
            return True

    # Tuple ↔ named message (e.g. tuple<int,int> ↔ message:IntSpan)
    if pydantic_canonical.startswith("tuple<") and proto_canonical.startswith(
        "message:"
    ):
        proto_msg_name = proto_canonical[8:]
        expected_msg = _TUPLE_MESSAGE_EQUIVALENCES.get(pydantic_canonical)
        if expected_msg == proto_msg_name:
            return True

    # SecretStr / Path / URL types serialize as proto string on the wire.
    if pydantic_canonical in _STRING_COMPATIBLE_TYPES and proto_canonical == "string":
        return True

    # Union containing string-compatible types ↔ string
    # e.g. union<string,Path> ↔ string (Path serializes to string on the wire)
    if pydantic_canonical.startswith("union<") and proto_canonical == "string":
        inner = pydantic_canonical[6:-1]
        parts = [p.strip() for p in inner.split(",")]
        if all(p == "string" or p in _STRING_COMPATIBLE_TYPES for p in parts):
            return True

    # message:Foo ↔ message:Foo, or Foo is a oneof wrapper for Bar
    if pydantic_canonical.startswith("message:") and proto_canonical.startswith(
        "message:"
    ):
        if pydantic_canonical == proto_canonical:
            return True
        py_name = pydantic_canonical[8:]
        pr_name = proto_canonical[8:]
        if _MESSAGE_NAME_EQUIVALENCES.get(py_name) == pr_name:
            return True
        wrapped = _ONEOF_WRAPPER_MESSAGES.get(pr_name)
        if wrapped and py_name in wrapped:
            return True
        return False

    # union<message:A,message:B,...> ↔ oneof wrapper message (Source/Target).
    # Arm-level shapes are validated per member; here only the wrapper
    # relationship is asserted.
    if pydantic_canonical.startswith("union<") and proto_canonical.startswith(
        "message:"
    ):
        return proto_canonical[8:] in _ONEOF_WRAPPER_MESSAGES

    # map<string,Any> ↔ Struct
    if pydantic_canonical == "map<string,Any>" and proto_canonical == "message:Struct":
        return True

    # enum:Foo ↔ enum:Foo
    if pydantic_canonical.startswith("enum:") and proto_canonical.startswith("enum:"):
        return pydantic_canonical == proto_canonical

    # list<T> ↔ list<T>
    if pydantic_canonical.startswith("list<") and proto_canonical.startswith("list<"):
        py_inner = pydantic_canonical[5:-1]
        pr_inner = proto_canonical[5:-1]
        # Union list vs oneof wrapper message
        if py_inner.startswith("union<") and pr_inner.startswith("message:"):
            return True
        return _types_compatible(py_inner, pr_inner)

    # map<K,V> ↔ map<K,V>
    if pydantic_canonical.startswith("map<") and proto_canonical.startswith("map<"):
        py_inner = pydantic_canonical[4:-1]
        pr_inner = proto_canonical[4:-1]
        py_parts = py_inner.split(",", 1)
        pr_parts = pr_inner.split(",", 1)
        if len(py_parts) == 2 and len(pr_parts) == 2:
            return _types_compatible(py_parts[0], pr_parts[0]) and _types_compatible(
                py_parts[1], pr_parts[1]
            )

    # union ↔ union (loose)
    if pydantic_canonical.startswith("union<") and proto_canonical.startswith("union<"):
        return True

    return False


# ---------------------------------------------------------------------------
# Cardinality checks (spec §2)
# ---------------------------------------------------------------------------
def _check_cardinality(
    path: str, pydantic_canonical: str, proto_canonical: str
) -> Optional[str]:
    """Return an error message if cardinality mismatches, else None."""
    proto_is_list = proto_canonical.startswith("list<")
    proto_is_map = proto_canonical.startswith("map<")
    proto_is_union = proto_canonical.startswith("union<")

    py_is_list = pydantic_canonical.startswith("list<")
    py_is_map = pydantic_canonical.startswith("map<")
    py_is_union = pydantic_canonical.startswith("union<")

    # optional<list<T>> is list-like for proto3 repeated fields (absent => empty).
    py_is_optional_list = pydantic_canonical.startswith(
        "optional<list<"
    ) and pydantic_canonical.endswith(">")
    if (
        proto_is_list
        and not py_is_list
        and not py_is_optional_list
        and not pydantic_canonical.startswith("tuple<")
    ):
        return (
            f"Cardinality mismatch at '{path}': proto is repeated ({proto_canonical}) "
            f"but Pydantic is not list-like ({pydantic_canonical})"
        )
    # optional<map<K,V>> is map-like for proto3 map fields: proto has no null
    # map, so None and {} share the empty encoding (absent => empty).
    py_is_optional_map = pydantic_canonical.startswith(
        "optional<map<"
    ) and pydantic_canonical.endswith(">")
    if proto_is_map and not py_is_map and not py_is_optional_map:
        return (
            f"Cardinality mismatch at '{path}': proto is map ({proto_canonical}) "
            f"but Pydantic is not dict-like ({pydantic_canonical})"
        )
    if proto_is_union and not py_is_union:
        return (
            f"Cardinality mismatch at '{path}': proto is oneof ({proto_canonical}) "
            f"but Pydantic is not union-like ({pydantic_canonical})"
        )
    return None


# ---------------------------------------------------------------------------
# Public API (spec §10)
# ---------------------------------------------------------------------------
def _resolve_alias(path: str, fields: dict[str, str]) -> Optional[str]:
    parts = path.split(".")
    if not parts:
        return None
    last = parts[-1]
    alias = _FIELD_NAME_ALIASES.get(last)
    if not alias:
        return None
    candidate = ".".join([*parts[:-1], alias])
    return candidate if candidate in fields else None


def _compare_fields(  # noqa: C901
    pydantic_fields: dict[str, str],
    proto_fields: dict[str, str],
    context: str,
) -> tuple[list[str], list[str], list[str], list[str]]:
    mismatches: list[str] = []
    allowed: list[str] = []
    missing_proto: list[str] = []
    missing_pydantic: list[str] = []

    # Paths whose mismatch was allowlisted; their sub-fields are by definition
    # represented differently on the two sides and must not be re-reported.
    coerced_paths: set[str] = set()

    all_paths = set(pydantic_fields.keys()) | set(proto_fields.keys())
    for path in sorted(all_paths):
        py_type = pydantic_fields.get(path)
        pr_type = proto_fields.get(path)

        if any(path.startswith(parent + ".") for parent in coerced_paths):
            continue

        if py_type is None and pr_type is not None:
            # --- Suppression rulesets for proto-only paths ---
            # custom_fields: Pydantic uses get_custom_part() method, not a
            # declared model field.  Proto uses map<string, Value>.
            if ".custom_fields" in path:
                continue
            # Proto-only structural prefixes (e.g., TableRow grid).
            if any(
                path == pfx or path.startswith(pfx + ".")
                for pfx in _PROTO_ONLY_PREFIXES
            ):
                continue
            # Enrichment fields that re-express (or extend) a Pydantic source
            # already covered under another wire name / message.
            if any(part in _PROTO_ONLY_FIELD_NAMES for part in path.split(".")):
                continue
            if f"{context}{path}" in _PROTO_ONLY_QUALIFIED_FIELDS:
                continue
            # Enum fallback *_raw companion fields.
            parts = path.rsplit(".", 1)
            if (parts[-1] if len(parts) > 1 else path) in _RAW_FALLBACK_SUFFIXES:
                continue
            alias = _resolve_alias(path, pydantic_fields)
            if alias is not None:
                py_type = pydantic_fields.get(alias)
            else:
                missing_pydantic.append(f"{context}{path}")
                continue
        if pr_type is None and py_type is not None:
            # Suppress Pydantic discriminator fields absorbed by a parent
            # proto oneof tag.  `context` looks like "TrackSource." for
            # oneof wrapper member walks; we strip the trailing dot.
            ctx_msg = context.rstrip(".") if context.endswith(".") else context
            discriminators = _PYDANTIC_ONLY_DISCRIMINATORS.get(ctx_msg, set())
            if path in discriminators:
                continue
            alias = _resolve_alias(path, proto_fields)
            if alias is not None:
                pr_type = proto_fields.get(alias)
            else:
                missing_proto.append(f"{context}{path}")
                continue

        assert py_type is not None and pr_type is not None

        card_err = _check_cardinality(path, py_type, pr_type)
        if card_err is not None:
            if _is_coercion_allowed(path, py_type, pr_type, context):
                allowed.append(f"{context}{path}: {py_type} ↔ {pr_type}")
                coerced_paths.add(path)
            else:
                mismatches.append(f"{context}{card_err}")
            continue

        if _types_compatible(py_type, pr_type):
            continue

        if _is_coercion_allowed(path, py_type, pr_type, context):
            allowed.append(f"{context}{path}: {py_type} ↔ {pr_type}")
            coerced_paths.add(path)
            continue

        mismatches.append(
            f"{context}Type mismatch at '{path}': Pydantic={py_type}, Proto={pr_type}"
        )

    return mismatches, allowed, missing_proto, missing_pydantic


def validate_docling_document_schema() -> None:
    """Compare Pydantic DoclingDocument against proto descriptor at startup.

    Raises RuntimeError on incompatible type mismatches (not in allowlist).
    Logs warnings for missing fields.
    Logs info for allowed coercions.
    """
    from docling_core.proto.gen.ai.docling.core.v1 import docling_document_pb2 as pb2
    from docling_core.types.doc.document import DoclingDocument

    pydantic_fields = _collect_pydantic_fields(DoclingDocument)
    proto_fields = _collect_proto_fields(pb2.DoclingDocument.DESCRIPTOR)

    mismatches, allowed, missing_proto, missing_pydantic = _compare_fields(
        pydantic_fields, proto_fields, context=""
    )

    # Validate each oneof wrapper member against its concrete proto message.
    from docling_core.types.doc import document as doc_module

    for members in _ONEOF_WRAPPER_MESSAGES.values():
        for member_name in members:
            model_cls = getattr(doc_module, member_name, None)
            if model_cls is None:
                continue
            descriptor = pb2.DESCRIPTOR.message_types_by_name.get(member_name)
            if descriptor is None:
                continue
            py_fields = _collect_pydantic_fields(model_cls)
            pr_fields = _collect_proto_fields(descriptor)
            ctx = f"{member_name}."
            m, a, mp, md = _compare_fields(py_fields, pr_fields, context=ctx)
            mismatches.extend(m)
            allowed.extend(a)
            missing_proto.extend(mp)
            missing_pydantic.extend(md)

    # Report
    if missing_proto:
        _log.warning(
            "Fields in Pydantic but not in proto (%d): %s",
            len(missing_proto),
            ", ".join(missing_proto),
        )
    extension_paths = [
        path for path in missing_pydantic if _is_documented_wire_extension(path)
    ]
    unexpected_proto = [
        path for path in missing_pydantic if path not in extension_paths
    ]
    if extension_paths:
        _log.info(
            "DoclingDocument wire extensions absorbed (%d paths). "
            "These are the docling-core PARITY.md wire extensions; "
            "the Pydantic model has no slot for them.",
            len(extension_paths),
        )
    if unexpected_proto:
        _log.warning(
            "Fields in proto but not in Pydantic (%d): %s",
            len(unexpected_proto),
            ", ".join(unexpected_proto),
        )
    if allowed:
        _log.info(
            "Allowed coercions (%d): %s",
            len(allowed),
            "; ".join(allowed),
        )
    if mismatches:
        detail = "\n  ".join(mismatches)
        raise RuntimeError(
            f"DoclingDocument schema validation failed with {len(mismatches)} "
            f"type mismatch(es):\n  {detail}"
        )

    _log.info(
        "DoclingDocument schema validation passed: %d Pydantic fields, %d proto fields",
        len(pydantic_fields),
        len(proto_fields),
    )


def validate_serve_types_schema() -> None:
    """Compare serve request models against docling_serve_types proto descriptors.

    Raises RuntimeError on incompatible type mismatches (not in allowlist).
    Logs warnings for missing fields.
    """
    from docling.datamodel.base_models import ErrorItem
    from docling.datamodel.extraction import (
        DocumentScope,
        ExtractionItem,
        ExtractionSpec,
        PageScope,
        VlmInferenceMetadata,
    )
    from docling.datamodel.extraction_options import (
        ExtractionVlmModelSpec,
        ExtractionVlmOptions,
    )
    from docling.datamodel.pipeline_options import OcrOptions
    from docling.datamodel.service.callbacks import (
        CallbackSpec,
        DocumentCompletedItem,
        ProcessedDocsItem,
        ProgressDocumentCompleted,
        ProgressSetNumDocs,
        ProgressTaskCompleted,
        ProgressUpdateProcessed,
    )
    from docling.datamodel.service.options import (
        ConvertDocumentsOptions,
        ExtractDocumentsOptions,
    )
    from docling.datamodel.service.requests import (
        AzureBlobSourceRequest,
        BatchConvertSourcesRequest,
        ConvertSourcesRequest,
        ExtractSourcesRequest,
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
        ChunkDocumentResponse,
        ChunkedDocumentResultItem,
        ConfidenceScores,
        ConvertDocumentResponse,
        DocumentArtifactItem,
        DocumentResultItem,
        ExtractDocumentResponse,
        ExtractionDocumentResult,
        ExtractionTaskResult,
        PresignedUrlConvertDocumentResponse,
        PresignedUrlConvertResponse,
        PublicFailureInfo,
        TaskFailureResult,
        TaskStatusResponse,
        ZipArchiveResult,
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
    from docling.datamodel.service.tasks import TaskProcessingMeta
    from docling.models.inference_engines.vlm.base import BaseVlmEngineOptions

    from docling_serve.capabilities import (
        CapabilitiesResponse,
        ExtractionCapabilities,
        ExtractionInputCapabilities,
        FeatureCapabilities,
        LimitsCapabilities,
        PipelineCapabilities,
        PresetInfo,
        StageCapabilities,
        TargetCapabilities,
    )
    from docling_serve.policy import ALL_SOURCE_TYPES, ALL_TARGET_TYPES

    from .gen.ai.docling.serve.v1 import docling_serve_types_pb2 as pb2

    # A new engine message that embeds OcrOptionsBase flattens the same way.
    for proto_name, desc in pb2.DESCRIPTOR.message_types_by_name.items():
        base = desc.fields_by_name.get("base")
        if (
            base is not None
            and base.type == descriptor_mod.FieldDescriptor.TYPE_MESSAGE
            and base.message_type is not None
            and base.message_type.name == "OcrOptionsBase"
        ):
            _BASE_FIELD_WRAPPERS[proto_name] = "base"

    pairs: list[tuple[type, str]] = [
        (ConvertDocumentsOptions, "ConvertDocumentOptions"),
        (FileSourceRequest, "FileSource"),
        (HttpSourceRequest, "HttpSource"),
        (S3SourceRequest, "S3Source"),
        (AzureBlobSourceRequest, "AzureBlobSource"),
        (GoogleCloudStorageSourceRequest, "GoogleCloudStorageSource"),
        (GoogleDriveSourceRequest, "GoogleDriveSource"),
        (GenericSourceRequest, "GenericSource"),
        (InBodyTarget, "InBodyTarget"),
        (ZipTarget, "ZipTarget"),
        (S3Target, "S3Target"),
        (PutTarget, "PutTarget"),
        (PresignedUrlTarget, "PreSignedUrlTarget"),
        (AzureBlobTarget, "AzureBlobTarget"),
        (GoogleCloudStorageTarget, "GoogleCloudStorageTarget"),
        (GoogleDriveTarget, "GoogleDriveTarget"),
        (GenericTargetRequest, "GenericTarget"),
        # Request envelopes
        (ConvertSourcesRequest, "ConvertDocumentRequest"),
        (BatchConvertSourcesRequest, "BatchConvertDocumentRequest"),
        (CallbackSpec, "CallbackSpec"),
        # Response side
        (ErrorItem, "ErrorItem"),
        (ConfidenceScores, "ConfidenceScores"),
        (PublicFailureInfo, "PublicFailureInfo"),
        (ArtifactRef, "ArtifactRef"),
        (DocumentResultItem, "Document"),
        (DocumentArtifactItem, "DocumentArtifactItem"),
        (ConvertDocumentResponse, "ConvertDocumentResponse"),
        (ChunkedDocumentResultItem, "Chunk"),
        (ChunkDocumentResponse, "ChunkDocumentResponse"),
        (ZipArchiveResult, "ZipArchiveResult"),
        (PresignedUrlConvertDocumentResponse, "RemoteTargetResult"),
        (PresignedUrlConvertResponse, "PresignedArtifactResult"),
        (TaskFailureResult, "TaskFailureResult"),
        (TaskProcessingMeta, "TaskStatusMetadata"),
        (TaskStatusResponse, "TaskStatusPollResponse"),
        # Progress callbacks (mirrored on the stream envelope as TaskProgress)
        (ProgressSetNumDocs, "ProgressSetNumDocs"),
        (ProcessedDocsItem, "ProcessedDocsItem"),
        (ProgressUpdateProcessed, "ProgressUpdateProcessed"),
        (DocumentCompletedItem, "DocumentCompletedItem"),
        (ProgressDocumentCompleted, "ProgressDocumentCompleted"),
        (ProgressTaskCompleted, "ProgressTaskCompleted"),
        # Capabilities response
        (PresetInfo, "PresetInfo"),
        (StageCapabilities, "StageCapabilities"),
        (ExtractionInputCapabilities, "ExtractionInputCapabilities"),
        (ExtractionCapabilities, "ExtractionCapabilities"),
        (TargetCapabilities, "TargetCapabilities"),
        (PipelineCapabilities, "PipelineCapabilities"),
        (LimitsCapabilities, "LimitsCapabilities"),
        (FeatureCapabilities, "FeatureCapabilities"),
        (CapabilitiesResponse, "CapabilitiesResponse"),
        # Extraction request and result (serve v1.43 /v1/extract)
        (ExtractSourcesRequest, "ExtractDocumentRequest"),
        (ExtractionSpec, "ExtractionSpec"),
        (ExtractDocumentsOptions, "ExtractDocumentsOptions"),
        (ExtractionVlmOptions, "ExtractionVlmOptions"),
        (ExtractionVlmModelSpec, "ExtractionVlmModelSpec"),
        (BaseVlmEngineOptions, "BaseVlmEngineOptions"),
        (ExtractionTaskResult, "ExtractionTaskResult"),
        (ExtractDocumentResponse, "ExtractDocumentResponse"),
        (ExtractionDocumentResult, "ExtractionDocumentResult"),
        (ExtractionItem, "ExtractionItem"),
        (VlmInferenceMetadata, "VlmInferenceMetadata"),
        (DocumentScope, "DocumentScope"),
        (PageScope, "PageScope"),
    ]

    # Every concrete OcrOptions subclass is walked. A field slim adds later
    # shows up here as a Pydantic field the proto does not have. A new
    # subclass with no message is a hard failure.
    pending = list(OcrOptions.__subclasses__())
    while pending:
        ocr_cls = pending.pop()
        pending.extend(ocr_cls.__subclasses__())
        pairs.append((ocr_cls, ocr_cls.__name__))

    mismatches: list[str] = []
    allowed: list[str] = []
    missing_proto: list[str] = []
    missing_pydantic: list[str] = []
    total_py = 0
    total_pr = 0

    for model_cls, proto_name in pairs:
        descriptor = pb2.DESCRIPTOR.message_types_by_name.get(proto_name)
        if descriptor is None:
            mismatches.append(
                f"Missing proto message '{proto_name}' for {model_cls.__name__}"
            )
            continue
        py_fields = _collect_pydantic_fields(model_cls)
        pr_fields = _collect_proto_fields(descriptor)
        total_py += len(py_fields)
        total_pr += len(pr_fields)
        # Models declared with `extra="allow"` (the generic connector escape
        # hatches) have no declared field for their payload; the proto carries
        # those open extras as a single typed map<string, ScalarValue>. That
        # map is the wire form of the extras, not a proto-only divergence.
        if model_cls.model_config.get("extra") == "allow":
            for path in [p for p in pr_fields if "." not in p]:
                if pr_fields[path] == _SCALAR_EXTRAS_MAP:
                    allowed.append(
                        f"{proto_name}.{path}: extra='allow' -> {_SCALAR_EXTRAS_MAP}"
                    )
                    del pr_fields[path]
        # Context uses the proto message name so discriminator suppressions
        # (_PYDANTIC_ONLY_DISCRIMINATORS) resolve against wire message names.
        m, a, mp, md = _compare_fields(py_fields, pr_fields, context=f"{proto_name}.")
        mismatches.extend(m)
        allowed.extend(a)
        missing_proto.extend(mp)
        missing_pydantic.extend(md)

    # Oneof arm coverage vs policy connector kinds (generic is plugin escape hatch).
    source_arms = {
        f.name for f in pb2.Source.DESCRIPTOR.oneofs_by_name["source"].fields
    }
    target_arms = {
        f.name for f in pb2.Target.DESCRIPTOR.oneofs_by_name["target"].fields
    }
    expected_sources = set(ALL_SOURCE_TYPES) | {"generic"}
    expected_targets = set(ALL_TARGET_TYPES)
    missing_source_arms = sorted(expected_sources - source_arms)
    missing_target_arms = sorted(expected_targets - target_arms)
    if missing_source_arms:
        mismatches.append(f"Source oneof missing arms: {missing_source_arms}")
    if missing_target_arms:
        mismatches.append(f"Target oneof missing arms: {missing_target_arms}")

    if missing_proto:
        _log.warning(
            "Serve fields in Pydantic but not in proto (%d): %s",
            len(missing_proto),
            ", ".join(missing_proto),
        )
    if missing_pydantic:
        _log.warning(
            "Serve fields in proto but not in Pydantic (%d): %s",
            len(missing_pydantic),
            ", ".join(missing_pydantic),
        )
    if allowed:
        _log.info(
            "Serve allowed coercions (%d): %s",
            len(allowed),
            "; ".join(allowed),
        )
    if mismatches:
        detail = "\n  ".join(mismatches)
        raise RuntimeError(
            f"Serve types schema validation failed with {len(mismatches)} "
            f"issue(s):\n  {detail}"
        )

    _log.info(
        "Serve types schema validation passed: %d Pydantic fields, %d proto fields",
        total_py,
        total_pr,
    )
