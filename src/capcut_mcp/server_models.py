"""Operations accepted by edit_draft."""

from __future__ import annotations

from typing import Annotated, Literal, Optional, Union

from pydantic import Field

from .spec import Track, _Model

TrackRef = Annotated[
    Union[int, str],
    Field(description="Track name, or its index among tracks of that type (0 = bottom), as inspect_draft shows"),
]


class ReplaceText(_Model):
    op: Literal["replace_text"]
    track: TrackRef = 0
    segment_index: int = Field(ge=0)
    text: str = Field(description="New text; formatting from the original clip is kept")


class ReplaceMediaByName(_Model):
    op: Literal["replace_media_by_name"]
    material_name: str = Field(description="Media name as inspect_draft lists it (usually the original file name)")
    new_media: str = Field(description="Absolute path to the replacement file")
    kind: Literal["video", "audio"] = Field("video", description="'video' covers videos and images")


class ReplaceClipMedia(_Model):
    op: Literal["replace_clip_media"]
    track_type: Literal["video", "audio"]
    track: TrackRef = 0
    segment_index: int = Field(ge=0)
    new_media: str = Field(description="Absolute path to the replacement file")
    source_start: Optional[float] = Field(None, ge=0, description="Where to start reading the new media, in seconds")


class AddTracks(_Model):
    op: Literal["add_tracks"]
    tracks: list[Track] = Field(description="Same track format as build_draft; added above the existing tracks")


EditOperation = Annotated[
    Union[ReplaceText, ReplaceMediaByName, ReplaceClipMedia, AddTracks],
    Field(discriminator="op"),
]
