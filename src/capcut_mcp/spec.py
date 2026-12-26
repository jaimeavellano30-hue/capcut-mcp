"""The draft spec: a JSON description of a CapCut timeline.

All times are in seconds. Positions use CapCut's convention: x/y are offsets in
units of half the canvas, so x=-1 is the left edge, y=-1 the bottom edge and
(0, 0) the center.
"""

from __future__ import annotations

from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


Seconds = Annotated[float, Field(ge=0)]


class Transform(_Model):
    x: float = Field(0.0, description="Horizontal offset in half-canvas widths (-1 = left edge, 1 = right edge)")
    y: float = Field(0.0, description="Vertical offset in half-canvas heights (-1 = bottom, 1 = top)")
    scale: Optional[float] = Field(None, gt=0, description="Uniform scale, 1 = original size")
    scale_x: Optional[float] = Field(None, gt=0, description="Horizontal scale; overrides scale")
    scale_y: Optional[float] = Field(None, gt=0, description="Vertical scale; overrides scale")
    rotation: float = Field(0.0, description="Clockwise rotation in degrees")
    opacity: float = Field(1.0, ge=0, le=1)
    flip_horizontal: bool = False
    flip_vertical: bool = False


class Animation(_Model):
    name: str = Field(description="Name from search_catalog")
    duration: Optional[Seconds] = Field(None, description="Seconds; omit for the animation's default length")


class EffectRef(_Model):
    name: str = Field(description="Name from search_catalog")
    params: Optional[list[Optional[float]]] = Field(
        None,
        description="Parameter values on a 0-100 scale, in the order search_catalog lists them; null keeps a default",
    )


class FilterRef(_Model):
    name: str = Field(description="Name from search_catalog(category='filter')")
    intensity: float = Field(100.0, ge=0, le=100)


class Keyframe(_Model):
    property: Literal[
        "position_x", "position_y", "rotation", "scale_x", "scale_y", "uniform_scale",
        "opacity", "saturation", "contrast", "brightness", "volume",
    ]
    time: Seconds = Field(description="Seconds from the start of the clip")
    value: float = Field(description="Same units as Transform for position/scale/rotation; 0-1 for opacity and volume")


class BackgroundFill(_Model):
    type: Literal["blur", "color"] = "blur"
    blur: float = Field(0.0625, ge=0, le=1, description="Blur amount; CapCut's four presets are 0.0625, 0.375, 0.75, 1.0")
    color: str = Field("#000000FF", description="#RRGGBBAA, used when type is 'color'")


class Mask(_Model):
    type: str = Field(description="linear, mirror, circle, rectangle, heart or star")
    center_x: float = Field(0.0, description="Pixels from the media's center")
    center_y: float = Field(0.0, description="Pixels from the media's center")
    size: float = Field(0.5, gt=0, description="Main size as a fraction of the media height")
    rotation: float = 0.0
    feather: float = Field(0.0, ge=0, le=100)
    invert: bool = False
    rect_width: Optional[float] = Field(None, description="Rectangle only: width as a fraction of the media width")
    round_corner: Optional[float] = Field(None, ge=0, le=100, description="Rectangle only")


class ChromaKey(_Model):
    color: str = Field(description="Key color as #RRGGBB or #RRGGBBAA, e.g. #00FF00 for green screen")
    intensity: float = Field(20.0, ge=0, le=100)
    shadow: float = Field(0.0, ge=0, le=100)
    edge_smooth: float = Field(0.0, ge=0, le=100)
    spill: float = Field(0.0, ge=0, le=100)


