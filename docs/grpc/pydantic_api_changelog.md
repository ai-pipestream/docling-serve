# Pydantic API Changelog (upstream model → gRPC wire)

This is the record of every **additive or breaking change in the Pydantic
layer** that the ai-pipestream gRPC fork has had to absorb, and how each one
was accommodated in protobuf. The Pydantic models are the system of record:

- `docling-core` — `DoclingDocument` and its members (`docling_document.proto`)
- `docling` / `docling-slim` — engine enums and option models the request
  surface references (`InputFormat`, `OutputFormat`, `PdfBackend`,
  `ProcessingPipeline`, `VlmModelType`, `HeadingHierarchyOptions`, …)
- `docling-serve` — `ConvertDocumentsRequestOptions`, connector
  sources/targets, `ServicePolicy` (`docling_serve_types.proto`)

Out of scope here: fork-owned proto extensions that have no Pydantic
counterpart (see `proto/ai/docling/core/v1/PARITY.md` in docling-core), the
fork-owned `StreamDocument` service, and upstream fixes that did not change a
model. Field numbers below are the proto tags that were assigned.

Conventions used when accommodating a change:

- Closed proto enum + `*_raw` string companion for every Pydantic enum, so an
  unknown value survives version skew.
- Typed messages for nested option models; `map<string, ScalarValue>` only
  where upstream is genuinely `dict[str, Any]`.
- New fields land on the message that mirrors the Pydantic model that owns
  them. No JSON bridge on the typed path.

## Baseline (2026-06-22)

Fork cut from docling-core **2.83.1** (schema **1.10.0**), docling-serve
**1.25.0**, docling-slim **2.104**, docling-jobkit **1.23**. The initial
proto already carried everything on those models, including the
`VlmModelType` values that upstream had added shortly before
(`NANONETS_OCR2*`, `GLMOCR*`, `LIGHTONOCR*`, `DEEPSEEKOCR_OLLAMA`,
`GRANITEDOCLING*`) and `InputFormat.LATEX/VTT`, `OutputFormat.VTT/DOCLANG`.

## 2026-06-23 — docling-core 2.84 (OpenDocument formats, chart serialization)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `PictureClassificationLabel.OTHER_CHART` added | additive | core | `PICTURE_CLASSIFICATION_LABEL_OTHER_CHART` in the closed enum; round-trip test added. |
| `DocItemLabel.CHART` deprecated in favour of `PICTURE` + `other_chart` meta classification | behavioural | core | No wire change. `DOC_ITEM_LABEL_CHART = 2` stays (still a valid Pydantic value; enums are append-only). |

## 2026-07-02 — docling-serve 1.26, docling-jobkit 2.x

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ServicePolicy.s3_enabled` removed; replaced by `allowed_target_types` plus S3 source/target pairing rules | **breaking** | serve | No wire change. gRPC policy bridge re-pointed at the REST `policy.py` rules; disallowed target types abort with `INVALID_ARGUMENT`. Fake-service S3 tests rewritten. |

## 2026-07-24 — docling-serve 1.27, docling-jobkit 3.0, docling-slim 2.113

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| Connector sources/targets moved to `docling.datamodel.service` | **breaking** (import surface) | jobkit/serve | No wire change. `mapping.py` imports and source/target pairing reuse the upstream module. |
| `InputFormat` gained `DOC`, `PPT`, `XLS`, `ODT`, `ODS`, `ODP`, `XML_DOCLANG`, `DCLX`, `EMAIL`, `EPUB`, `VIDEO`, `BOXNOTE` | additive | engine | `INPUT_FORMAT_*` tags 18–29; `_map_input_format` entries. |
| `OutputFormat` gained `DCLX`, `CHUNKS` | additive | engine | `OUTPUT_FORMAT_DCLX = 10`, `OUTPUT_FORMAT_CHUNKS = 11`. |

## 2026-08-07 — docling-serve 1.29, docling-jobkit 3.3, docling-slim 2.118

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ConvertDocumentsRequestOptions.do_pdf_heading_hierarchy`, `pdf_heading_hierarchy_options` (`HeadingHierarchyOptions`: `enabled`, `use_bookmarks`, `use_numbering`, `use_style`, `numbering_schemes`, `max_level`, `bookmark_match_threshold`) | additive | serve/engine | `ConvertDocumentOptions` 45, 46; new `HeadingHierarchyOptions` message (fields 1–7). |
| `ConvertDocumentsRequestOptions.include_page_images` | additive | serve | `ConvertDocumentOptions.include_page_images = 44`. |
| `page_range` typed as a `(start, end)` tuple | tightened | serve | `repeated int32 page_range` → `optional ai.docling.core.v1.IntSpan page_range = 12` (same tag, typed). |
| `vlm_pipeline_model_local` / `vlm_pipeline_model_api` became typed models | tightened | serve | `optional string` → `VlmModelLocal` / `VlmModelApi` messages at 27 / 28 (`VlmEngineType` enum, `EngineModelConfig`, `ApiModelConfig`, `VlmModelSpec`). |
| `vlm_pipeline_custom_config` became `VlmConvertOptions` | tightened | serve | `google.protobuf.Struct` → typed `VlmConvertOptions` at 33 (`BaseVlmEngineOptions`, `scale`, `max_size`, `batch_size`, `force_backend_text`). |
| `picture_description_custom_config`, `code_formula_custom_config`, `table_structure_custom_config`, `layout_custom_config`, `ocr_custom_config`, `picture_classification_custom_config` | additive | serve | 34, 35, 36, 37, 39, 43. Typed messages where upstream has a model (`PictureDescriptionVlmEngineOptions`, `CodeFormulaVlmOptions`); `map<string, ScalarValue>` where upstream is `dict[str, Any]`. |
| Picture classification allow/deny lists and min confidence on description/classification options | additive | engine | `repeated PictureClassificationLabel classification_allow/deny`, `classification_min_confidence` on the relevant option messages; `PictureClassificationLabel` closed enum (0–40). |
| Chunker export options `use_markdown_images`, `image_placeholder` | additive | serve | Fields 3/4 and 6/7 on the hierarchical and hybrid chunking option messages. |
| Connectors: `AzureBlobSource/Target`, `GoogleCloudStorageSource/Target`, `GoogleDriveSource/Target`, plugin `GenericSource` (`kind` + attributes) | additive | jobkit/serve | `Source` oneof 4–7, `Target` oneof 6–8; typed credential messages; `map<string, ScalarValue> attributes` for the plugin source. |
| `max_num_elements` on S3 / Azure / GCS sources and targets | additive | jobkit | `optional int32 max_num_elements` on each connector message. |

