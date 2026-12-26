"""Approximate previews of CapCut drafts, so Claude can see its edits.

Reads the draft file itself (draft_content.json / draft_info.json), so it works for drafts
built by this server, drafts changed with edit_draft, and unencrypted drafts made in CapCut.

What is drawn: video, image and GIF clips with timing, trimming, speed, position, scale,
rotation, flip, opacity, keyframes for those, and blurred or colored background fill;
text with size, color, bold, underline, stroke, shadow, background box, alignment and
wrapping. What is not drawn: CapCut's own fonts, effects, filters, transitions, animations,
masks, chroma key, blend modes and stickers. Those are listed in the result instead.
"""

from __future__ import annotations

import io
import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .builder import SpecError, draft_folder, read_content, secs
from .paths import previews_dir

US = 1_000_000
# CapCut text "size" to pixels, as a fraction of the canvas's shorter side per size unit.
# Approximate: size 8 (CapCut's default) is about 6% of the shorter side.
TEXT_SIZE_FACTOR = 0.0075
BLUR_FACTOR = 0.12
MAX_FRAMES = 24


# --------------------------------------------------------------------------- ffmpeg

@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    custom = os.environ.get("CAPCUT_MCP_FFMPEG")
    if custom:
        return custom
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise SpecError(
            "No ffmpeg available for previews. Reinstall capcut-mcp (it bundles ffmpeg through "
            "imageio-ffmpeg), or set CAPCUT_MCP_FFMPEG to an ffmpeg executable."
        ) from exc


def _no_window() -> dict[str, Any]:
    # Keep Windows from flashing a console window for every ffmpeg call.
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}
    return {}


def grab_frame(path: str, seconds: float, box: tuple[int, int]) -> Optional[Image.Image]:
    """One decoded frame, no larger than box. Returns None if nothing could be decoded."""
    bw, bh = box
    for at in (seconds, max(0.0, seconds - 0.5), 0.0):
        cmd = [
            ffmpeg_exe(), "-v", "error", "-ss", f"{at:.3f}", "-i", path, "-frames:v", "1",
            "-vf", f"scale=w={bw}:h={bh}:force_original_aspect_ratio=decrease",
            "-f", "image2pipe", "-c:v", "ppm", "-",
        ]
        out = subprocess.run(cmd, capture_output=True, **_no_window())
        if out.returncode == 0 and out.stdout:
            try:
                return Image.open(io.BytesIO(out.stdout)).convert("RGB")
            except Exception:  # noqa: BLE001
                pass
    return None


@lru_cache(maxsize=256)
def has_audio(path: str) -> bool:
    try:
        import pymediainfo

        return bool(pymediainfo.MediaInfo.parse(path).audio_tracks)
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- fonts