class VideoClip(_Model):
    media: str = Field(description="Absolute path to a video, image or GIF on this computer")
    start: Optional[Seconds] = Field(None, description="Timeline position; omit to place it right after the previous clip")
    duration: Optional[Seconds] = Field(
        None, gt=0, description="Length on the timeline; omit to use the rest of the media (images default to 3s)"
    )
    source_start: Seconds = Field(0.0, description="Where to start reading the media, in seconds")
    speed: float = Field(1.0, gt=0, le=100)
    volume: float = Field(1.0, ge=0, description="1 = original volume, 0 = muted")
    change_pitch: bool = Field(False, description="Let pitch follow speed changes")
    transform: Optional[Transform] = None
    intro: Optional[Animation] = Field(None, description="Category video_intro")
    outro: Optional[Animation] = Field(None, description="Category video_outro")
    combo: Optional[Animation] = Field(None, description="Category video_combo; do not combine with intro/outro")
    transition: Optional[Animation] = Field(None, description="Category transition: into the NEXT clip on this track")
    filter: Optional[FilterRef] = None
    effects: list[EffectRef] = Field(default_factory=list, description="Category video_effect")
    fade_in: Seconds = Field(0.0, description="Audio fade-in")
    fade_out: Seconds = Field(0.0, description="Audio fade-out")
    background_fill: Optional[BackgroundFill] = Field(None, description="Fill the empty canvas around the clip")
    mask: Optional[Mask] = None
    blend_mode: Optional[str] = Field(
        None, description="multiply, screen, overlay, soft_light, hard_light, lighten, darken, color_dodge, color_burn, linear_burn"
    )
    chroma_key: Optional[ChromaKey] = None
    keyframes: list[Keyframe] = Field(default_factory=list)


class AudioKeyframe(_Model):
    time: Seconds = Field(description="Seconds from the start of the clip")
    volume: float = Field(ge=0)


class AudioClip(_Model):
    media: str = Field(description="Absolute path to an audio file (or a video, for its sound)")
    start: Optional[Seconds] = Field(None, description="Omit to place it right after the previous clip")
    duration: Optional[Seconds] = Field(None, gt=0, description="Omit to use the rest of the media")
    source_start: Seconds = 0.0
    speed: float = Field(1.0, gt=0, le=100)
    volume: float = Field(1.0, ge=0)
    change_pitch: bool = False
    fade_in: Seconds = 0.0
    fade_out: Seconds = 0.0
    effects: list[EffectRef] = Field(default_factory=list, description="Category audio_effect: at most one scene sound and one tone")
    keyframes: list[AudioKeyframe] = Field(default_factory=list)


class TextBorder(_Model):
    color: str = "#000000"
    width: float = Field(40.0, ge=0, le=100)
    opacity: float = Field(1.0, ge=0, le=1)


class TextBackground(_Model):
    color: str = Field("#000000", description="#RRGGBB")
    opacity: float = Field(1.0, ge=0, le=1)
    style: Literal[1, 2] = 1
    round_radius: float = Field(0.0, ge=0, le=1)
    height: float = Field(0.14, ge=0, le=1)
    width: float = Field(0.14, ge=0, le=1)


class TextShadow(_Model):
    color: str = "#000000"
    opacity: float = Field(1.0, ge=0, le=1)
    diffuse: float = Field(15.0, ge=0, le=100)
    distance: float = Field(5.0, ge=0, le=100)
    angle: float = Field(-45.0, ge=-180, le=180)


class TextLook(_Model):
    """Styling shared by text clips and subtitle tracks."""

    font: Optional[str] = Field(None, description="Category font; omit for CapCut's default font")
    size: float = Field(8.0, gt=0, description="CapCut font size; 8 is CapCut's default, 5 is subtitle-sized")
    color: str = Field("#FFFFFF", description="#RRGGBB")
    opacity: float = Field(1.0, ge=0, le=1)
    bold: bool = False
    italic: bool = False
    underline: bool = False
    align: Literal["left", "center", "right"] = "center"
    letter_spacing: int = 0
    line_spacing: int = 0
    wrap: bool = Field(False, description="Wrap lines automatically")
    max_line_width: float = Field(0.82, gt=0, le=1, description="Fraction of the canvas width, when wrap is on")
    border: Optional[TextBorder] = None
    background: Optional[TextBackground] = None
    shadow: Optional[TextShadow] = None