## 2026-08-14 — docling-slim 2.120

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `HeadingHierarchyOptions.use_font_style`, `style_size_tolerance` | additive | engine | `HeadingHierarchyOptions` 8, 9. |

## 2026-08-23 — docling-serve 1.31, docling-slim 2.121, docling-jobkit 3.4

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `InputFormat.IWORK_PAGES`, `InputFormat.EBCDIC` | additive | engine | `INPUT_FORMAT_IWORK_PAGES = 30`, `INPUT_FORMAT_EBCDIC = 31`. |

## 2026-08-28 — docling-slim 2.123

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ConvertDocumentsRequestOptions.md_compact_tables` | additive | serve | `ConvertDocumentOptions.md_compact_tables = 47`. |

## 2026-09-03 — docling-serve 1.32, docling-slim 2.124, docling-core 2.94

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `OutputFormat.LATEX` | additive | engine | `OUTPUT_FORMAT_LATEX = 12`; `DocumentExports.latex = 7`, produced with `LaTeXDocSerializer` only when requested. |
| In-body `doclang_content` on the export result | additive | serve | `DocumentExports.doclang = 6`. |
| Azure Blob presigned artifact storage | additive | serve | No proto change: this is server configuration, not a request option. |

## 2026-09-05 — docling-core 2.95, docling-slim 2.125 / 2.126

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `PdfBackend.THREADED_DOCLING_PARSE` (present since ~2.124, now the upstream default) | additive | engine | `PDF_BACKEND_THREADED_DOCLING_PARSE = 6`; drift guard `test_pdf_backend_proto_covers_pydantic`. |
| `ProcessingPipeline.NATIVE` — model-free PDF text/image extraction (slim 2.126) | additive | engine | `PROCESSING_PIPELINE_NATIVE = 5` reserved now; mapping resolves it via `getattr` so the tag is live the moment the pin can move. A request for it on an engine that lacks it is rejected with `INVALID_ARGUMENT` instead of silently falling back to the default pipeline. Drift guard `test_processing_pipeline_proto_covers_pydantic`. |
| `PdfDestinationKind`, `PdfDestination`, `PdfTableOfContents.destination` | additive | core (parse layer) | No proto change. These live on `ParsedPdfDocument`, which is not carried on the gRPC document wire. The fork's `DoclingDocument.outline` (`OutlineEntry`, field 18) is a separate concept and unchanged. |
| Chandra-OCR MLX minimum-version gate | runtime only | engine | None. Not a `VlmModelType` value. |

## 2026-09-05 — response-side parity (docling-serve 1.32 REST surface)

This pass closes the gap between what the REST client can receive and what
the gRPC wire could express. Everything below mirrors an existing Pydantic
response/request model; nothing here is fork-invented. Wire-breaking changes
are marked; the previous tags are `reserved` in the IDL.

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `GET /v1/result` returns a union: `ConvertDocumentResponse` / `ZipArchiveResult` / `PresignedUrlConvertDocumentResponse` (`RemoteTargetResult`) / `PresignedUrlConvertResponse` (`PresignedArtifactResult`) / `TaskFailureResult` | **breaking** (wire) | serve | `ConvertSourceResponse`, `ConvertSourceStreamResponse`, `GetConvertResultResponse` gained `oneof result { response = 1; zip_archive = 2; remote_target = 3; presigned_artifacts = 4; failure = 5; }`. `ChunkHierarchicalSourceResponse`, `ChunkHybridSourceResponse`, `GetChunkResultResponse`: `oneof result { response = 1; failure = 2; }`. The `response` arm keeps tag 1, so existing clients reading `.response.document` are unaffected. Server dispatches on the `DoclingTaskResult.result` type (`set_convert_result` / `set_chunk_result`); an unexpected member aborts `FAILED_PRECONDITION`. |
| `ConfidenceScores` (`parse_score`, `layout_score`, `table_score`, `ocr_score`, `mean_score`, `low_score`, `mean_grade`, `low_grade`) on `DocumentResultItem`, `ConvertDocumentResponse`, `DocumentArtifactItem` | additive | serve | New `ConfidenceScores` message; `QualityGrade` closed enum (+ `mean_grade_raw`, `low_grade_raw`). `ConvertDocumentResponse.confidence = 7`, `Document.confidence = 7`, `DocumentArtifactItem.confidence = 8`. |
| `PublicFailureInfo` (`category`, `message`, `retryable`, `phase`, `details`) | additive | serve | New message; `FailureCategory` and `FailurePhase` closed enums (+ `*_raw`). Carried by `TaskFailureResult.failure`, `TaskStatusPollResponse.failure = 9`, `ProgressTaskCompleted.failure`, `StreamError.failure = 5`. |
| `ArtifactRef` (`artifact_type`, `mime_type`, `uri`, `url_expires_at`) and `DocumentArtifactItem` (`source_index`, `source_uri`, `filename`, `status`, `errors`, `timings`, `artifacts`, `confidence`) | additive | serve | New messages. `ArtifactType` closed enum (+ `artifact_type_raw`); `url_expires_at` is ISO-8601 (`optional string`). |
| `ErrorItem.category: FailureCategory`, `ErrorItem.page_no: int | None` | additive | engine | `ErrorItem.category = 5`, `category_raw = 6`, `page_no = 7`. |
| `DocumentResultItem.timings` | additive (was missing on the per-document proto) | serve | `Document.timings = 6` (`map<string, double>`, `ProfilingItem.total()` — same convention as `ConvertDocumentResponse.timings`). |
| `TaskStatusResponse.error_message`, `.failure`, `TaskProcessingMeta.num_partially_succeeded` | additive | jobkit/serve | `TaskStatusPollResponse.error_message = 8`, `.failure = 9`; `TaskStatusMetadata.num_partially_succeeded = 5`; `StreamStatus.num_partially_succeeded = 9`. |
| `TaskStatusResponse.task_type` is the `TaskType` enum | tightened | jobkit | `string task_type = 2` → `reserved 2`; `TaskType task_type = 6` + `task_type_raw = 7`. **Breaking** for clients comparing the old string. |
| `ConvertDocumentsRequest.callbacks: list[CallbackSpec]` (`url`, `headers`, `ca_cert`), also on chunk requests and batch | additive | serve | New `CallbackSpec` message; `ConvertDocumentRequest.callbacks = 4`, `HierarchicalChunkRequest.callbacks = 6`, `HybridChunkRequest.callbacks = 6`, `BatchConvertDocumentRequest.callbacks = 5`. Policy `callbacks_enabled=False` rejects with `INVALID_ARGUMENT` exactly like REST 422. |
| `ConvertDocumentsRequestOptions.chunking_preset`, `chunking_options: HybridChunkerOptions | HierarchicalChunkerOptions` | additive | serve | `ConvertDocumentOptions.chunking_preset = 48`; `oneof chunking_options { hierarchical_chunking = 49; hybrid_chunking = 50; }`. Mutual exclusion is enforced by the Pydantic validator and surfaces as `INVALID_ARGUMENT`. |
| `ChunkedDocumentResultItem.metadata: dict | None` (holds `DocumentOrigin`, whose `binary_hash` is `uint64`) | tightened | jobkit | `map<string, string> metadata = 10` → `reserved 10`; `map<string, ScalarValue> metadata = 11`, flattened with dotted keys. `ScalarValue.uint_value = 5` added so `binary_hash` does not overflow `int64`. **Breaking** for clients reading tag 10. |
| `POST /v1/convert/source/batch` (`BatchConvertSourcesRequest`: `sources`, `target`, `targets`, `options`, `callbacks`) and plugin `GenericTargetRequest` | additive | serve | `rpc ConvertSourceBatch`; `BatchConvertDocumentRequest`; `Target.generic = 9` (`GenericTarget { kind; map<string, ScalarValue> attributes }`). Goes through the REST Pydantic model + `validate_batch_convert_request`, so batch rules (no inline sources, no in-body target, max sources) are shared. |
| `ProgressCallbackRequest.progress` union (`set_num_docs`, `update_processed`, `document_completed`, `task_completed`) | additive | serve | `TaskProgress` oneof with the same arm names; `ProcessedDocsItem`, `DocumentCompletedItem` typed. Emitted on `StreamDocumentResponse.progress = 15`. `document_completed` is declared but not yet emitted (needs per-source hooks). |
| — | fork cleanup | — | `StreamError.code` free string (tag 1) → `reserved 1`; `StreamErrorCode code = 4` closed enum. `RedisBackpressureError` → `RESOURCE_EXHAUSTED` (REST 503). Dead `OutputFormat.LATEX` guard removed. Orchestrators that only record failure on the task (local) now yield the `failure` arm instead of `NOT_FOUND`. |

## 2026-09-13 — docling-core 2.96 (docling-serve upstream unchanged since 1.32)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `DocumentOrigin.mimetype` allowlist gained `application/vnd.apple.pages`, `.numbers`, `.keynote`, `application/x-iwork-*-sff*`, `application/x-afp`, `application/vnd.ibm.modcap`, `application/x-mimearchive`, `multipart/related` | additive (validation) | core | No proto change; `mimetype` is a free string on the wire. Producers (gRParse) may now emit these without the Pydantic side rejecting the document. |
| Markdown table header rows derived from `column_header` on cells whose `start_row_offset_idx == row_idx`, so rows under spanning column headers are kept as body rows | behavioural (serializer) | core | No wire change; affects `DocumentExports.markdown` and any independent Markdown renderer that wants byte parity. |
| PNG page/picture images encoded at OpenCV compression level 6 (matches PIL) | behavioural | core | No wire change; `ImageRef.uri` payloads shrink. |
| `DOCLINGCORE_ALLOWED_PRIVATE_IPS` allowlist for URL fetches | additive (settings) | core | None; server configuration. |
| WebVTT signature accepts a CR terminator | behavioural | core | None. |

Schema version has stayed at **1.10.0** for the whole window; no
`DoclingDocument` structural change has required a proto field since the
baseline.


## 2026-09-17 — docling-core 2.97

Synced `feat/add-protobuf` with `docling-project/main` (clean merge; 199
serialization tests green).

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `export_to_markdown` / `export_to_html` gain `image_dir` + `image_uri_prefix`; `image_dir` without `ImageRefMode.REFERENCED` raises | additive (serializer API) | core | No wire change on Convert options; local/export helpers. gRParse Markdown export may later grow matching `image_dir` / URI prefix knobs if clients need file-referenced images. |
| Markdown serializer: keep row-header-only rows out of the MD table header block | behavioural (serializer) | core | No wire change; affects `DocumentExports.markdown` / gRParse `table_markdown` parity — verify header-row rule still matches after core bump. |
| DocLang (DCLX) serialization fixes for text split across pages | behavioural | core | No wire change unless DocLang export is exposed on gRPC. |


## 2026-09-17 — docling-serve 1.33 (upstream sync into grpc-native-converter)

Merged `upstream/main` through v1.33.0. Lock follows upstream (docling-slim
≥2.127, jobkit ≥3.6); Darwin transformers pins remain commented as on
upstream so the VLM extras resolve.

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| Managed artifact S3 gains `DOCLING_SERVE_ARTIFACT_STORAGE_REGION` (`artifact_storage_region`) | additive (settings) | serve | Server env only — not a Convert request field. No proto change; gRPC managed-artifact path should pass the setting through the same orchestrator factory hook REST uses. |
| Azure Blob managed artifact storage + env knobs | additive (settings) | serve | Server config only for managed artifacts; request-side Azure source/target already partially present via jobkit — verify gRPC GenericSource/Target attrs cover Azure/GCS/GDrive plugins. |
| `DOCLING_SERVE_ENG_RQ_JOB_TIMEOUT` | additive (settings) | serve | None on Convert RPCs; document as server env. |
| Multipart form: omit defaulted fields so `model_fields_set` stays truthful; 422 on invalid options | behavioural | serve REST | gRPC already uses typed options; no change. |
| Chunking presets / multi-target / plugin connector sources | additive | serve | Audit `ConvertDocumentsRequest` / chunk options vs new REST; extend protos if new public fields. |
| `allowed_source_types` policy | additive (policy) | serve | Policy interceptor / settings — not a client Convert field. |
| New input formats in docs (`rtf`, `mhtml`) | additive (docs/enum) | serve | `INPUT_FORMAT_RTF = 32`, `INPUT_FORMAT_MHTML = 33` + mapping entries; covered by `test_input_format_proto_covers_pydantic`. |

## 2026-09-17 — InputFormat.AFP on the Convert wire

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `InputFormat.AFP` (IBM AFP / MO:DCA; already on Pydantic / REST docs) | additive | engine | `INPUT_FORMAT_AFP = 34` + `_map_input_format` entry; drift guard `test_input_format_proto_covers_pydantic`. gRParse maps `application/x-afp` / `application/vnd.ibm.modcap` / `.afp` to the same tag (previously mis-tagged as EBCDIC). |

## 2026-09-17 — OcrEngine.TESSERACT_CLI on the Convert wire

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `OcrEngine.TESSERACT_CLI` (`tesseract_cli`) | additive | engine | `OCR_ENGINE_TESSERACT_CLI = 7` + `_map_ocr_engine` → `"tesseract_cli"`; drift guard `test_ocr_engine_proto_covers_pydantic_enum_values`. Legacy `OCR_ENGINE_TESSEROCR = 5` kept for the `"tesserocr"` kind string. |

## 2026-09-17 — DocumentExports YAML / VTT / HTML_SPLIT_PAGE

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| In-body YAML / VTT / HTML split-page exports (OutputFormat already on the request wire; jobkit in-body model has no slots) | additive | serve | `DocumentExports.yaml = 8`, `vtt = 9`, `html_split_page = 10`; `_build_exports` serializes on demand from `DoclingDocument` (`yaml.dump(export_to_dict())`, `export_to_vtt()`, `export_to_html(split_page_view=True)`), same pattern as LaTeX. |

## 2026-09-17 — DocumentExports.DCLX

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| In-body DocLang OPC archive (`OutputFormat.DCLX`) | additive | serve | `DocumentExports.dclx = 11` (`bytes`); `_build_exports` uses `save_as_doclang_archive` into a temp file and returns the ZIP bytes. |

## 2026-09-17 — S3Coordinates.region (#694)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `S3Coordinates.region` on request sources/targets (jobkit / slim; also server `artifact_storage_region`) | additive | serve | `S3Source.region = 8`, `S3Target.region = 8`; mapping passes through when set. Managed-artifact env was already wired in settings/orchestrator_factory. |

## 2026-10-11 — serve 1.36.0 / slim 2.132 / core 2.101.1

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `InputFormat.IWORK_KEYNOTE` (`iwork_keynote`) | additive | engine | `INPUT_FORMAT_IWORK_KEYNOTE = 35` + `_map_input_format` entry; drift guard `test_input_format_proto_covers_pydantic`. |
| DoclingDocument origin allowlist `application/rtf`; DocLang xsize/ysize export params; field-item key cardinality validator | additive / behavioural | core | No document-wire change (`origin.mimetype` remains string; export params are method args). Schema walker: 541 Pydantic fields covered. |

## 2026-10-14 - serve 1.37.0 / slim 2.138 / core 2.101.1 / jobkit 3.8.2

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `InputFormat.IWORK_NUMBERS` (`iwork_numbers`) | additive | engine | `INPUT_FORMAT_IWORK_NUMBERS = 36` + `_map_input_format` entry; drift guard `test_input_format_proto_covers_pydantic`. |
| `CodeFormulaVlmOptions.expansion_factor` (float, ge 0.0, default 0.18) | additive | engine | `CodeFormulaVlmOptions.expansion_factor = 7` (`optional double`); passed only when set so Pydantic keeps its default and `model_fields_set` stays truthful; negative values rejected by Pydantic validation. |
| `CodeFormulaVlmOptions.stop_on_repetition` (bool, default true) | additive | engine | `CodeFormulaVlmOptions.stop_on_repetition = 8` (`optional bool`); passed only when set. |
| `ChartExtractionOutputFormat.GRANITE_VISION_CHART2CSV` (`granite_vision_chart2csv`) | additive | engine | `CHART_EXTRACTION_OUTPUT_FORMAT_GRANITE_VISION_CHART2CSV = 2`; enum/raw disagreement rejected like the existing value. |
| `HeadingHierarchyOptions.numbering_schemes` known values gain `division`, `subdivision` | documentation | engine | No wire change: field stays `repeated string` upstream (`list[str]`). |
| #725 Ray settings `eng_ray_converter_request_timeout`, `eng_ray_recycle_converter_on_abandoned_conversion`, `eng_ray_abandoned_conversion_grace_s` | additive | server settings | No wire change: process settings read by `orchestrator_factory`, shared by REST and gRPC. |
| #721 `default_code_formula_preset` default `default` to `granite_docling` | behavioural | server settings | No wire change: `code_formula_preset` is a string resolved by the shared converter manager. |
| #723 custom OCR presets always allowed by policy | behavioural | server policy | No wire change: gRPC servicer builds the same `ServicePolicy` via `build_service_policy`. |
| #694 audit: `S3Coordinates.verify_ssl` default `True` | fix | serve | `S3Source.verify_ssl` / `S3Target.verify_ssl` changed from implicit `bool` to `optional bool`; unset now keeps the Pydantic default (TLS verification on) instead of sending `false`. `key_prefix` is passed only when set. Wire and JSON compatible; buf FILE breaking flags the presence change for generated code. |

## Not yet accommodated

- `TaskStatusResponse.task_status` is typed as `ConversionStatus` upstream
  while `Task.task_status` is `TaskStatus`; the proto keeps `TaskStatus`
  (identical string vocabulary for the four states used).

## 2026-09-17 — PROCESSING_PIPELINE_NATIVE live

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ProcessingPipeline.NATIVE` reachable on current lock (`docling-slim>=2.127` / engine 2.128) | additive (now live) | engine | Tag `PROCESSING_PIPELINE_NATIVE = 5` was reserved earlier; `_map_pipeline` resolves it via `getattr` and `to_convert_options` accepts it. Drift + positive mapping tests. |