_FONT_CANDIDATES = {
    "regular": [
        "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", "arial.ttf",
    ],
    "bold": [
        "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/Library/Fonts/Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold.ttf", "arialbd.ttf",
    ],
    "cjk": [
        "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf", "C:/Windows/Fonts/simhei.ttf",
        "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    ],
}


def _needs_cjk(text: str) -> bool:
    return any(ord(ch) > 0x2E80 for ch in text)


@lru_cache(maxsize=128)
def load_font(kind: str, px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    px = max(6, px)
    for candidate in _FONT_CANDIDATES[kind] + (_FONT_CANDIDATES["regular"] if kind != "regular" else []):
        try:
            return ImageFont.truetype(candidate, px)
        except OSError:
            continue
    return ImageFont.load_default(size=px)


def font_for(text: str, bold: bool, px: int):
    if _needs_cjk(text):
        return load_font("cjk", px)
    return load_font("bold" if bold else "regular", px)


# --------------------------------------------------------------------------- timeline model

KF_PROPS = {
    "KFTypePositionX": "x", "KFTypePositionY": "y", "KFTypeRotation": "rotation",
    "KFTypeScaleX": "sx", "KFTypeScaleY": "sy", "UNIFORM_SCALE": "uniform", "KFTypeAlpha": "alpha",
}
UNDRAWN_KF = {
    "KFTypeSaturation": "saturation", "KFTypeContrast": "contrast",
    "KFTypeBrightness": "brightness", "KFTypeVolume": "volume",
}


@dataclass
class Layer:
    kind: str  # video, photo, text
    track: str
    index: int
    start: int
    duration: int
    seg: dict[str, Any]
    material: dict[str, Any]
    path: str = ""
    missing: bool = False
    background: Optional[dict[str, Any]] = None  # canvas_blur / canvas_color material
    keyframes: dict[str, list[tuple[int, float]]] = field(default_factory=dict)

    @property
    def end(self) -> int:
        return self.start + self.duration

    @property
    def label(self) -> str:
        if self.kind == "text":
            return f"text '{_short(text_of(self.material))}'"
        name = self.material.get("material_name") or Path(self.path).name
        return f"{self.track} #{self.index + 1} {name}"

    def visible_at(self, t: int) -> bool:
        return self.start <= t < self.end

    def prop(self, name: str, base: float, t: int) -> float:
        frames = self.keyframes.get(name)
        if not frames:
            return base
        offset = t - self.start
        if offset <= frames[0][0]:
            return frames[0][1]
        for (t0, v0), (t1, v1) in zip(frames, frames[1:]):
            if offset <= t1:
                return v0 + (v1 - v0) * (offset - t0) / max(1, t1 - t0)
        return frames[-1][1]


@dataclass
class AudioPart:
    path: str
    start: int
    duration: int
    src_start: int
    speed: float
    volume: float
    fade_in: int = 0
    fade_out: int = 0


@dataclass
class Timeline:
    width: int
    height: int
    duration: int
    layers: list[Layer]
    audio: list[AudioPart]
    undrawn: list[str]
    missing: list[str]


def text_of(material: dict[str, Any]) -> str:
    content = material.get("content")
    if isinstance(content, str):
        try:
            return json.loads(content).get("text", "")
        except ValueError:
            return content
    return material.get("text", "") or ""


def _short(text: str, n: int = 30) -> str:
    one = " ".join(text.split())
    return one if len(one) <= n else one[: n - 1] + "…"


def load_timeline(content: dict[str, Any]) -> Timeline:
    mats = content.get("materials", {}) or {}
    canvas = content.get("canvas_config") or {}
    width, height = int(canvas.get("width") or 1920), int(canvas.get("height") or 1080)

    index: dict[str, tuple[str, dict[str, Any]]] = {}
    for key, entries in mats.items():
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("id"):
                    index[entry["id"]] = (key, entry)

    layers: list[Layer] = []
    audio: list[AudioPart] = []
    undrawn: list[str] = []
    missing: list[str] = []
    seen_missing: set[str] = set()

    for track in content.get("tracks", []) or []:
        ttype = track.get("type")
        tname = track.get("name") or ttype
        muted = bool(int(track.get("attribute", 0) or 0) & 1)
        for i, seg in enumerate(track.get("segments", []) or []):
            tr = seg.get("target_timerange") or {}
            start, dur = int(tr.get("start", 0)), int(tr.get("duration", 0))
            where = f"{tname} #{i + 1} ({secs(start)}-{secs(start + dur)}s)"
            if ttype in ("effect", "filter", "sticker"):
                key, entry = index.get(seg.get("material_id", ""), ("", {}))
                name = entry.get("name") or entry.get("resource_id") or ""
                undrawn.append(f"{ttype} {name!r} on {where}".replace(" ''", ""))
                continue
            if ttype not in ("video", "audio", "text"):
                continue
            key, material = index.get(seg.get("material_id", ""), ("", {}))
            refs = [index[r] for r in seg.get("extra_material_refs", []) or [] if r in index]
            fades = [e for k, e in refs if k == "audio_fades"]
            fade_in = int(fades[0].get("fade_in_duration", 0)) if fades else 0
            fade_out = int(fades[0].get("fade_out_duration", 0)) if fades else 0
            speed = float(seg.get("speed") or 1.0)
            volume = float(seg.get("volume") if seg.get("volume") is not None else 1.0)
            src = int((seg.get("source_timerange") or {}).get("start", 0))

            if ttype == "audio":
                path = material.get("path", "")
                if not path or not Path(path).is_file():
                    if path not in seen_missing:
                        missing.append(path or material.get("name", "?"))
                        seen_missing.add(path)
                    continue
                if not muted and volume > 0:
                    audio.append(AudioPart(path, start, dur, src, speed, volume, fade_in, fade_out))
                continue

            _note_undrawn(refs, seg, where, undrawn)
            if ttype == "text":
                layer = Layer("text", tname, i, start, dur, seg, material)
            else:
                path = material.get("path", "")
                is_photo = material.get("type") == "photo"
                layer = Layer("photo" if is_photo else "video", tname, i, start, dur, seg, material, path=path)
                if not path or not Path(path).is_file():
                    layer.missing = True
                    if path not in seen_missing:
                        missing.append(path or material.get("material_name", "?"))
                        seen_missing.add(path)
                elif not is_photo and not muted and volume > 0 and has_audio(path):
                    audio.append(AudioPart(path, start, dur, src, speed, volume, fade_in, fade_out))
                for k, e in refs:
                    if k == "canvases":
                        layer.background = e
            for kf in seg.get("common_keyframes", []) or []:
                prop = KF_PROPS.get(kf.get("property_type", ""))
                frames = sorted(
                    (int(f.get("time_offset", 0)), float((f.get("values") or [0])[0]))
                    for f in kf.get("keyframe_list", []) or []
                )
                if prop and frames:
                    layer.keyframes[prop] = frames
                elif kf.get("property_type") in UNDRAWN_KF:
                    undrawn.append(f"{UNDRAWN_KF[kf['property_type']]} keyframes on {where}")
            layers.append(layer)

    duration = int(content.get("duration") or 0)
    ends = [l.end for l in layers] + [a.start + a.duration for a in audio]
    duration = max([duration] + ends) if ends else duration
    return Timeline(width, height, duration, layers, audio, undrawn, missing)


def _note_undrawn(refs: list[tuple[str, dict[str, Any]]], seg: dict[str, Any], where: str, out: list[str]) -> None:
    for key, entry in refs:
        name = entry.get("name") or ""
        label = None
        if key == "transitions":
            label = f"transition {name!r} at the end of {where}"
        elif key == "material_animations":
            names = [a.get("name") or a.get("type", "") for a in entry.get("animations", []) or []]
            label = f"animation {', '.join(repr(n) for n in names if n)} on {where}"
        elif key == "video_effects":
            label = f"effect {name!r} on {where}"
        elif key == "effects":
            kind = entry.get("type", "effect").replace("_", " ")
            label = f"{kind} {name!r} on {where}"
        elif key in ("masks",):
            label = f"mask {name!r} on {where}"
        elif key == "chromas":
            label = f"chroma key on {where}"
        elif key == "mix_modes" or entry.get("type") == "mix_mode":
            label = f"blend mode {name!r} on {where}"
        if label:
            out.append(label.replace(" ''", ""))


# --------------------------------------------------------------------------- drawing

@dataclass
class Placed:
    layer: Layer
    box: tuple[float, float, float, float]  # left, top, right, bottom in canvas pixels


class Renderer:
    def __init__(self, timeline: Timeline, out_w: int, out_h: int, fps: int = 15):
        self.tl = timeline
        self.w, self.h = out_w, out_h
        self.fps = fps
        self.photos: dict[str, Image.Image] = {}
        self.text_cache: dict[tuple[str, int], Image.Image] = {}
        self.streams: dict[int, "SegmentStream"] = {}

    # sources ------------------------------------------------------------
    def source_image(self, layer: Layer, t: int, streaming: bool) -> Optional[Image.Image]:
        if layer.missing:
            return None
        if layer.kind == "photo":
            if layer.path not in self.photos:
                try:
                    img = ImageOps.exif_transpose(Image.open(layer.path)).convert("RGBA")
                    img.thumbnail((self.w * 2, self.h * 2))
                    self.photos[layer.path] = img
                except Exception:  # noqa: BLE001
                    return None
            return self.photos[layer.path]
        if streaming:
            stream = self.streams.get(id(layer))
            if stream is None:
                stream = SegmentStream(layer, self.w, self.h, self.fps)
                self.streams[id(layer)] = stream
            return stream.frame_at(t)
        src = int((layer.seg.get("source_timerange") or {}).get("start", 0))
        speed = float(layer.seg.get("speed") or 1.0)
        at = (src + (t - layer.start) * speed) / US
        frame = grab_frame(layer.path, at, (self.w * 2, self.h * 2))
        return frame.convert("RGBA") if frame else None

    def close_finished(self, t: int) -> None:
        for key, stream in list(self.streams.items()):
            if not stream.layer.visible_at(t):
                stream.close()
                del self.streams[key]

    # frame --------------------------------------------------------------
    def frame(self, t: int, streaming: bool = False) -> tuple[Image.Image, list[Placed]]:
        canvas = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 255))
        placed: list[Placed] = []
        for layer in self.tl.layers:
            if not layer.visible_at(t):
                continue
            if layer.kind == "text":
                img = self.text_image(layer)
            else:
                img = self.source_image(layer, t, streaming)
                if img is None:
                    img = self._missing_tile(layer)
                elif layer.background is not None:
                    self._fill_background(canvas, img, layer.background)
                fit = min(self.w / img.width, self.h / img.height)
                img = img.resize((max(1, round(img.width * fit)), max(1, round(img.height * fit))), Image.BILINEAR)
            box = self._place(canvas, img, layer, t)
            if box:
                placed.append(Placed(layer, box))
        return canvas.convert("RGB"), placed

    def _place(self, canvas: Image.Image, img: Image.Image, layer: Layer, t: int):
        clip = layer.seg.get("clip") or {}
        scale = clip.get("scale") or {}
        pos = clip.get("transform") or {}
        flip = clip.get("flip") or {}
        sx = layer.prop("sx", float(scale.get("x", 1.0)), t)
        sy = layer.prop("sy", float(scale.get("y", 1.0)), t)
        if "uniform" in layer.keyframes:
            sx = sy = layer.prop("uniform", sx, t)
        x = layer.prop("x", float(pos.get("x", 0.0)), t)
        y = layer.prop("y", float(pos.get("y", 0.0)), t)
        rotation = layer.prop("rotation", float(clip.get("rotation", 0.0)), t)
        alpha = layer.prop("alpha", float(clip.get("alpha", 1.0)), t)
        if layer.kind == "text":
            alpha *= float(layer.material.get("global_alpha", 1.0))

        w, h = max(1, round(img.width * abs(sx))), max(1, round(img.height * abs(sy)))
        if (w, h) != img.size:
            img = img.resize((w, h), Image.BILINEAR)
        if flip.get("horizontal") or sx < 0:
            img = ImageOps.mirror(img)
        if flip.get("vertical") or sy < 0:
            img = ImageOps.flip(img)
        if rotation % 360:
            img = img.rotate(-rotation, resample=Image.BICUBIC, expand=True)
        if alpha < 0.999:
            a = img.getchannel("A").point(lambda v: round(v * max(0.0, alpha)))
            img = img.copy()
            img.putalpha(a)
        cx = self.w / 2 + x * self.w / 2
        cy = self.h / 2 - y * self.h / 2
        left, top = cx - img.width / 2, cy - img.height / 2
        if alpha > 0.001:
            _paste(canvas, img, round(left), round(top))
        return (left, top, left + img.width, top + img.height)

    def _fill_background(self, canvas: Image.Image, img: Image.Image, bg: dict[str, Any]) -> None:
        if bg.get("type") == "canvas_color":
            color = _hex_rgba(bg.get("color", "#000000FF"))
            canvas.paste(Image.new("RGBA", canvas.size, color))
            return
        cover = max(self.w / img.width, self.h / img.height)
        big = img.resize((max(1, round(img.width * cover)), max(1, round(img.height * cover))), Image.BILINEAR)
        left, top = (big.width - self.w) // 2, (big.height - self.h) // 2
        big = big.crop((left, top, left + self.w, top + self.h))
        radius = max(2.0, float(bg.get("blur", 0.0625)) * min(self.w, self.h) * BLUR_FACTOR)
        canvas.paste(big.filter(ImageFilter.GaussianBlur(radius)).convert("RGBA"))

    def _missing_tile(self, layer: Layer) -> Image.Image:
        mw = int(layer.material.get("width") or 16)
        mh = int(layer.material.get("height") or 9)
        fit = min(self.w / mw, self.h / mh)
        img = Image.new("RGBA", (max(2, round(mw * fit)), max(2, round(mh * fit))), (120, 0, 0, 255))
        draw = ImageDraw.Draw(img)
        font = load_font("bold", max(10, img.height // 12))
        name = layer.material.get("material_name") or Path(layer.path).name or "media"
        draw.multiline_text((img.width / 2, img.height / 2), f"MISSING\n{_short(name, 28)}", font=font,
                            fill=(255, 255, 255, 255), anchor="mm", align="center")
        return img

    def text_boxes(self, t: int) -> list[Placed]:
        """Where each visible text sits at time t, without decoding any media."""
        scratch = Image.new("RGBA", (self.w, self.h))
        return [Placed(layer, self._place(scratch, self.text_image(layer), layer, t))
                for layer in self.tl.layers if layer.kind == "text" and layer.visible_at(t)]

    # text ---------------------------------------------------------------
    def text_image(self, layer: Layer) -> Image.Image:
        key = (layer.seg.get("id", str(id(layer))), self.w)
        cached = self.text_cache.get(key)
        if cached is not None:
            return cached
        img = render_text(layer.material, self.w, self.h)
        self.text_cache[key] = img
        return img


def _paste(canvas: Image.Image, img: Image.Image, left: int, top: int) -> None:
    """alpha_composite with the source clipped to the canvas (it rejects negative offsets)."""
    x0, y0 = max(0, left), max(0, top)
    x1, y1 = min(canvas.width, left + img.width), min(canvas.height, top + img.height)
    if x1 <= x0 or y1 <= y0:
        return
    crop = img.crop((x0 - left, y0 - top, x1 - left, y1 - top))
    canvas.alpha_composite(crop, dest=(x0, y0))


def _hex_rgba(color: str) -> tuple[int, int, int, int]:
    text = (color or "#000000").lstrip("#")
    if len(text) == 6:
        text += "FF"
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4, 6))  # type: ignore[return-value]
    except ValueError:
        return (0, 0, 0, 255)


