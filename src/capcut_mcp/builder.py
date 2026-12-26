"""Turn a DraftSpec into CapCut draft files, and read or edit existing drafts."""

from __future__ import annotations

import datetime as _dt
import json
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Union

import pycapcut as cc
from pycapcut import assets as cc_assets
from pycapcut.script_file import ScriptFile

from . import __version__, catalog
from . import spec as S
from .paths import backups_dir

SPEC_FILE = "capcut_mcp_spec.json"
CONTENT_FILES = ("draft_content.json", "draft_info.json")
IMAGE_DEFAULT_US = 3_000_000
# Allow up to one frame of rounding past the end of a media file before failing.
SLACK_US = 40_000
MAX_BACKUPS_PER_DRAFT = 10

KEYFRAME_PROPS = {
    "position_x": cc.KeyframeProperty.position_x,
    "position_y": cc.KeyframeProperty.position_y,
    "rotation": cc.KeyframeProperty.rotation,
    "scale_x": cc.KeyframeProperty.scale_x,
    "scale_y": cc.KeyframeProperty.scale_y,
    "uniform_scale": cc.KeyframeProperty.uniform_scale,
    "opacity": cc.KeyframeProperty.alpha,
    "saturation": cc.KeyframeProperty.saturation,
    "contrast": cc.KeyframeProperty.contrast,
    "brightness": cc.KeyframeProperty.brightness,
    "volume": cc.KeyframeProperty.volume,
}

TRACK_TYPES = {
    "video": cc.TrackType.video,
    "audio": cc.TrackType.audio,
    "text": cc.TrackType.text,
    "subtitles": cc.TrackType.text,
    "effect": cc.TrackType.effect,
    "filter": cc.TrackType.filter,
    "sticker": cc.TrackType.sticker,
}


class SpecError(ValueError):
    """A problem in the spec, phrased so Claude can fix it."""


# --------------------------------------------------------------------------- helpers

def us(seconds: float) -> int:
    return int(round(seconds * 1_000_000))


def secs(microseconds: int) -> float:
    return round(microseconds / 1_000_000, 3)