## 2026-09-17 — ProfilingItem on convert responses

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| REST `timings` values are full `ProfilingItem` (`scope`, `count`, `times`, `start_timestamps`) | additive | serve | New `ProfilingScope` + `ProfilingItem`; `ConvertDocumentResponse.profiling = 8`, `Document.profiling = 8`, `DocumentArtifactItem.profiling = 10`. Existing `map<string, double> timings` keeps totals for older clients. |

## 2026-09-17 — ChunkDocumentResponse.chunking_info

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ChunkedDocumentResult.chunking_info: Optional[dict]` (jobkit dump of active chunker options; REST `ChunkDocumentResponse` omits it) | additive | jobkit | `ChunkDocumentResponse.chunking_info = 4` as `map<string, ScalarValue>` via `_dict_to_scalar_map` (same pattern as `Chunk.metadata`). |

## 2026-09-18 — PdfBackend REST string rename (slim 2.128 / serve 1.34.0)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `PdfBackend.THREADED_DOCLING_PARSE` value is now `"docling_parse"`; deprecated `DOCLING_PARSE` is `"_docling_parse"` | behavioural (REST strings) | engine | No new proto tag. Existing `PDF_BACKEND_DOCLING_PARSE` / `PDF_BACKEND_THREADED_DOCLING_PARSE` still map to the same enum members; engine `normalize_pdf_backend` folds the deprecated ones onto threaded. Drift guard `test_pdf_backend_proto_covers_pydantic` still holds. |

## 2026-09-22 — core 2.97.2 caption order, slim 2.129 chart extraction and S3 credentials

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `CaptionPlacement` (`standard`, `layout`) on `MarkdownParams` (docling-core #786) | additive, proto-only vs `ConvertDocumentsOptions` | core | `CaptionPlacement` enum. `ConvertDocumentOptions.caption_placement = 51`. Unset keeps engine markdown; `standard` and `layout` re-export from the DoclingDocument. Allowlisted in the schema checker. |
| `chart_extraction_preset` and `chart_extraction_custom_config: ChartExtractionVlmEngineOptions` (slim 2.129) | additive | engine | `ChartExtractionOutputFormat`, `ChartExtractionVlmEngineOptions`. Fields 52 and 53, mutually exclusive. Engine type and model spec are required on the custom config. |
| `S3Coordinates.access_key` / `secret_key` optional; both omitted means ambient credentials | additive, wire-compatible | engine | `S3Source` and `S3Target` fields 2 and 3 are `optional string`. Exactly one key, or an empty key, is rejected. |

## 2026-10-01 — core 2.99.0, serve 1.35.0, slim 2.130.0

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `DocumentOrigin` accepts `audio/m4a` and `audio/mp4` (#789) | validator-only | core | `mimetype` is already `string`; no new tag. Round-trip test added. |
| `PdfWidget.widget_field_flags` / `widget_appearance_state` (#733) | additive on `SegmentedPage`, not `DoclingDocument.PageItem` | core | Out of `docling_document.proto` until widgets hang off `PageItem`. |
| Doclang `include_namespace` / `image_mode` export knobs (#809); furniture/orphan repairs (#810) | serializer / method | core | No document or convert-option field. |
| `allow_custom_chart_extraction_config` and chart-extraction preset/engine allowlists (#706) | additive (settings/policy) | serve | No new convert-option tag; gRPC already reuses `validate_convert_options`. Custom chart config stays fields 52/53. |
| `enable_api_docs`, Prometheus-gated `/metrics`, RQ multi-queue drain, RQ wait metrics, Gradio→Vite UI (#707/#710/#711/#714) | serve process / UI | serve | Not convert-request proto. |


## 2026-10-19: core 2.103.0, slim 2.140.0 (serve still 1.37.0)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `ConfidenceScores.pages: Optional[dict[int, ConfidenceScores]] = {}` (slim 2.139) | additive | serve response (engine model) | `map<int32, ConfidenceScores> pages = 11`. `confidence_to_proto` maps it recursively and the new `confidence_from_proto` maps it back. None and `{}` share the empty map and decode to `{}`; docling never emits None. The schema validator now treats `optional<map<K,V>>` as map-like, the same way it already treated `optional<list<T>>`; key and value types are still compared. |
| `DocumentOrigin` accepts calendar MIME types, `application/vnd.cv+pdf`, `application/zip` (core #892, #898, #891) | validator-only | core | `mimetype` is a string; no new tag. Round-trip tests in docling-core. |
| `allow_image_file_uri` gate on every local image read, `DoclingDocument.load_local_images()`, `allow_local_images` on `load_from_json`/`load_from_yaml` (core #900) | method / settings | core | No wire change. `ImageRef.uri` is a string and the converter never opens it; docling-core tests prove both directions leave `_pil` unset. |
| `_count_column_header_rows` header-row rule, `TableData.remove_rows` dedupe, contextualized table chunk token limits, `LineBasedTokenChunker` prefix handling (core #823, #834, #690) | behavioural | core | No document field. |
| `ApiAsrOptions` (remote OpenAI-compatible transcription), `ThreadedDoclingParseBackendOptions.max_concurrent_results`, `VlmStopReason` and `VlmPrediction.stop_reason` / `error_message` (slim 2.139/2.140) | additive (engine) | engine | Not on any docling-serve request or response model, so no serve wire. Tracked for gRParse and grpc-asr in `parity_backlog.md`. |

## 2026-10-26: core 2.104.0 pin, serve 1.38.1, slim 2.142.1, jobkit 3.9.1

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `target_document_version` on the convert request (Accept-Docling-Document-Version) | additive | serve | `ConvertDocumentRequest.target_document_version = 5`, `BatchConvertDocumentRequest.target_document_version = 6`. Pattern `^\d{1,9}\.\d{1,9}\.\d{1,9}$`. JSON exports and JSON target files are projected. The typed `DoclingDocument` stays on the current schema. |
| `ResponseFormat` members through `MINERU2` | additive | engine | Tags 6 through 13: `DOCLANG`, `DEEPSEEKOCR_MARKDOWN`, `UNLIMITED_OCR_MARKDOWN`, `CHANDRA_HTML`, `DOTS_JSON`, `NEMOTRON_PARSE_V2`, `NEMOTRON_PARSE_V3_5`, `MINERU2`. |
| `response_format_raw` | additive | engine | `VlmModelLocal = 9`, `VlmModelApi = 10`, `VlmModelSpec = 14`. Unknown values survive. |
| `BaseVlmEngineOptions.trust_remote_code` | additive | engine | Tag 2. `VlmModelSpec.trust_remote_code` stays at tag 9. |
| docling-core pin `099ccf93820aff5c02cd1877269a364bdc7c4a9b` (2.104.0) | pin | core | No new serve document tags in this cycle. Moved to `005037bb` in the next entry. |

## 2026-11-02: serve 1.38.2, slim 2.145.0, core pin 2.105.0, jobkit 3.9.1

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| docling-serve `v1.38.2` (`#746` dependency ranges) | dependency | serve | No new request field from the release itself. Package version is 1.38.2. `websockets<18`, OpenTelemetry instrumentation `<1.0.0`. |
| docling-core pin `005037bb9e1af28971204c813e1d7b90be8e70eb` (2.105.0), branch `ai-pipestream/sync-upstream-2026-10-26-8ae9` | pin | core | Replaces `099ccf9` (2.104.0). Git rev only. No path source. Document proto remains the import from that package. |
| docling-slim 2.145.0; jobkit stays 3.9.1 | lock | engine / jobkit | No jobkit tag after v3.9.1. |
| `ZipArchiveResult.filename: Optional[str] = None` | additive | serve response | `optional string filename = 2`. Copied only when `filename` is in `model_fields_set` and the value is not `None`. `""` is set. `None` stays unset. |
| Typed OCR options on slim 2.145 (`OcrMode`, per-engine classes, `detect_orientation`, KServe mixin) | additive | engine, exposed on serve | `ConvertDocumentOptions.ocr_options` oneof, tags 54-61: `ocr_auto`, `easyocr`, `tesseract` (kind `tesserocr`), `tesseract_cli` (kind `tesseract`), `rapidocr`, `ocrmac`, `nemotron_ocr`, `kserve_v2_ocr`. Messages mirror the Pydantic classes, including `OcrOptionsBase` and `KserveV2OptionsMixin`. `OcrLang` wraps `lang` so `[]` stays distinct from omitted. Closed literals are enums plus `*_raw`. `rapidocr_params` and `request_parameters` are `map<string, ScalarValue>`. `grpc_channel_args` is `repeated KserveGrpcChannelArg`. |
| `ocr_custom_config` remains `dict[str, Any]` on the request model | unchanged field, new precedence | serve | Field 39 stays. With the oneof set, the arm owns known keys and a repeated key is an error. Untyped keys merge. Without the oneof, the map is still the whole custom config, including `kind`. |
| `force_full_page_ocr` deprecated alias of `mode == FULL_PAGE` | alias | engine | `OcrOptionsBase.force_full_page_ocr = 6`, optional bool. Not in `model_fields`. Both `mode` and this flag set is an error. |
| `bitmap_area_threshold` removed from `OcrOptions` | removal | engine | Not a typed field. An unknown key can still ride `ocr_custom_config`. |
| ASR option models and `GenerationStopper.is_valid_end` | not on the serve request | engine | No wire field. Recorded in `parity_backlog.md`. |

