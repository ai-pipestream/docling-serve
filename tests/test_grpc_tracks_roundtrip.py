"""Schema 1.12 and 1.13 tracks round-trip on the gRPC convert response.

The document bytes are core's typed protos (TrackItem, MediaRef,
MediaMimetype, DocItemLabel.TRACK). Serve does not re-encode them.
"""

from __future__ import annotations

import base64

import pytest

from docling.datamodel.base_models import ConversionStatus
from docling_core.proto import proto_to_docling_document
from docling_core.proto.gen.ai.docling.core.v1 import docling_document_pb2
from docling_core.types.doc import (
    DocItemLabel,
    DoclingDocument,
    MediaRef,
    TrackSource,
)
from docling_jobkit.datamodel.result import (
    DoclingTaskResult,
    ExportDocumentResponse,
    ExportResult,
)

from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_pb2
from tests.test_grpc_service_fake import FakeOrchestrator, _server_with

pytestmark = pytest.mark.unit


def _track_document() -> DoclingDocument:
    document = DoclingDocument(name="town-hall")
    track = document.add_track(
        audio=MediaRef(mimetype="audio/mpeg", uri="https://example.invalid/talk.mp3")
    )
    document.add_text(
        label=DocItemLabel.TEXT,
        text="hello track",
        parent=track,
        source=TrackSource(start_time=0.0, end_time=1.5, voice="narrator"),
    )
    return document


class _TrackOrchestrator(FakeOrchestrator):
    async def enqueue(self, **kwargs):
        task = await super().enqueue(**kwargs)
        export = ExportResult(
            content=ExportDocumentResponse(
                filename="town-hall.md",
                md_content="hello track",
                json_content=_track_document(),
            ),
            status=ConversionStatus.SUCCESS,
        )
        self.results[task.task_id] = DoclingTaskResult(
            result=export,
            processing_time=0.2,
            num_converted=1,
            num_succeeded=1,
            num_failed=0,
        )
        return task


def _file_request() -> docling_serve_pb2.ConvertSourceRequest:
    payload = base64.b64encode(b"dummy").decode("utf-8")
    from docling_serve.grpc.gen.ai.docling.serve.v1 import docling_serve_types_pb2

    return docling_serve_pb2.ConvertSourceRequest(
        request=docling_serve_types_pb2.ConvertDocumentRequest(
            sources=[
                docling_serve_types_pb2.Source(
                    file=docling_serve_types_pb2.FileSource(
                        base64_string=payload,
                        filename="talk.mp3",
                    )
                )
            ]
        )
    )


@pytest.mark.asyncio
async def test_convert_source_tracks_round_trip_on_typed_document():
    tracks_field = docling_document_pb2.DoclingDocument.DESCRIPTOR.fields_by_name[
        "tracks"
    ]
    assert tracks_field.number == 29
    assert docling_document_pb2.DocItemLabel.DOC_ITEM_LABEL_TRACK == 31

    async with _server_with(orchestrator=_TrackOrchestrator()) as stub:
        response = await stub.ConvertSource(_file_request())

    assert response.WhichOneof("result") == "response"
    document = response.response.document.doc
    assert document.version == "1.13.0"
    assert len(document.tracks) == 1
    track = document.tracks[0]
    assert track.label == docling_document_pb2.DocItemLabel.DOC_ITEM_LABEL_TRACK
    assert not track.HasField("label_raw")
    assert track.audio.mimetype == docling_document_pb2.MediaMimetype.MEDIA_MIMETYPE_MP3
    assert track.audio.WhichOneof("uri") == "url"
    assert track.audio.url == "https://example.invalid/talk.mp3"
    assert not track.HasField("video")

    restored = proto_to_docling_document(document)
    assert restored.name == "town-hall"
    assert restored.version == "1.13.0"
    assert len(restored.tracks) == 1
    assert restored.tracks[0].label is DocItemLabel.TRACK
    assert restored.tracks[0].audio is not None
    assert restored.tracks[0].audio.mimetype == "audio/mpeg"
    assert str(restored.tracks[0].audio.uri) == "https://example.invalid/talk.mp3"
    assert len(restored.texts) == 1
    assert restored.texts[0].text == "hello track"
    assert len(restored.texts[0].source) == 1
    source = restored.texts[0].source[0]
    assert isinstance(source, TrackSource)
    assert source.start_time == pytest.approx(0.0)
    assert source.end_time == pytest.approx(1.5)
    assert source.voice == "narrator"


def _untimed_track_document() -> DoclingDocument:
    document = DoclingDocument(name="conversation")
    track = document.add_track()
    document.add_text(
        label=DocItemLabel.TEXT,
        text="untimed turn",
        parent=track,
        source=TrackSource(start_time=None, end_time=None, voice="user"),
    )
    document.add_text(
        label=DocItemLabel.TEXT,
        text="origin instant",
        parent=track,
        source=TrackSource(start_time=0.0, end_time=0.0, voice="assistant"),
    )
    return document


class _UntimedTrackOrchestrator(_TrackOrchestrator):
    async def enqueue(self, **kwargs):
        task = await super().enqueue(**kwargs)
        self.results[
            task.task_id
        ].result.content.json_content = _untimed_track_document()
        return task


@pytest.mark.asyncio
async def test_convert_source_untimed_track_cue_stays_unset_on_the_wire():
    """Schema 1.13.0 (core v2.110.0): an untimed cue has neither time.

    TrackSource.start_time (1) and end_time (2) are presence-tracked. The
    gRPC response must leave them unset for an untimed cue, and set for an
    instant at the origin, so None is not read back as 0.
    """
    fields = docling_document_pb2.TrackSource.DESCRIPTOR.fields_by_name
    assert fields["start_time"].number == 1 and fields["start_time"].has_presence
    assert fields["end_time"].number == 2 and fields["end_time"].has_presence

    async with _server_with(orchestrator=_UntimedTrackOrchestrator()) as stub:
        response = await stub.ConvertSource(_file_request())

    document = response.response.document.doc
    assert document.version == "1.13.0"
    wire = docling_document_pb2.DoclingDocument()
    wire.ParseFromString(document.SerializeToString())
    untimed = wire.texts[0].text.base.source[0].track
    instant = wire.texts[1].text.base.source[0].track
    assert not untimed.HasField("start_time")
    assert not untimed.HasField("end_time")
    assert untimed.voice == "user"
    assert instant.HasField("start_time") and instant.HasField("end_time")
    assert instant.start_time == 0.0 and instant.end_time == 0.0

    restored = proto_to_docling_document(wire)
    rt_untimed = restored.texts[0].source[0]
    rt_instant = restored.texts[1].source[0]
    assert isinstance(rt_untimed, TrackSource)
    assert rt_untimed.start_time is None
    assert rt_untimed.end_time is None
    assert rt_instant.start_time == 0.0
    assert rt_instant.end_time == 0.0
