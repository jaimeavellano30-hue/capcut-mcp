"""End-to-end tests: build drafts from real media and check the files CapCut will read."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from capcut_mcp import builder, catalog
from capcut_mcp.server_models import AddTracks, ReplaceText
from capcut_mcp.spec import DraftSpec

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is needed to make test media")


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture(scope="session")
def media(tmp_path_factory) -> dict[str, str]:
    d = tmp_path_factory.mktemp("media")
    files = {
        "clip_a": d / "clip_a.mp4",
        "clip_b": d / "clip_b.mp4",
        "photo": d / "photo.png",
        "music": d / "music.mp3",
        "subs": d / "subs.srt",
    }
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=5", "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(files["clip_a"]))
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(files["clip_b"]))
    _ffmpeg("-f", "lavfi", "-i", "color=c=blue:size=800x600", "-frames:v", "1", str(files["photo"]))
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:duration=8", str(files["music"]))
    files["subs"].write_text(
        "1\n00:00:00,500 --> 00:00:02,000\nHello there\n\n2\n00:00:02,500 --> 00:00:04,000\nSecond line\n",
        encoding="utf-8",
    )
    return {k: str(v) for k, v in files.items()}


@pytest.fixture()
def drafts(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "com.lveditor.draft"
    root.mkdir()
    monkeypatch.setenv("CAPCUT_DRAFTS_DIR", str(root))
    monkeypatch.setenv("CAPCUT_MCP_BACKUP_DIR", str(tmp_path / "backups"))
    return root


def first(category: str) -> str:
    return catalog.search(category, limit=1)["results"][0]["name"]


def full_spec(media: dict[str, str]) -> DraftSpec:
    return DraftSpec.model_validate({
        "width": 1080, "height": 1920, "fps": 30,
        "tracks": [
            {"type": "video", "name": "main", "clips": [
                {"media": media["clip_a"], "duration": 4, "intro": {"name": first("video_intro")},
                 "transition": {"name": first("transition"), "duration": 0.5},
                 "filter": {"name": first("filter"), "intensity": 60},
                 "background_fill": {"type": "blur"}, "fade_out": 0.5},
                {"media": media["clip_b"], "speed": 1.5, "effects": [{"name": first("video_effect")}]},
                {"media": media["photo"], "duration": 2.5, "outro": {"name": first("video_outro")},
                 "keyframes": [{"property": "opacity", "time": 0, "value": 1},
                               {"property": "opacity", "time": 2.5, "value": 0}]},
            ]},
            {"type": "video", "name": "overlay", "clips": [
                {"media": media["photo"], "start": 1, "duration": 2,
                 "transform": {"x": 0.5, "y": 0.5, "scale": 0.3}, "blend_mode": "screen",
                 "mask": {"type": "circle", "size": 0.8}},
            ]},
            {"type": "audio", "name": "music", "clips": [
                {"media": media["music"], "volume": 0.5, "fade_in": 1, "fade_out": 1},
            ]},
            {"type": "text", "name": "titles", "clips": [
                {"text": "Hello\nCapCut", "duration": 2.5, "size": 12, "color": "#FFD700", "bold": True,
                 "font": first("font"), "border": {"color": "#000000", "width": 30},
                 "intro": {"name": first("text_intro")}, "loop": {"name": first("text_loop")}},
                {"text": "Part two", "start": 4, "duration": 2, "transform": {"y": -0.8},
                 "background": {"color": "#000000", "opacity": 0.6}},
            ]},
            {"type": "subtitles", "srt": media["subs"], "color": "#FFFFFF"},
            {"type": "effect", "clips": [{"name": first("video_effect"), "start": 0, "duration": 1}]},
            {"type": "filter", "clips": [{"name": first("filter"), "start": 2, "duration": 3, "intensity": 40}]},
        ],
    })


def test_build_full_draft(media, drafts):
    result = builder.build_draft(drafts, "Test Project", full_spec(media))
    folder = drafts / "Test Project"

    content = json.loads((folder / "draft_content.json").read_text(encoding="utf-8"))
    assert content["canvas_config"]["width"] == 1080 and content["canvas_config"]["height"] == 1920
    types = [t["type"] for t in content["tracks"]]
    assert types.count("video") == 2 and "audio" in types and types.count("text") == 2
    assert "effect" in types and "filter" in types

    main = next(t for t in content["tracks"] if t["name"] == "main")
    starts = [s["target_timerange"]["start"] for s in main["segments"]]
    durations = [s["target_timerange"]["duration"] for s in main["segments"]]
    # Clips without a start are placed back to back; clip_b (3s at 1.5x) lasts 2s.
    assert starts == [0, 4_000_000, 6_000_000]
    assert durations == [4_000_000, 2_000_000, 2_500_000]
    assert result["duration_s"] == pytest.approx(8.5)  # main track: 4 + 2 + 2.5s, longer than the 8s music
    assert content["materials"]["transitions"] and content["materials"]["masks"]

    meta = json.loads((folder / "draft_meta_info.json").read_text(encoding="utf-8"))
    assert meta["draft_name"] == "Test Project"
    assert meta["draft_fold_path"].endswith("/Test Project")
    assert (folder / builder.SPEC_FILE).is_file()

    texts = [json.loads(m["content"])["text"] for m in content["materials"]["texts"]]
    assert "Hello\nCapCut" in texts and "Hello there" in texts and "Second line" in texts


def test_rebuild_keeps_id_and_backs_up(media, drafts, tmp_path):
    spec = full_spec(media)
    builder.build_draft(drafts, "Again", spec)
    first_id = json.loads((drafts / "Again" / "draft_meta_info.json").read_text())["draft_id"]

    with pytest.raises(builder.SpecError, match="overwrite=true"):
        builder.build_draft(drafts, "Again", spec)

    result = builder.build_draft(drafts, "Again", spec, overwrite=True)
    assert json.loads((drafts / "Again" / "draft_meta_info.json").read_text())["draft_id"] == first_id
    assert Path(result["backup_of_previous_version"]).is_dir()

    round_trip = DraftSpec.model_validate(builder.load_spec(drafts, "Again"))
    assert round_trip == spec


def test_distinct_draft_ids(media, drafts):
    spec = DraftSpec.model_validate({"tracks": [{"type": "text", "clips": [{"text": "x"}]}]})
    builder.build_draft(drafts, "One", spec)
    builder.build_draft(drafts, "Two", spec)
    ids = {json.loads((drafts / n / "draft_meta_info.json").read_text())["draft_id"] for n in ("One", "Two")}
    assert len(ids) == 2


def test_bad_spec_leaves_disk_alone(media, drafts):
    bad = DraftSpec.model_validate({"tracks": [{"type": "video", "clips": [{"media": media["clip_b"], "duration": 10}]}]})
    with pytest.raises(builder.SpecError, match="only 3.0s long"):
        builder.build_draft(drafts, "Broken", bad)
    assert not (drafts / "Broken").exists()


def test_unknown_names_suggest(media, drafts):
    with pytest.raises(ValueError, match="search_catalog"):
        catalog.resolve("transition", "definitely not a transition")
    assert catalog.resolve("blend_mode", "Soft Light").name == "柔光"
    assert catalog.resolve("mask", "circle").name == "圆形"


def test_refuses_to_overwrite_capcut_drafts(media, drafts):
    (drafts / "Made In CapCut").mkdir()
    (drafts / "Made In CapCut" / "draft_content.json").write_text("{}")
    spec = DraftSpec.model_validate({"tracks": [{"type": "text", "clips": [{"text": "x"}]}]})
    with pytest.raises(builder.SpecError, match="not made by this server"):
        builder.build_draft(drafts, "Made In CapCut", spec, overwrite=True)


def test_inspect_and_edit(media, drafts):
    builder.build_draft(drafts, "Source", full_spec(media))
    info = builder.inspect_draft(drafts, "Source")
    titles = next(t for t in info["tracks"] if t["name"] == "titles")
    assert titles["segments"][0]["content"] == "text: Hello\nCapCut"

    ops = [
        ReplaceText(op="replace_text", track="titles", segment_index=1, text="Changed!"),
        AddTracks.model_validate({"op": "add_tracks", "tracks": [
            {"type": "text", "name": "extra", "clips": [{"text": "On top", "start": 0, "duration": 1}]},
        ]}),
    ]
    result = builder.edit_draft(drafts, "Source", ops, save_as="Edited")
    assert result["draft"] == "Edited"

    edited = builder.inspect_draft(drafts, "Edited")
    contents = [s["content"] for t in edited["tracks"] for s in t["segments"]]
    assert "text: Changed!" in contents and "text: On top" in contents
    # The original is untouched, and the copy got its own id.
    original = builder.inspect_draft(drafts, "Source")
    assert "text: Part two" in [s["content"] for t in original["tracks"] for s in t["segments"]]
    ids = {json.loads((drafts / n / "draft_meta_info.json").read_text())["draft_id"] for n in ("Source", "Edited")}
    assert len(ids) == 2


def test_list_drafts(media, drafts):
    spec = DraftSpec.model_validate({"tracks": [{"type": "text", "clips": [{"text": "x"}]}]})
    builder.build_draft(drafts, "Listed", spec)
    rows = builder.list_drafts(drafts)
    assert rows[0]["name"] == "Listed" and rows[0]["built_by_this_server"]