## 2026-11-30: serve 1.40.0 + upstream main 0917fbe, slim 2.155.0, core pin 35c1d40, jobkit fork d4eb548

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| docling-serve `v1.40.0` and 9 later main commits (through `0917fbe`) | merge | serve | Merged, not rebased. No new request field. |
| `DoclingServeSettings.enable_callbacks`, `max_callbacks_per_request` (default 5) | additive setting | serve | No wire field. gRPC convert and chunk admission now call `policy.validate_callbacks`, the REST check, so text and order match (`Callbacks are disabled by server policy.`, then `Too many callbacks: N exceeds the maximum of M.`). Batch already used the shared validator. |
| `DoclingServeSettings.idle_unload_seconds` | additive setting | serve | Process setting. No wire field. `ClearConverters` stays the explicit client action. |
| `LimitsCapabilities.max_callbacks_per_request`, `FeatureCapabilities.callbacks` | additive response | serve REST+gRPC | Added `GetCapabilities` RPC (`GetCapabilitiesRequest` / `GetCapabilitiesResponse` wrapping typed `CapabilitiesResponse`, gRParse#506): `PresetSource`, `PresetInfo` (1–4), `StageCapabilities` (1–4), `TargetCapabilities` (1–2), `PipelineCapabilities` (1–2), `LimitsCapabilities` (`max_callbacks_per_request = 4`, `optional int32 max_num_pages = 5`, `optional int64 max_file_size = 6`), `FeatureCapabilities` (`callbacks = 3`, `websocket = 4`), `CapabilitiesResponse` (1–9 in Pydantic order). Uncapped limits (`sys.maxsize`) stay omitted; `0` stays explicit `0`. |
| `PdfBackendOptions.do_char_normalization: bool = True` (slim 2.153.0) | additive | engine | New `PdfBackendOptions` (`password = 1`, `enforce_same_font = 2`, `do_char_normalization = 3`, all optional) on `ConvertDocumentOptions.pdf_backend_options = 71`. Mapped via `to_pdf_backend_options` and forwarded through docling-jobkit onto `PdfFormatOption.backend_options`; explicit docling-parse-only fields on `pypdfium2` are rejected with INVALID_ARGUMENT. |
| `TesseractCliOcrOptions.embed_render_dpi: bool = True` (slim 2.154.0) | additive | engine | `optional bool embed_render_dpi = 5`. Copied into `ocr_custom_config` only when set. |
| `DocLangTask`, `DocLangOptions.tasks`, `VlmConvertOptions.doclang` (slim 2.155.0) | additive | engine | Enum `DocLangTask` (`DOC_LANG_TASK_*`, buf lint prefix for `DocLangTask`), 0 unspecified then the 16 docling values in order. `DocLangTaskSelection { repeated DocLangTask values = 1; repeated string values_raw = 2; }`, `DocLangOptions.doclang_tasks = 1`, `VlmConvertOptions.doclang = 8`. Omitted selection is `None` (full page). Present and empty, both lists set, an unknown tag, and an unknown raw name are rejected. |
| Preset ids `granite_docling_v2_500m`, `granite_docling_v2_2b` | additive | engine | `VlmPipelinePreset` 29 and 30. Unknown ids stay on `vlm_pipeline_preset_raw` (30). |
| `ApiModelConfig.timeout`, `.concurrency` (slim 2.155.0); `EngineModelConfig.min_engine_version` (older hole) | additive | engine | `ApiModelConfig.optional double timeout = 2`, `optional int32 concurrency = 3`; `EngineModelConfig.optional string min_engine_version = 6`. |
| `DocumentLimits` zip limits, `LatexBackendOptions.max_macro_expansions` / `max_macro_expansion_chars`, `Cluster.code_language` | additive | engine | Not on the serve request model. Library defaults apply. No wire field. |
| docling-core pin `35c1d402437483504412aadcd76ba8ca7bb57787` (core main after upstream `3638cd7`) | pin | core | Document proto unchanged. TableCell offsets stay int32; negative and inverted ranges are rejected on conversion. |

## 2026-12-01: serve 1.41.0 (`c70f4d5`), core pin `4ee71e3` (2.109.0), slim 2.155.0, jobkit fork `461890b`

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| docling-serve `v1.41.0` (`#769` ROCm 10.1 gfx1151, `#802` Granite-Docling v2 default VLM preset, release bump) | merge | serve | Merged, not rebased. No new proto fields or enums (`VLM_PIPELINE_PRESET_GRANITE_DOCLING_V2_500M = 29` and `DocLangOptions` were already mapped). |
| `DoclingServeSettings.default_vlm_preset` changed from `granite_docling` to `granite_docling_v2_500m` (`#802`) | default setting change | serve | Flows automatically through `GetCapabilities` (`stages["vlm_pipeline"].default` and the `"default"` preset display name). No wire change. |
| docling-core pin `4ee71e34d05b0c45e2f029b0b17bbe731271d65e` (`v2.109.0`) | pin | core | Document proto unchanged. Chunker tokenizer `artifacts_path`, DocLang empty heading fix (`#1092`), WebVTT misnested end-tag fix (`#1079`). |

## 2026-12-03: serve upstream main (`14b2a85`), slim 2.156.0, jobkit fork `fbc11f54`, core pin `4ee71e3` (2.109.0)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| docling-serve upstream `14b2a85` (14 commits after `v1.41.0`: `#794`, `#795`, `#798`, `#799`, `#800`, `#804`, `#805`, `#806`, `#807`, `#811`, `#812`, `#813`, `#814`, `#815`) | merge | serve | Merged, not rebased. No new request or response proto fields. |
| `docling-slim 2.156.0` | dep bump | engine | No new Pydantic request fields or enum values on serve options (`EngineModelConfig.extra_config` already mapped). Updated `tests/goldens/docling_parity/VERSIONS.txt` only. |
| `docling-jobkit` fork pin `fbc11f5483531071f4277d3a0fba4e2a39c0c57a` (`52157b8`) | pin | jobkit | Synced to upstream `#295` (HTTP private-address guard) and `#301` (`AGENTS.md`). No wire change. |
| `refactor(policy): drive stage checks and /capabilities from one table` (`#811`) | refactor | serve REST+gRPC | `build_capabilities(settings, policy, versions=None)` dropped `manager=`; updated `DoclingServeGrpcService.__init__` / `GetCapabilities`, `tests/test_grpc_capabilities.py`, and `tests/test_grpc_parity_2026_11_30.py` (`DoclingServeSettings(allow_custom_vlm_config=True)` instead of removed `ServicePolicy.custom_vlm_enabled`). |
| Stage custom-config pre-enqueue rejection (`#800`) and OCR preset allowlist (`#794`) | policy fix | serve REST+gRPC | Enforced automatically via `docling_serve.policy.validate_convert_options` in `docling_serve.grpc.policy_enforcement`; added gRPC unit coverage in `tests/test_grpc_service_fake.py` and updated `tests/test_grpc_parity_2026_11_30.py` OCR tests for default `allow_custom_ocr_config=False`. |

## 2026-12-20: serve upstream main (`0c53a1a`), slim 2.159.1, jobkit fork `ab265956`, core pin `6d0b2db`

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `CapabilitiesResponse.extraction` changed from `StageCapabilities` to `ExtractionCapabilities` with `ExtractionInputCapabilities` (`#838`) | additive response | serve REST+gRPC | Added `ExtractionInputCapabilities` (1-7, `formats` typed as `repeated InputFormat`) and `ExtractionCapabilities` (1-4 matching `StageCapabilities` for wire compatibility plus `ExtractionInputCapabilities input = 5`); updated `CapabilitiesResponse.extraction = 10` and `capabilities_to_proto`. |
| `docling-slim 2.159.1` and `docling-jobkit` fork pin `ab265956` (`c7320de`, `#319`) | dep bump / pin | engine / jobkit | No new serve request or response fields from `docling-slim 2.159.1` (`#4088` TableFormer grid alignment only) or `docling-jobkit #319`. |

## 2026-12-22: typed extraction request and result parity (slim 2.159.1)

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| `GET /v1/result` for an extract task returns `ExtractDocumentResponse` (`num_converted`, `num_succeeded`, `num_partially_succeeded`, `num_failed`, `version`, `documents`, `processing_time`) | **breaking** (wire) | serve | `GetExtractResultResponse`: `ExtractionTaskResult response = 1` → `reserved 1`; `ExtractDocumentResponse response = 5`. **Breaking** for clients reading tag 1: they see no `result` arm until they regenerate. |
| `ExtractionVlmModelSpec.transformers_model_type` is the `TransformersModelType` enum | tightened | engine | `optional string transformers_model_type = 8` → `reserved 8`; `optional TransformersModelType transformers_model_type = 15`. **Breaking** for clients that send tag 8: the server ignores it and applies the default (`automodel-imagetexttotext`). |
| `ExtractionVlmModelSpec.preparation`, `.local_preprocessing`, `.supported_devices` | additive (were missing on the proto) | engine | `ExtractionPreparation preparation = 12`; `ExtractionLocalPreprocessing local_preprocessing = 13`; `repeated AcceleratorDevice supported_devices = 14`, where empty keeps the Pydantic default list. New closed enums `ExtractionPreparation`, `ExtractionLocalPreprocessing`, `AcceleratorDevice`. |
| `ExtractDocumentsOptions.page_range` with an open end (`(2, sys.maxsize)`) | behavioural | serve | No proto change. `IntSpan.end` is `int32`, so `2147483647` is the wire form of an open end on the extract path and decodes to `sys.maxsize`. |
| `ExtractionVlmModelSpec.transformers_model_type` sent as an explicit `UNSPECIFIED` | validation | serve | Rejected with `INVALID_ARGUMENT`, like the other typed enums of the message. Omit the field for the default. |

## 2026-12-22: unknown enum tags in convert options are rejected

No model and no proto change. The gRPC request mapping no longer drops an
enum tag it cannot map. The rows are **breaking** for clients that send such
tags: those requests were accepted and are now `INVALID_ARGUMENT`.

| Change | Kind | Layer | Proto accommodation |
| --- | --- | --- | --- |
| Unknown non-zero tag on `ConvertDocumentOptions.image_export_mode`, `ocr_engine`, `pdf_backend`, `table_mode`, `pipeline`, `vlm_pipeline_model`, and on `VlmModelLocal.inference_framework`, `transformers_model_type` | validation, **breaking** (behaviour) | serve | No proto change. Was dropped, so the default ran. Now `INVALID_ARGUMENT` with the field and the tag, for example `pdf_backend tag 999 is unknown`. An omitted field and an explicit `UNSPECIFIED` keep the default. |
| Unknown tag in `ConvertDocumentOptions.from_formats` or `to_formats` | validation, **breaking** (behaviour) | serve | No proto change. The entry was dropped, and a list with no entry left became the default list. Now `INVALID_ARGUMENT`. An omitted (empty) list keeps the default. |
| Unknown tag in `classification_allow` or `classification_deny` of `PictureDescriptionLocal`, `PictureDescriptionApi`, `PictureDescriptionVlmEngineOptions` | validation, **breaking** (behaviour) | serve | No proto change. The entry was skipped. An allow list with no entry left was empty, and docling reads an empty allow list as no filter, so pictures the client excluded were described, also by a remote API. Now `INVALID_ARGUMENT` with the full field path, for example `picture_description_api.classification_allow tag 999 is unknown`. An omitted list is unchanged. |
| `UNSPECIFIED` entry inside `from_formats`, `to_formats`, `classification_allow`, `classification_deny` | validation, **breaking** (behaviour) | serve | No proto change. Was dropped. Now `INVALID_ARGUMENT` (`<field> contains UNSPECIFIED`), as in the other repeated request enums. |
| A tag the proto defines but the installed docling lacks, on all fields above | validation, **breaking** (behaviour) | serve / engine | No proto change. `pipeline` already rejected it. The other fields dropped it. Now `INVALID_ARGUMENT`: `<field> <TAG_NAME> is not supported by the installed docling engine`. |
| `*_raw` companions | unchanged | serve | A raw value sent with an unknown tag still carries the value. A typed OCR enum with an unknown tag and no usable raw value was already rejected; the text now names the tag. |
