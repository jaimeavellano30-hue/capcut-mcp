"""MCP server exposing CapCut desktop drafts to Claude Code."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field
from typing_extensions import Annotated

from . import builder, catalog, preview
from .paths import resolve_drafts_dir
from .server_models import EditOperation
from .spec import DraftSpec

INSTRUCTIONS = """\
Builds and edits CapCut desktop projects ("drafts") by writing CapCut's draft files.
CapCut has no live API: the user opens the result in CapCut and exports the video there.

Workflow:
1. probe_media on the user's files to learn their lengths and sizes.
2. search_catalog to find names of transitions, animations, effects, filters and fonts.
   Most names are Chinese (CapCut's internal names); search by fragments or browse a category.
3. build_draft with a full timeline spec. To change it, get_draft_spec, edit, then build_draft
   again with overwrite=true. Rebuilding replaces edits made inside CapCut, so ask first if the
   user may have edited the draft in CapCut.
4. For projects the user made in CapCut, use inspect_draft then edit_draft (replace text, swap
   media, add tracks on top). Prefer save_as so the original stays untouched.
5. After building or editing, call preview_draft and look at the frames: fix anything wrong
   (text off screen or overlapping, black gaps, wrong order, missing media) before telling the
   user it is done. Offer video=true when the user wants to watch a rough cut.
Media paths must be absolute paths on this computer. Times are in seconds.
"""

mcp = MCPServer("capcut", instructions=INSTRUCTIONS)

F = TypeVar("F", bound=Callable[..., Any])

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def friendly_errors(fn: F) -> F:
    """Report expected failures to Claude as readable tool errors."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except (builder.SpecError, FileNotFoundError, FileExistsError, ValueError, PermissionError) as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper  # type: ignore[return-value]


def _drafts() -> Path:
    return resolve_drafts_dir()


@mcp.tool(annotations=READ_ONLY)
@friendly_errors
def list_drafts() -> dict[str, Any]:
    """List the CapCut drafts on this computer, newest first, and show where the drafts folder is."""
    folder = _drafts()
    return {"drafts_folder": str(folder), "drafts": builder.list_drafts(folder)}


@mcp.tool(annotations=READ_ONLY)
@friendly_errors
def probe_media(
    paths: Annotated[list[str], Field(description="Absolute paths to video, image or audio files", max_length=200)],
) -> list[dict[str, Any]]:
    """Read the duration, size and audio presence of media files, to plan a timeline."""
    import pymediainfo

    out = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.is_file():
            out.append({"path": raw, "error": "file not found"})
            continue
        try:
            info = pymediainfo.MediaInfo.parse(str(p))
        except Exception as exc:  # noqa: BLE001
            out.append({"path": str(p), "error": f"could not read: {exc}"})
            continue
        general = info.general_tracks[0] if info.general_tracks else None
        row: dict[str, Any] = {"path": str(p.resolve())}
        if info.video_tracks:
            v = info.video_tracks[0]
            row.update(kind="gif" if p.suffix.lower() == ".gif" else "video",
                       width=v.width, height=v.height, fps=_num(v.frame_rate))
        elif info.image_tracks:
            i = info.image_tracks[0]
            row.update(kind="image", width=i.width, height=i.height)
        elif info.audio_tracks:
            row["kind"] = "audio"
        else:
            row["kind"] = "unknown"
        duration = _num(getattr(general, "duration", None))
        if duration and row["kind"] != "image":
            row["duration_s"] = round(duration / 1000, 3)
        row["has_audio"] = bool(info.audio_tracks)
        out.append(row)
    return out


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@mcp.tool(annotations=READ_ONLY)
@friendly_errors
def search_catalog(
    category: Annotated[str, Field(description="One of: " + ", ".join(catalog.CATEGORIES))],
    query: Annotated[str, Field(description="Part of a name; empty lists the first results")] = "",
    limit: Annotated[int, Field(ge=1, le=300)] = 40,
    include_pro: Annotated[bool, Field(description="Include resources that need CapCut Pro")] = True,
) -> dict[str, Any]:
    """Find built-in CapCut transitions, animations, effects, filters, fonts, masks and blend modes by name."""
    return catalog.search(category, query, limit, include_pro)


@mcp.tool(annotations=WRITES)
@friendly_errors
def build_draft(
    name: Annotated[str, Field(description="Draft (project) name as shown in CapCut")],
    spec: DraftSpec,
    overwrite: Annotated[bool, Field(description="Rebuild a draft this server made earlier; a backup is kept")] = False,
) -> dict[str, Any]:
    """Create a CapCut draft from a timeline spec, or rebuild one this server made earlier.

    Clips without a start are placed right after the previous clip on their track. Video
    tracks stack in list order (first = main track). The spec is saved with the draft, so
    get_draft_spec can return it for the next change.
    """
    return builder.build_draft(_drafts(), name, spec, overwrite)


@mcp.tool(annotations=READ_ONLY)
@friendly_errors
def get_draft_spec(name: str) -> dict[str, Any]:
    """Return the spec a draft was last built from, to modify and pass back to build_draft."""
    return builder.load_spec(_drafts(), name)


@mcp.tool(annotations=READ_ONLY)
@friendly_errors
def inspect_draft(name: str) -> dict[str, Any]:
    """Describe any draft: its tracks, clips with times, text, media files, and sticker/text-style ids."""
    return builder.inspect_draft(_drafts(), name)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False))
@friendly_errors
def edit_draft(
    name: Annotated[str, Field(description="Existing draft to edit, often one made in CapCut")],
    operations: Annotated[list[EditOperation], Field(min_length=1)],
    save_as: Annotated[
        Optional[str],
        Field(description="Write the result as a new draft and keep the original. Omit to edit in place (a backup is kept)."),
    ] = None,
) -> dict[str, Any]:
    """Edit an existing draft while keeping everything this server cannot rebuild: replace text,
    swap media files, or add new tracks above the existing ones. Existing clips cannot be moved here."""
    return builder.edit_draft(_drafts(), name, operations, save_as)


@mcp.tool(annotations=WRITES, structured_output=False)
@friendly_errors
def preview_draft(
    name: str,
    times: Annotated[
        Optional[list[float]],
        Field(description="Exact seconds to show, up to 24; omit to pick frames across the timeline"),
    ] = None,
    frames: Annotated[int, Field(ge=1, le=24, description="How many frames to pick when times is omitted")] = 12,
    video: Annotated[bool, Field(description="Also render a low-resolution MP4 with sound for the user to watch")] = False,
    video_height: Annotated[int, Field(ge=144, le=1080)] = 480,
    fps: Annotated[int, Field(ge=5, le=30, description="Frame rate of the preview video")] = 15,
) -> list[Any]:
    """Render approximate frames of a draft as one labeled image you can look at, and check for
    problems: black gaps, text running off screen, overlapping text and missing media files.

    Works on any readable draft. Layout, timing, transforms, keyframes and text styling follow the
    draft; CapCut-only effects, filters, transitions, animations, masks and stickers are listed
    rather than drawn. Files are saved under ~/.capcut-mcp/previews so the user can open them too.
    """
    summary, jpeg = preview.preview(_drafts(), name, times, frames, video, video_height, fps)
    return [summary, Image(data=jpeg, format="jpeg")]


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
