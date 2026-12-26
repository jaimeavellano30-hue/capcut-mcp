"""Preview tests: exact pixel checks on solid-color media, the problem checks, and the video."""

from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from capcut_mcp import builder, preview
from capcut_mcp.spec import DraftSpec

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is needed to make test media")

W, H = 384, 216  # renderer size for pixel checks (a 1920x1080 draft at 1/5 scale)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, str]:
    d = tmp_path_factory.mktemp("solid")
    red = d / "red.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=c=red:size=1280x720:rate=30:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=4", "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(red))
    files = {"red": str(red)}
    for name, color, size in (("blue", "blue", (800, 600)), ("green", "lime", (400, 400))):
        path = d / f"{name}.png"
        Image.new("RGB", size, color).save(path)
        files[name] = str(path)
    return files


@pytest.fixture()
def drafts(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "drafts"
    root.mkdir()
    monkeypatch.setenv("CAPCUT_MCP_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("CAPCUT_MCP_PREVIEW_DIR", str(tmp_path / "previews"))
    return root


def build(drafts: Path, name: str, spec: dict) -> preview.Timeline:
    builder.build_draft(drafts, name, DraftSpec.model_validate(spec))
    return preview.load_timeline(builder.read_content(drafts / name))


def close(pixel, expected, tol=40) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(pixel[:3], expected))


def test_layout_matches_the_draft(media, drafts):
    tl = build(drafts, "Layout", {"tracks": [
        {"type": "video", "clips": [
            {"media": media["red"], "duration": 2},
            {"media": media["blue"], "duration": 2},
        ]},
        {"type": "video", "name": "pip", "clips": [
            {"media": media["green"], "start": 0.5, "duration": 1,
             "transform": {"x": 0.5, "y": 0.5, "scale": 0.25}},
        ]},
    ]})
    r = preview.Renderer(tl, W, H)

    img, placed = r.frame(1_000_000)
    assert close(img.getpixel((W // 2, H // 2)), (255, 0, 0))
    # The overlay is centered at 3/4 width and 1/4 height (y is measured upward).
    assert close(img.getpixel((W * 3 // 4, H // 4)), (0, 255, 0))
    assert close(img.getpixel((W // 4, H * 3 // 4)), (255, 0, 0))
    assert [p.layer.track for p in placed] == ["video_1", "pip"]

    img, _ = r.frame(3_000_000)
    assert close(img.getpixel((W // 2, H // 2)), (0, 0, 255))
    # A 4:3 image in a 16:9 frame is fitted with black bars at the sides, as CapCut does.
    assert close(img.getpixel((3, H // 2)), (0, 0, 0))


def test_opacity_keyframes_and_text_background(media, drafts):
    tl = build(drafts, "Fade", {"tracks": [
        {"type": "video", "clips": [
            {"media": media["blue"], "duration": 2, "keyframes": [
                {"property": "opacity", "time": 0, "value": 1}, {"property": "opacity", "time": 2, "value": 0}]},
        ]},
        {"type": "text", "clips": [
            {"text": "Hi", "start": 0, "duration": 2, "size": 10, "color": "#FFFFFF",
             "transform": {"y": -0.7}, "background": {"color": "#FFFF00"}},
        ]},
    ]})
    r = preview.Renderer(tl, W, H)
    early, _ = r.frame(0)
    late, placed = r.frame(1_900_000)
    assert close(early.getpixel((W // 2, H // 2)), (0, 0, 255))
    assert late.getpixel((W // 2, H // 2))[2] < 40  # almost fully faded
    text_box = next(p.box for p in placed if p.layer.kind == "text")
    left, top = int(text_box[0]) + 2, int(text_box[1]) + 2
    assert close(late.getpixel((left, top)), (255, 255, 0))  # corner of the yellow box


def test_checks_find_problems(media, drafts):
    tl = build(drafts, "Problems", {"main_track_magnet": False, "tracks": [
        {"type": "video", "clips": [{"media": media["red"], "start": 1, "duration": 2}]},
        {"type": "text", "name": "a", "clips": [
            {"text": "This line is far too long to fit", "start": 1, "duration": 2, "size": 12,
             "transform": {"x": 0.8}},
        ]},
        {"type": "text", "name": "b", "clips": [{"text": "Title", "start": 1, "duration": 2}]},
        {"type": "text", "name": "c", "clips": [{"text": "Title 2", "start": 1, "duration": 2}]},
    ]})
    warnings = preview.check_timeline(tl, preview.Renderer(tl, W, H))
    text = "\n".join(warnings)
    assert "from 0.0s to 1.0s" in text
    assert "runs past the right edge" in text
    assert "'Title' and text 'Title 2' overlap" in text


def test_missing_media_is_drawn_and_reported(media, drafts, tmp_path):
    photo = tmp_path / "gone.png"
    shutil.copy(media["blue"], photo)
    build(drafts, "Missing", {"tracks": [{"type": "video", "clips": [{"media": str(photo), "duration": 2}]}]})
    photo.unlink()
    summary, jpeg = preview.preview(drafts, "Missing", frames=2)
    assert any("not found" in w for w in summary["warnings"])
    sheet = Image.open(io.BytesIO(jpeg)).convert("RGB")
    assert close(sheet.getpixel((sheet.width // 4, sheet.height // 2)), (120, 0, 0))


def test_full_preview_with_video(media, drafts):
    spec = {"tracks": [
        {"type": "video", "clips": [
            {"media": media["red"], "duration": 2, "transition": {"name": "White Flash"}},
            {"media": media["red"], "source_start": 1, "speed": 2},
        ]},
        {"type": "text", "clips": [{"text": "Hello", "duration": 2}]},
    ]}
    build(drafts, "Video", spec)
    summary, jpeg = preview.preview(drafts, "Video", times=[0.5, 2.5], video=True, video_height=240, fps=10)

    assert [f["time_s"] for f in summary["frames"]] == [0.5, 2.5]
    assert summary["frames"][0]["showing"] == ["video_1 #1 red.mp4", "text 'Hello'"]
    assert any("transition 'White Flash'" in n for n in summary["not_drawn_in_preview"])
    assert Path(summary["contact_sheet"]).is_file()
    Image.open(io.BytesIO(jpeg)).verify()

    import pymediainfo
    video = summary["video"]
    info = pymediainfo.MediaInfo.parse(video["path"])
    assert video["has_audio"] and info.audio_tracks
    # 2s + (4s - 1s) / 2x = 3.5s
    assert abs(float(info.general_tracks[0].duration) / 1000 - 3.5) < 0.2


def test_picks_frames_across_the_timeline(media, drafts):
    tl = build(drafts, "Picks", {"tracks": [{"type": "video", "clips": [
        {"media": media["blue"], "duration": 5}, {"media": media["red"], "duration": 3}]}]})
    times = preview.pick_times(tl, 6)
    assert len(times) == 6 and times == sorted(times)
    assert times[0] < 2_500_000 and times[-1] > 5_000_000 and times[-1] < tl.duration