class TextClip(TextLook):
    text: str = Field(description="Text to show; use \\n for line breaks")
    start: Optional[Seconds] = Field(None, description="Omit to place it right after the previous clip")
    duration: Seconds = Field(3.0, gt=0)
    transform: Optional[Transform] = Field(None, description="Position; e.g. y=-0.8 sits near the bottom like a subtitle")
    intro: Optional[Animation] = Field(None, description="Category text_intro")
    outro: Optional[Animation] = Field(None, description="Category text_outro")
    loop: Optional[Animation] = Field(None, description="Category text_loop")
    keyframes: list[Keyframe] = Field(default_factory=list, description="Position, scale, rotation and opacity only")
    bubble: Optional[dict[str, str]] = Field(
        None, description="Text bubble from an existing draft: {'effect_id': ..., 'resource_id': ...} (see inspect_draft)"
    )
    fancy_text_id: Optional[str] = Field(None, description="Resource id of a fancy-text effect from an existing draft")


class VideoTrack(_Model):
    type: Literal["video"]
    name: Optional[str] = Field(None, description="Track name; defaults to video_1, video_2, ...")
    mute: bool = False
    clips: list[VideoClip]


class AudioTrack(_Model):
    type: Literal["audio"]
    name: Optional[str] = None
    mute: bool = False
    clips: list[AudioClip]


class TextTrack(_Model):
    type: Literal["text"]
    name: Optional[str] = None
    clips: list[TextClip]


class SubtitleTrack(TextLook):
    type: Literal["subtitles"]
    name: Optional[str] = None
    srt: str = Field(description="Absolute path to an .srt file (UTF-8)")
    time_offset: float = Field(0.0, description="Shift every subtitle by this many seconds")
    size: float = 5.0
    wrap: bool = True
    transform: Transform = Field(default_factory=lambda: Transform(y=-0.8))


class EffectClip(_Model):
    name: str = Field(description="Category video_effect")
    start: Seconds
    duration: Seconds = Field(gt=0)
    params: Optional[list[Optional[float]]] = None


class EffectTrack(_Model):
    type: Literal["effect"]
    name: Optional[str] = None
    clips: list[EffectClip]


class FilterClip(_Model):
    name: str = Field(description="Category filter")
    start: Seconds
    duration: Seconds = Field(gt=0)
    intensity: float = Field(100.0, ge=0, le=100)


class FilterTrack(_Model):
    type: Literal["filter"]
    name: Optional[str] = None
    clips: list[FilterClip]


class StickerClip(_Model):
    resource_id: str = Field(description="Sticker resource id, found with inspect_draft on a draft that uses it")
    start: Seconds
    duration: Seconds = Field(gt=0)
    transform: Optional[Transform] = None


class StickerTrack(_Model):
    type: Literal["sticker"]
    name: Optional[str] = None
    clips: list[StickerClip]


Track = Annotated[
    Union[VideoTrack, AudioTrack, TextTrack, SubtitleTrack, EffectTrack, FilterTrack, StickerTrack],
    Field(discriminator="type"),
]


class DraftSpec(_Model):
    """A whole CapCut timeline."""

    width: int = Field(1920, gt=0, description="Canvas width in pixels (1080 for vertical 9:16)")
    height: int = Field(1080, gt=0, description="Canvas height in pixels (1920 for vertical 9:16)")
    fps: int = Field(30, gt=0, le=120)
    main_track_magnet: bool = Field(
        True, description="CapCut's main-track magnet: clips on the first video track snap together from 0s"
    )
    tracks: list[Track] = Field(
        description=(
            "Tracks of the same type stack in list order: the first video track is the main (bottom) "
            "track and later ones are overlays on top. Text and stickers always sit above video."
        )
    )