def _rgb01(values: Any, alpha: float = 1.0) -> tuple[int, int, int, int]:
    try:
        r, g, b = (max(0, min(255, round(float(v) * 255))) for v in list(values)[:3])
    except (TypeError, ValueError):
        r, g, b = 255, 255, 255
    return (r, g, b, max(0, min(255, round(alpha * 255))))


def _wrap(text: str, font, max_width: float) -> str:
    lines: list[str] = []
    for para in text.split("\n"):
        if font.getlength(para) <= max_width:
            lines.append(para)
            continue
        # Break on spaces where there are any, otherwise per character (CJK text).
        tokens = para.split(" ") if " " in para else list(para)
        joiner = " " if " " in para else ""
        line = ""
        for tok in tokens:
            trial = f"{line}{joiner}{tok}" if line else tok
            if font.getlength(trial) <= max_width or not line:
                line = trial
            else:
                lines.append(line)
                line = tok
        lines.append(line)
    return "\n".join(lines)


def render_text(material: dict[str, Any], out_w: int, out_h: int) -> Image.Image:
    try:
        content = json.loads(material.get("content") or "{}")
    except ValueError:
        content = {"text": str(material.get("content", ""))}
    text = content.get("text", "") or " "
    style = (content.get("styles") or [{}])[0]
    size = float(style.get("size", 8.0))
    px = max(6, round(size * min(out_w, out_h) * TEXT_SIZE_FACTOR))
    bold = bool(style.get("bold"))
    font = font_for(text, bold, px)

    fill = style.get("fill") or {}
    solid = (fill.get("content") or {}).get("solid") or {}
    color = _rgb01(solid.get("color", [1, 1, 1]), float(fill.get("alpha", 1.0)))
    align = {0: "left", 1: "center", 2: "right"}.get(int(material.get("alignment", 1) or 0), "center")
    spacing = round(px * (0.2 + max(0.0, float(material.get("line_spacing", 0.02)) - 0.02)))

    if material.get("type") == "subtitle":  # auto-wrap is on
        text = _wrap(text, font, float(material.get("line_max_width", 0.82)) * out_w)

    strokes = style.get("strokes") or []
    stroke_w, stroke_fill = 0, None
    if strokes:
        s = strokes[0]
        sc = ((s.get("content") or {}).get("solid") or {})
        stroke_w = max(1, round(float(s.get("width", 0.08)) * px))
        stroke_fill = _rgb01(sc.get("color", [0, 0, 0]), float(sc.get("alpha", 1.0)))

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    l, t, r, b = (math.floor(v) if i < 2 else math.ceil(v) for i, v in enumerate(
        probe.multiline_textbbox((0, 0), text, font=font, spacing=spacing, align=align, stroke_width=stroke_w)))
    tw, th = max(1, r - l), max(1, b - t)

    has_bg = bool(int(material.get("check_flag", 0) or 0) & 16) and material.get("background_color")
    pad_x = round(px * 0.35) if has_bg else 0
    pad_y = round(px * 0.2) if has_bg else 0
    shadows = style.get("shadows") or []
    margin = round(px * 0.3) if shadows else 0

    img = Image.new("RGBA", (tw + 2 * (pad_x + margin), th + 2 * (pad_y + margin)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    origin = (pad_x + margin - l, pad_y + margin - t)

    if has_bg:
        bg = _hex_rgba(str(material.get("background_color")))
        bg = bg[:3] + (round(255 * float(material.get("background_alpha", 1.0))),)
        radius = round(float(material.get("background_round_radius", 0.0)) * min(tw, th) / 2)
        draw.rounded_rectangle((margin, margin, img.width - margin - 1, img.height - margin - 1),
                               radius=radius, fill=bg)
    if shadows:
        sh = shadows[0]
        sc = ((sh.get("content") or {}).get("solid") or {})
        dist = float(sh.get("distance", 5.0)) * px * 0.02
        angle = math.radians(float(sh.get("angle", -45.0)))
        offset = (round(dist * math.cos(angle)), round(-dist * math.sin(angle)))
        shadow_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow_layer).multiline_text(
            (origin[0] + offset[0], origin[1] + offset[1]), text, font=font, spacing=spacing, align=align,
            fill=_rgb01(sc.get("color", [0, 0, 0]), float(sh.get("alpha", 1.0))),
        )
        blur = float(sh.get("diffuse", 0.025)) * px * 2
        if blur > 0.5:
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(blur))
        img.alpha_composite(shadow_layer)
    draw.multiline_text(origin, text, font=font, fill=color, spacing=spacing, align=align,
                        stroke_width=stroke_w, stroke_fill=stroke_fill)
    if style.get("underline"):
        y = origin[1] + th - max(1, px // 12)
        draw.line((origin[0] + l, y, origin[0] + r, y), fill=color, width=max(1, px // 14))
    return img


# --------------------------------------------------------------------------- streaming (for video)

class SegmentStream:
    """Decodes one video clip at the preview frame rate, in timeline order."""

    def __init__(self, layer: Layer, out_w: int, out_h: int, fps: int):
        self.layer = layer
        self.fps = fps
        self.index = -1
        self.last: Optional[Image.Image] = None
        self.proc: Optional[subprocess.Popen] = None
        src = int((layer.seg.get("source_timerange") or {}).get("start", 0))
        speed = float(layer.seg.get("speed") or 1.0)
        first = grab_frame(layer.path, src / US, (out_w * 2, out_h * 2))
        if first is None:
            return
        fit = min(out_w / first.width, out_h / first.height)
        self.size = (max(2, round(first.width * fit)), max(2, round(first.height * fit)))
        self.last = first.resize(self.size).convert("RGBA")
        src_dur = layer.duration * speed / US + 1.0
        cmd = [
            ffmpeg_exe(), "-v", "error", "-ss", f"{src / US:.3f}", "-i", layer.path, "-t", f"{src_dur:.3f}",
            "-an", "-vf", f"setpts=(PTS-STARTPTS)/{speed},fps={fps},scale={self.size[0]}:{self.size[1]}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_no_window())

    def frame_at(self, t: int) -> Optional[Image.Image]:
        if self.proc is None or self.proc.stdout is None:
            return self.last
        want = int((t - self.layer.start) * self.fps / US + 1e-6)
        nbytes = self.size[0] * self.size[1] * 3
        while self.index < want:
            buf = self.proc.stdout.read(nbytes)
            if len(buf) < nbytes:
                self.close()
                break
            self.index += 1
            if self.index >= want:
                self.last = Image.frombytes("RGB", self.size, buf).convert("RGBA")
        return self.last

    def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdout:
                    self.proc.stdout.close()
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            self.proc = None


# --------------------------------------------------------------------------- checks

def check_timeline(tl: Timeline, renderer: Renderer) -> list[str]:
    warnings: list[str] = []
    for path in tl.missing:
        warnings.append(f"Media file not found (shown as a red MISSING box): {path}")

    visual = sorted((l.start, l.end) for l in tl.layers if l.kind in ("video", "photo"))
    if visual:
        gaps, cursor = [], 0
        for start, end in visual:
            if start - cursor >= US // 20:
                gaps.append((cursor, start))
            cursor = max(cursor, end)
        if tl.duration - cursor >= US // 20:
            gaps.append((cursor, tl.duration))
        for a, b in gaps:
            warnings.append(f"No video or image on screen from {secs(a)}s to {secs(b)}s (black frames).")

    order = {id(l): n for n, l in enumerate(tl.layers)}
    for layer in (l for l in tl.layers if l.kind == "text"):
        mid = layer.start + layer.duration // 2
        placed = renderer.text_boxes(mid)
        mine = next((p for p in placed if p.layer is layer), None)
        if mine is None:
            continue
        l, t, r, b = mine.box
        tol_x, tol_y = renderer.w * 0.01, renderer.h * 0.01
        edges = [name for name, bad in (("left", l < -tol_x), ("right", r > renderer.w + tol_x),
                                        ("top", t < -tol_y), ("bottom", b > renderer.h + tol_y)) if bad]
        if edges:
            warnings.append(f"{layer.label} at {secs(mid)}s runs past the {' and '.join(edges)} edge of the frame.")
        for other in placed:
            if order[id(other.layer)] <= order[id(layer)]:
                continue  # each pair once
            ol, ot, or_, ob = other.box
            ix = max(0.0, min(r, or_) - max(l, ol))
            iy = max(0.0, min(b, ob) - max(t, ot))
            smaller = min((r - l) * (b - t), (or_ - ol) * (ob - ot)) or 1
            if ix * iy / smaller > 0.2:
                warnings.append(f"{layer.label} and {other.layer.label} overlap on screen at {secs(mid)}s.")
    return warnings




# --------------------------------------------------------------------------- frame selection & sheet

def pick_times(tl: Timeline, count: int) -> list[int]:
    if tl.duration <= 0:
        return [0]
    last = max(0, tl.duration - US // 30)
    events = sorted({min(last, l.start + l.duration // 2) for l in tl.layers})
    if len(events) > count:
        step = len(events) / count
        events = [events[int(i * step)] for i in range(count)]
    chosen = list(events)
    if len(chosen) < count:
        n = count - len(chosen)
        chosen += [round((i + 0.5) * tl.duration / n) for i in range(n)]
    chosen = sorted(min(last, max(0, c)) for c in chosen)
    out: list[int] = []
    for c in chosen:
        if not out or c - out[-1] >= US // 5:
            out.append(c)
    return out


def contact_sheet(frames: list[tuple[int, Image.Image]]) -> Image.Image:
    fw, fh = frames[0][1].size
    n = len(frames)
    if n <= 2:
        cols = n
    elif n <= 4:
        cols = 2
    else:
        cols = 4 if fw >= fh else 6
    target_w = 1600 if n > 2 else 1200
    tile_w = min(fw, (target_w - 8 * (cols + 1)) // cols)
    tile_h = round(fh * tile_w / fw)
    label_h = 22
    rows = math.ceil(n / cols)
    sheet = Image.new("RGB", (cols * tile_w + 8 * (cols + 1), rows * (tile_h + label_h) + 8 * (rows + 1)), (32, 32, 32))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=15)
    for i, (t, img) in enumerate(frames):
        r, c = divmod(i, cols)
        x = 8 + c * (tile_w + 8)
        y = 8 + r * (tile_h + label_h + 8)
        sheet.paste(img.resize((tile_w, tile_h), Image.LANCZOS), (x, y))
        draw.text((x + 2, y + tile_h + 3), f"#{i + 1}  {secs(t):.2f}s", font=font, fill=(230, 230, 230))
    return sheet


# --------------------------------------------------------------------------- video

def _atempo(speed: float) -> list[str]:
    parts = []
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append(f"atempo={speed:.6f}")
    return parts


def mix_audio(tl: Timeline, out_wav: Path) -> bool:
    if not tl.audio:
        return False
    cmd = [ffmpeg_exe(), "-v", "error", "-y"]
    filters, labels = [], []
    for i, part in enumerate(tl.audio):
        src_dur = part.duration * part.speed / US
        cmd += ["-ss", f"{part.src_start / US:.3f}", "-t", f"{src_dur:.3f}", "-i", part.path]
        chain = _atempo(part.speed) + [f"volume={part.volume:.4f}"]
        dur = part.duration / US
        if part.fade_in:
            chain.append(f"afade=t=in:st=0:d={part.fade_in / US:.3f}")
        if part.fade_out:
            chain.append(f"afade=t=out:st={max(0.0, dur - part.fade_out / US):.3f}:d={part.fade_out / US:.3f}")
        chain += ["aresample=44100", "aformat=channel_layouts=stereo", f"adelay={part.start // 1000}:all=1"]
        filters.append(f"[{i}:a]{','.join(chain)}[a{i}]")
        labels.append(f"[a{i}]")
    total = tl.duration / US
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,"
                   f"apad,atrim=0:{total:.3f}[out]")
    cmd += ["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", str(out_wav)]
    result = subprocess.run(cmd, capture_output=True, **_no_window())
    return result.returncode == 0 and out_wav.is_file()


def render_video(tl: Timeline, out_path: Path, height: int, fps: int) -> dict[str, Any]:
    scale = height / tl.height
    w = max(2, round(tl.width * scale / 2) * 2)
    h = max(2, round(tl.height * scale / 2) * 2)
    renderer = Renderer(tl, w, h, fps)
    wav = out_path.with_suffix(".wav")
    with_audio = mix_audio(tl, wav)

    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{w}x{h}", "-r", str(fps), "-i", "-"]
    if with_audio:
        cmd += ["-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out_path)]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, **_no_window())
    frames = max(1, math.ceil(tl.duration * fps / US))
    try:
        assert enc.stdin is not None
        for k in range(frames):
            t = k * US // fps
            renderer.close_finished(t)
            img, _ = renderer.frame(t, streaming=True)
            enc.stdin.write(img.tobytes())
        enc.stdin.close()
        err = enc.stderr.read().decode(errors="replace") if enc.stderr else ""
        if enc.wait() != 0:
            raise SpecError(f"ffmpeg could not encode the preview video: {err.strip()[-400:]}")
    finally:
        for stream in renderer.streams.values():
            stream.close()
        if enc.poll() is None:
            enc.kill()
        wav.unlink(missing_ok=True)
    return {"path": str(out_path), "size": f"{w}x{h}", "fps": fps, "has_audio": with_audio}


# --------------------------------------------------------------------------- entry point

def preview(drafts_dir: Path, name: str, times: Optional[list[float]] = None, frames: int = 12,
            video: bool = False, video_height: int = 480, fps: int = 15) -> tuple[dict[str, Any], bytes]:
    folder = draft_folder(drafts_dir, name)
    if not folder.is_dir():
        raise SpecError(f"No draft named '{folder.name}' in {drafts_dir}")
    tl = load_timeline(read_content(folder))
    if not tl.layers and not tl.audio:
        raise SpecError(f"Draft '{folder.name}' has nothing to preview yet.")

    if times:
        picks = sorted({min(max(0, round(s * US)), max(0, tl.duration - 1)) for s in times})[:MAX_FRAMES]
    else:
        picks = pick_times(tl, max(1, min(frames, MAX_FRAMES)))

    # Frames for Claude: about 480px on the long side when there are many, more when few.
    long_side = 480 if len(picks) > 4 else 800
    ratio = long_side / max(tl.width, tl.height)
    renderer = Renderer(tl, max(2, round(tl.width * ratio)), max(2, round(tl.height * ratio)))
    shots: list[tuple[int, Image.Image]] = []
    frame_info = []
    for i, t in enumerate(picks):
        img, placed = renderer.frame(t)
        shots.append((t, img))
        frame_info.append({"n": i + 1, "time_s": secs(t), "showing": [p.layer.label for p in placed]})

    out_dir = previews_dir() / folder.name
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet = contact_sheet(shots)
    sheet_path = out_dir / "contact_sheet.jpg"
    sheet.save(sheet_path, quality=85)
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=85)

    summary: dict[str, Any] = {
        "draft": folder.name,
        "duration_s": secs(tl.duration),
        "canvas": f"{tl.width}x{tl.height}",
        "frames": frame_info,
        "warnings": check_timeline(tl, renderer),
        "contact_sheet": str(sheet_path),
    }
    if tl.undrawn:
        shown = list(dict.fromkeys(tl.undrawn))
        summary["not_drawn_in_preview"] = shown[:20] + ([f"... and {len(shown) - 20} more"] if len(shown) > 20 else [])
    if video:
        summary["video"] = render_video(tl, out_dir / "preview.mp4", video_height, fps)
    summary["note"] = (
        "Approximate preview. Timing, layout, transforms, keyframes and text styling follow the draft; "
        "fonts are stand-ins, and CapCut effects, filters, transitions, animations, masks and stickers "
        "are listed under not_drawn_in_preview instead of drawn. Check those in CapCut."
    )
    return summary, buf.getvalue()