def rgb(color: str) -> tuple[float, float, float]:
    text = color.strip().lstrip("#")
    if len(text) not in (6, 8):
        raise SpecError(f"Color '{color}' must look like #RRGGBB")
    try:
        r, g, b = (int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError as exc:
        raise SpecError(f"Color '{color}' must look like #RRGGBB") from exc
    return (r, g, b)


def rgba_hex(color: str) -> str:
    text = color.strip().lstrip("#").upper()
    if len(text) == 6:
        text += "FF"
    if len(text) != 8:
        raise SpecError(f"Color '{color}' must look like #RRGGBB or #RRGGBBAA")
    return "#" + text


def media_path(path: str) -> str:
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise SpecError(f"Media path '{path}' must be absolute, because CapCut opens it from the draft later")
    if not p.is_file():
        raise SpecError(f"Media file not found: {p}")
    return str(p.resolve())


def clip_settings(t: Optional[S.Transform]) -> Optional[cc.ClipSettings]:
    if t is None:
        return None
    sx = t.scale_x if t.scale_x is not None else (t.scale if t.scale is not None else 1.0)
    sy = t.scale_y if t.scale_y is not None else (t.scale if t.scale is not None else 1.0)
    return cc.ClipSettings(
        alpha=t.opacity, flip_horizontal=t.flip_horizontal, flip_vertical=t.flip_vertical,
        rotation=t.rotation, scale_x=sx, scale_y=sy, transform_x=t.x, transform_y=t.y,
    )


def text_parts(look: S.TextLook) -> dict[str, Any]:
    style = cc.TextStyle(
        size=look.size, bold=look.bold, italic=look.italic, underline=look.underline,
        color=rgb(look.color), alpha=look.opacity,
        align={"left": 0, "center": 1, "right": 2}[look.align],
        letter_spacing=look.letter_spacing, line_spacing=look.line_spacing,
        auto_wrapping=look.wrap, max_line_width=look.max_line_width,
    )
    parts: dict[str, Any] = {"style": style}
    if look.font:
        parts["font"] = catalog.resolve("font", look.font)
    if look.border:
        parts["border"] = cc.TextBorder(alpha=look.border.opacity, color=rgb(look.border.color), width=look.border.width)
    if look.background:
        b = look.background
        hex6 = "#" + b.color.strip().lstrip("#")[:6].upper()
        parts["background"] = cc.TextBackground(
            color=hex6, style=b.style, alpha=b.opacity, round_radius=b.round_radius, height=b.height, width=b.width,
        )
    if look.shadow:
        sh = look.shadow
        parts["shadow"] = cc.TextShadow(
            alpha=sh.opacity, color=rgb(sh.color), diffuse=sh.diffuse, distance=sh.distance, angle=sh.angle,
        )
    return parts


def _fit_source(clip_label: str, media_len: int, src_us: int, dur_us: Optional[int], speed: float) -> int:
    """Return the timeline duration, checking it fits inside the media."""
    available = media_len - src_us
    if available <= 0:
        raise SpecError(f"{clip_label}: source_start {secs(src_us)}s is past the end of the media ({secs(media_len)}s long)")
    if dur_us is None:
        return int(available / speed)
    needed = round(dur_us * speed)
    if needed > available + SLACK_US:
        raise SpecError(
            f"{clip_label}: needs {secs(needed)}s of media from {secs(src_us)}s at speed {speed}, "
            f"but the media is only {secs(media_len)}s long. Use duration <= {secs(int(available / speed))}."
        )
    return min(dur_us, int(available / speed))


# --------------------------------------------------------------------------- clip builders

def _video_clip(clip: S.VideoClip, start_us: int, label: str) -> cc.VideoSegment:
    material = cc.VideoMaterial(media_path(clip.media))
    src_us = us(clip.source_start)
    if material.material_type == "photo":
        dur_us = us(clip.duration) if clip.duration else IMAGE_DEFAULT_US
    else:
        dur_us = _fit_source(label, material.duration, src_us, us(clip.duration) if clip.duration else None, clip.speed)
    src_dur = min(round(dur_us * clip.speed), material.duration - src_us)
    seg = cc.VideoSegment(
        material, cc.Timerange(start_us, dur_us),
        source_timerange=cc.Timerange(src_us, src_dur), speed=clip.speed,
        volume=clip.volume, change_pitch=clip.change_pitch, clip_settings=clip_settings(clip.transform),
    )
    if clip.combo and (clip.intro or clip.outro):
        raise SpecError(f"{label}: use either combo or intro/outro, not both")
    if clip.intro:
        seg.add_animation(catalog.resolve("video_intro", clip.intro.name), _opt_us(clip.intro.duration))
    if clip.outro:
        seg.add_animation(catalog.resolve("video_outro", clip.outro.name), _opt_us(clip.outro.duration))
    if clip.combo:
        seg.add_animation(catalog.resolve("video_combo", clip.combo.name), _opt_us(clip.combo.duration))
    if clip.transition:
        seg.add_transition(catalog.resolve("transition", clip.transition.name), duration=_opt_us(clip.transition.duration))
    if clip.fade_in or clip.fade_out:
        seg.add_fade(us(clip.fade_in), us(clip.fade_out))
    for effect in clip.effects:
        seg.add_effect(catalog.resolve("video_effect", effect.name), effect.params)
    if clip.filter:
        seg.add_filter(catalog.resolve("filter", clip.filter.name), clip.filter.intensity)
    if clip.mask:
        m = clip.mask
        extra = {}
        if m.rect_width is not None:
            extra["rect_width"] = m.rect_width
        if m.round_corner is not None:
            extra["round_corner"] = m.round_corner
        seg.add_mask(
            catalog.resolve("mask", m.type), center_x=m.center_x, center_y=m.center_y, size=m.size,
            rotation=m.rotation, feather=m.feather, invert=m.invert, **extra,
        )
    if clip.blend_mode:
        seg.set_mix_mode(catalog.resolve("blend_mode", clip.blend_mode))
    if clip.chroma_key:
        k = clip.chroma_key
        seg.add_chroma(rgba_hex(k.color), intensity=k.intensity, shadow=k.shadow, edge_smooth=k.edge_smooth, spill=k.spill)
    if clip.background_fill:
        f = clip.background_fill
        seg.add_background_filling(f.type, f.blur, rgba_hex(f.color))
    for kf in clip.keyframes:
        seg.add_keyframe(KEYFRAME_PROPS[kf.property], us(kf.time), kf.value)
    return seg


def _audio_clip(clip: S.AudioClip, start_us: int, label: str) -> cc.AudioSegment:
    material = cc.AudioMaterial(media_path(clip.media))
    src_us = us(clip.source_start)
    dur_us = _fit_source(label, material.duration, src_us, us(clip.duration) if clip.duration else None, clip.speed)
    src_dur = min(round(dur_us * clip.speed), material.duration - src_us)
    seg = cc.AudioSegment(
        material, cc.Timerange(start_us, dur_us),
        source_timerange=cc.Timerange(src_us, src_dur), speed=clip.speed,
        volume=clip.volume, change_pitch=clip.change_pitch,
    )
    if clip.fade_in or clip.fade_out:
        seg.add_fade(us(clip.fade_in), us(clip.fade_out))
    for effect in clip.effects:
        seg.add_effect(catalog.resolve("audio_effect", effect.name), effect.params)
    for kf in clip.keyframes:
        seg.add_keyframe(us(kf.time), kf.volume)
    return seg


def _text_clip(clip: S.TextClip, start_us: int) -> cc.TextSegment:
    seg = cc.TextSegment(
        clip.text, cc.Timerange(start_us, us(clip.duration)),
        clip_settings=clip_settings(clip.transform), **text_parts(clip),
    )
    # CapCut wants intro/outro before the loop animation.
    if clip.intro:
        seg.add_animation(catalog.resolve("text_intro", clip.intro.name), _opt_us(clip.intro.duration))
    if clip.outro:
        seg.add_animation(catalog.resolve("text_outro", clip.outro.name), _opt_us(clip.outro.duration))
    if clip.loop:
        seg.add_animation(catalog.resolve("text_loop", clip.loop.name))
    for kf in clip.keyframes:
        if kf.property in ("saturation", "contrast", "brightness", "volume"):
            raise SpecError(f"Text keyframes support position, scale, rotation and opacity, not {kf.property}")
        seg.add_keyframe(KEYFRAME_PROPS[kf.property], us(kf.time), kf.value)
    if clip.bubble:
        try:
            seg.add_bubble(clip.bubble["effect_id"], clip.bubble["resource_id"])
        except KeyError as exc:
            raise SpecError("bubble needs both 'effect_id' and 'resource_id'") from exc
    if clip.fancy_text_id:
        seg.add_effect(clip.fancy_text_id)
    return seg


def _opt_us(seconds: Optional[float]) -> Optional[int]:
    return None if seconds is None else us(seconds)


# --------------------------------------------------------------------------- tracks

def add_tracks(script: ScriptFile, tracks: list[Any], *, index_base: int = 0) -> list[str]:
    """Add spec tracks to a script. Returns warnings."""
    warnings: list[str] = []
    per_type: dict[cc.TrackType, int] = {}
    used_names = set(script.tracks)

    for t_index, track in enumerate(tracks):
        ttype = TRACK_TYPES[track.type]
        layer = per_type.get(ttype, 0)
        per_type[ttype] = layer + 1
        name = track.name or f"{track.type}_{layer + 1}"
        if name in used_names:
            raise SpecError(f"Track #{t_index + 1}: two tracks are named '{name}'; track names must be unique")
        used_names.add(name)
        script.add_track(ttype, name, mute=getattr(track, "mute", False), relative_index=index_base + layer)

        if isinstance(track, S.SubtitleTrack):
            srt = media_path(track.srt)
            parts = text_parts(track)
            reference = cc.TextSegment("ref", cc.Timerange(0, 1_000_000), **parts)
            try:
                script.import_srt(
                    srt, name, time_offset=us(track.time_offset), style_reference=reference,
                    clip_settings=clip_settings(track.transform),
                )
            except Exception as exc:  # noqa: BLE001 - surface the library's message with context
                raise SpecError(f"Track '{name}': could not import {srt}: {exc}") from exc
            continue

        cursor = 0
        for c_index, clip in enumerate(track.clips):
            label = f"Track '{name}' clip #{c_index + 1}"
            start_us = us(clip.start) if getattr(clip, "start", None) is not None else cursor
            try:
                if isinstance(track, S.VideoTrack):
                    seg = _video_clip(clip, start_us, label)
                elif isinstance(track, S.AudioTrack):
                    seg = _audio_clip(clip, start_us, label)
                elif isinstance(track, S.TextTrack):
                    seg = _text_clip(clip, start_us)
                elif isinstance(track, S.StickerTrack):
                    seg = cc.StickerSegment(
                        clip.resource_id, cc.Timerange(start_us, us(clip.duration)),
                        clip_settings=clip_settings(clip.transform),
                    )
                elif isinstance(track, S.EffectTrack):
                    script.add_effect(
                        catalog.resolve("video_effect", clip.name), cc.Timerange(start_us, us(clip.duration)),
                        name, params=clip.params,
                    )
                    cursor = start_us + us(clip.duration)
                    continue
                elif isinstance(track, S.FilterTrack):
                    script.add_filter(
                        catalog.resolve("filter", clip.name), cc.Timerange(start_us, us(clip.duration)),
                        name, intensity=clip.intensity,
                    )
                    cursor = start_us + us(clip.duration)
                    continue
                else:  # pragma: no cover - the discriminated union makes this unreachable
                    raise SpecError(f"Unsupported track type {track.type}")
                script.add_segment(seg, name)
            except SpecError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise SpecError(f"{label}: {type(exc).__name__}: {exc}") from exc
            cursor = seg.end

        if (isinstance(track, S.VideoTrack) and layer == 0 and index_base == 0
                and track.clips and getattr(script, "maintrack_adsorb", True)):
            first = us(track.clips[0].start or 0)
            if first > 0:
                warnings.append(
                    f"Track '{name}' is the main video track and its first clip starts at {secs(first)}s; "
                    "with the main-track magnet on, CapCut moves it to 0s and closes gaps. "
                    "Put delayed clips on a second video track, or set main_track_magnet to false."
                )
    return warnings


def build_script(spec: S.DraftSpec) -> tuple[ScriptFile, list[str]]:
    script = ScriptFile(spec.width, spec.height, spec.fps, maintrack_adsorb=spec.main_track_magnet)
    warnings = add_tracks(script, spec.tracks)
    if not spec.tracks or script.duration == 0:
        warnings.append("The draft has no clips yet.")
    return script, warnings


# --------------------------------------------------------------------------- files on disk

def _check_name(name: str) -> str:
    clean = name.strip()
    if not clean or clean in (".", "..") or any(ch in clean for ch in '/\\:*?"<>|') or clean.startswith("."):
        raise SpecError(f"'{name}' is not a usable draft name; avoid / \\ : * ? \" < > | and a leading dot")
    return clean


def draft_folder(drafts_dir: Path, name: str) -> Path:
    return drafts_dir / _check_name(name)


def content_path(folder: Path) -> Optional[Path]:
    for filename in CONTENT_FILES:
        candidate = folder / filename
        if candidate.is_file():
            return candidate
    return None


def backup(folder: Path) -> Path:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = backups_dir() / f"{folder.name}-{stamp}"
    shutil.copytree(folder, target)
    olds = sorted(backups_dir().glob(f"{folder.name}-2*"))
    for old in olds[:-MAX_BACKUPS_PER_DRAFT]:
        shutil.rmtree(old, ignore_errors=True)
    return target


def _read_meta(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / "draft_meta_info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_meta(folder: Path, duration_us: int, keep: Optional[dict[str, Any]] = None, new_id: bool = False) -> None:
    """Write draft_meta_info.json with a unique id and this draft's name and paths."""
    meta = json.loads(Path(cc_assets.get_asset_path("DRAFT_META_TEMPLATE")).read_text(encoding="utf-8"))
    keep = keep or {}
    if keep:
        meta.update(keep)
    now_us = int(time.time() * 1_000_000)
    # The template ships one fixed id; every draft needs its own or CapCut may mix them up.
    if new_id or not keep.get("draft_id"):
        meta["draft_id"] = str(uuid.uuid4()).upper()
    meta["draft_name"] = folder.name
    meta["draft_fold_path"] = folder.as_posix()
    meta["draft_root_path"] = str(folder.parent)
    meta["tm_duration"] = duration_us
    meta.setdefault("tm_draft_create", now_us)
    meta["tm_draft_modified"] = now_us
    (folder / "draft_meta_info.json").write_text(json.dumps(meta, ensure_ascii=False, indent=4), encoding="utf-8")


def _write_content(folder: Path, text: str) -> None:
    (folder / "draft_content.json").write_text(text, encoding="utf-8")
    # CapCut for Mac reads draft_info.json; write both there.
    if sys.platform == "darwin":
        (folder / "draft_info.json").write_text(text, encoding="utf-8")


def is_ours(folder: Path) -> bool:
    return (folder / SPEC_FILE).is_file()


def build_draft(drafts_dir: Path, name: str, spec: S.DraftSpec, overwrite: bool = False) -> dict[str, Any]:
    folder = draft_folder(drafts_dir, name)
    # Build in memory first, so a bad spec never touches the disk.
    script, warnings = build_script(spec)
    content = script.dumps()

    backup_path: Optional[Path] = None
    keep: dict[str, Any] = {}
    if folder.exists():
        if not is_ours(folder):
            raise SpecError(
                f"A draft named '{folder.name}' already exists and was not made by this server. "
                "Pick another name, or use edit_draft to change it."
            )
        if not overwrite:
            raise SpecError(
                f"Draft '{folder.name}' already exists. Pass overwrite=true to rebuild it from the new spec "
                "(edits made inside CapCut since the last build are replaced; a backup is kept)."
            )
        old = _read_meta(folder)
        keep = {k: old[k] for k in ("draft_id", "tm_draft_create") if k in old}
        backup_path = backup(folder)
        shutil.rmtree(folder)

    folder.mkdir(parents=True)
    _write_content(folder, content)
    write_meta(folder, script.duration, keep)
    (folder / SPEC_FILE).write_text(
        json.dumps({"generator": f"capcut-mcp {__version__}", "spec": spec.model_dump(mode="json", exclude_defaults=True)},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    result: dict[str, Any] = {
        "draft": folder.name,
        "path": str(folder),
        "duration_s": secs(script.duration),
        "canvas": f"{spec.width}x{spec.height} @ {spec.fps}fps",
        "tracks": summarize(json.loads(content))["tracks"],
        "next_step": (
            "Open CapCut and pick this draft from the projects list. If it is not listed yet, restart CapCut. "
            "If the draft was open in CapCut while it was rebuilt, close it without saving and reopen it."
        ),
    }
    if backup_path:
        result["backup_of_previous_version"] = str(backup_path)
    if warnings:
        result["warnings"] = warnings
    return result


def load_spec(drafts_dir: Path, name: str) -> dict[str, Any]:
    folder = draft_folder(drafts_dir, name)
    if not is_ours(folder):
        raise SpecError(
            f"'{folder.name}' has no saved spec: it was not built by this server. Use inspect_draft to read it."
        )
    return json.loads((folder / SPEC_FILE).read_text(encoding="utf-8"))["spec"]


# --------------------------------------------------------------------------- reading drafts

def read_content(folder: Path) -> dict[str, Any]:
    path = content_path(folder)
    if path is None:
        raise SpecError(f"No draft_content.json or draft_info.json in {folder}")
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SpecError(
            f"{path.name} in '{folder.name}' is not plain JSON. Recent CapCut versions can encrypt drafts, "
            "and encrypted drafts cannot be read or edited. Drafts built by this server stay readable."
        ) from exc


def _text_of(material: dict[str, Any]) -> str:
    content = material.get("content")
    if isinstance(content, str):
        try:
            return json.loads(content).get("text", content)
        except ValueError:
            return content
    return material.get("text", "") or ""


def summarize(content: dict[str, Any], *, materials: bool = False) -> dict[str, Any]:
    mats = content.get("materials", {}) or {}
    by_id: dict[str, str] = {}
    for v in mats.get("videos", []) or []:
        by_id[v.get("id", "")] = f"{v.get('type', 'video')}: {v.get('material_name') or v.get('path', '')}"
    for a in mats.get("audios", []) or []:
        by_id[a.get("id", "")] = f"audio: {a.get('name') or a.get('path', '')}"
    for t in mats.get("texts", []) or []:
        by_id[t.get("id", "")] = f"text: {_text_of(t)}"
    for s in mats.get("stickers", []) or []:
        by_id[s.get("id", "")] = f"sticker: {s.get('resource_id', '')}"
    for key in ("video_effects", "effects", "filters"):
        for e in mats.get(key, []) or []:
            by_id.setdefault(e.get("id", ""), f"{e.get('type', key)}: {e.get('name', '')}")

    counters: dict[str, int] = {}
    tracks = []
    for tr in content.get("tracks", []) or []:
        ttype = tr.get("type", "?")
        idx = counters.get(ttype, 0)
        counters[ttype] = idx + 1
        segs = []
        for i, seg in enumerate(tr.get("segments", []) or []):
            tgt = seg.get("target_timerange") or {}
            segs.append({
                "index": i,
                "start_s": secs(int(tgt.get("start", 0))),
                "duration_s": secs(int(tgt.get("duration", 0))),
                "content": by_id.get(seg.get("material_id", ""), seg.get("material_id", "")),
            })
        tracks.append({"type": ttype, "index_in_type": idx, "name": tr.get("name", ""), "segments": segs})

    out: dict[str, Any] = {
        "duration_s": secs(int(content.get("duration", 0))),
        "canvas": content.get("canvas_config", {}),
        "fps": content.get("fps"),
        "tracks": tracks,
    }
    if materials:
        out["media_files"] = sorted({
            m.get("path", "") for key in ("videos", "audios") for m in mats.get(key, []) or [] if m.get("path")
        })
        out["stickers"] = [
            {"resource_id": s.get("resource_id"), "name": s.get("name", "")} for s in mats.get("stickers", []) or []
        ]
        out["text_styles"] = [
            {"type": e.get("type"), "effect_id": e.get("effect_id"), "resource_id": e.get("resource_id"), "name": e.get("name", "")}
            for e in mats.get("effects", []) or [] if e.get("type") in ("text_shape", "text_effect")
        ]
    return out


def inspect_draft(drafts_dir: Path, name: str) -> dict[str, Any]:
    folder = draft_folder(drafts_dir, name)
    if not folder.is_dir():
        raise SpecError(f"No draft named '{folder.name}' in {drafts_dir}")
    info = summarize(read_content(folder), materials=True)
    info["draft"] = folder.name
    info["built_by_this_server"] = is_ours(folder)
    return info


def list_drafts(drafts_dir: Path) -> list[dict[str, Any]]:
    rows = []
    for folder in drafts_dir.iterdir():
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        cpath = content_path(folder)
        if cpath is None:
            continue
        meta = _read_meta(folder)
        rows.append({
            "name": folder.name,
            "modified": _dt.datetime.fromtimestamp(cpath.stat().st_mtime).isoformat(timespec="seconds"),
            "duration_s": secs(int(meta.get("tm_duration", 0) or 0)),
            "built_by_this_server": is_ours(folder),
        })
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows


# --------------------------------------------------------------------------- editing CapCut-made drafts

def _imported_track(script: ScriptFile, ttype: str, track: Union[str, int, None]):
    track_type = {"video": cc.TrackType.video, "audio": cc.TrackType.audio, "text": cc.TrackType.text}[ttype]
    if isinstance(track, str):
        return script.get_imported_track(track_type, name=track)
    return script.get_imported_track(track_type, index=track or 0)


def edit_draft(drafts_dir: Path, name: str, operations: list[Any], save_as: Optional[str]) -> dict[str, Any]:
    from .server_models import AddTracks, ReplaceClipMedia, ReplaceMediaByName, ReplaceText  # local: avoid cycle

    source = draft_folder(drafts_dir, name)
    if not source.is_dir():
        raise SpecError(f"No draft named '{source.name}' in {drafts_dir}")
    read_content(source)  # fail early with a clear message if it is encrypted
    if save_as:
        target = draft_folder(drafts_dir, save_as)
        if target.exists():
            raise SpecError(f"A draft named '{target.name}' already exists; choose another save_as name")
    else:
        target = source

    # Work on a scratch copy so a failed operation leaves the draft untouched.
    scratch = backups_dir() / f".edit-{uuid.uuid4().hex}"
    shutil.copytree(source, scratch)
    try:
        cpath = content_path(scratch)
        assert cpath is not None
        script = ScriptFile.load_template(str(cpath))
        done: list[str] = []
        for n, op in enumerate(operations, 1):
            try:
                if isinstance(op, ReplaceText):
                    track = _imported_track(script, "text", op.track)
                    script.replace_text(track, op.segment_index, op.text)
                    done.append(f"replaced text of text track {op.track!r} clip {op.segment_index}")
                elif isinstance(op, ReplaceMediaByName):
                    path = media_path(op.new_media)
                    material = cc.AudioMaterial(path) if op.kind == "audio" else cc.VideoMaterial(path)
                    script.replace_material_by_name(op.material_name, material)
                    done.append(f"replaced media '{op.material_name}' with {path}")
                elif isinstance(op, ReplaceClipMedia):
                    path = media_path(op.new_media)
                    material = cc.AudioMaterial(path) if op.track_type == "audio" else cc.VideoMaterial(path)
                    track = _imported_track(script, op.track_type, op.track)
                    src = None
                    if op.source_start is not None:
                        seg_dur = track.segments[op.segment_index].duration
                        src = cc.Timerange(us(op.source_start), seg_dur)
                    script.replace_material_by_seg(track, op.segment_index, material, src)
                    done.append(f"replaced media of {op.track_type} track {op.track!r} clip {op.segment_index}")
                elif isinstance(op, AddTracks):
                    for w in add_tracks(script, op.tracks, index_base=100):
                        done.append("warning: " + w)
                    done.append(f"added {len(op.tracks)} track(s) on top")
            except SpecError as exc:
                raise SpecError(f"Operation #{n} ({op.op}): {exc}") from exc
            except Exception as exc:  # noqa: BLE001
                raise SpecError(f"Operation #{n} ({op.op}): {type(exc).__name__}: {exc}") from exc
        text = script.dumps()
        (scratch / cpath.name).write_text(text, encoding="utf-8")
        if sys.platform == "darwin" and cpath.name == "draft_content.json" and (scratch / "draft_info.json").exists():
            (scratch / "draft_info.json").write_text(text, encoding="utf-8")
    except Exception:
        shutil.rmtree(scratch, ignore_errors=True)
        raise

    result: dict[str, Any] = {"done": done}
    if target == source:
        result["backup_of_previous_version"] = str(backup(source))
        shutil.rmtree(source)
    old_meta = _read_meta(scratch)
    shutil.move(str(scratch), str(target))
    keep = {k: v for k, v in old_meta.items() if k not in ("draft_name", "draft_fold_path", "draft_root_path")}
    write_meta(target, script.duration, keep, new_id=target != source)
    (target / SPEC_FILE).unlink(missing_ok=True)  # edited by hand now; its spec no longer describes it
    result.update({"draft": target.name, "path": str(target), "duration_s": secs(script.duration)})
    result["next_step"] = "Close this draft in CapCut if it is open, then reopen it to see the changes."
    return result
