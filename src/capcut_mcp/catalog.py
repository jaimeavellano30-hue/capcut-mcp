"""Searchable catalog of CapCut built-in resources (effects, transitions, fonts, ...).

pyCapCut ships these as Python enums. Most member names are the Chinese names
CapCut uses internally; some are English. This module lets Claude search them
and resolves a name the way people type it.
"""

from __future__ import annotations

import difflib
from enum import Enum
from typing import Any

import pycapcut as cc

CATEGORIES: dict[str, tuple[type[Enum], ...]] = {
    "transition": (cc.TransitionType,),
    "filter": (cc.FilterType,),
    "font": (cc.FontType,),
    "video_intro": (cc.IntroType,),
    "video_outro": (cc.OutroType,),
    "video_combo": (cc.GroupAnimationType,),
    "text_intro": (cc.TextIntro,),
    "text_outro": (cc.TextOutro,),
    "text_loop": (cc.TextLoopAnim,),
    # Video effects come in two families; both work on clips and on effect tracks.
    "video_effect": (cc.VideoSceneEffectType, cc.VideoCharacterEffectType),
    "audio_effect": (cc.AudioSceneEffectType, cc.ToneEffectType),
    "mask": (cc.MaskType,),
    "blend_mode": (cc.MixModeType,),
}

CATEGORY_HELP = {
    "transition": "Transition from a video clip into the next clip on the same track",
    "filter": "Color filter, on a video clip or on a filter track",
    "font": "Text font",
    "video_intro": "Entrance animation for a video/image clip",
    "video_outro": "Exit animation for a video/image clip",
    "video_combo": "Combo animation that runs for the whole video/image clip",
    "text_intro": "Entrance animation for text",
    "text_outro": "Exit animation for text",
    "text_loop": "Looping animation for text",
    "video_effect": "Visual effect (scene or body/character effect), on a clip or an effect track",
    "audio_effect": "Audio effect: scene sound or voice tone",
    "mask": "Video mask shape",
    "blend_mode": "Blend mode for an overlay clip",
}

# English aliases for the categories that only have Chinese names.
ALIASES: dict[str, dict[str, str]] = {
    "mask": {
        "linear": "线性", "line": "线性", "mirror": "镜面", "circle": "圆形",
        "rectangle": "矩形", "rect": "矩形", "heart": "爱心", "star": "星形",
    },
    "blend_mode": {
        "multiply": "正片叠底", "color_dodge": "颜色减淡", "color_burn": "颜色加深",
        "linear_burn": "线性加深", "soft_light": "柔光", "hard_light": "强光",
        "screen": "滤色", "overlay": "叠加", "lighten": "变亮", "darken": "变暗",
    },
}


def _norm(text: str) -> str:
    return text.lower().replace(" ", "").replace("_", "").replace("-", "")


def _display_name(member: Enum) -> str:
    value = member.value
    for attr in ("name", "title"):
        shown = getattr(value, attr, None)
        if isinstance(shown, str) and shown.strip():
            return shown.strip()
    return member.name


def describe(member: Enum, category: str) -> dict[str, Any]:
    value = member.value
    info: dict[str, Any] = {"name": member.name}
    shown = _display_name(member)
    if shown != member.name:
        info["shown_in_capcut_as"] = shown
    if getattr(value, "is_vip", False):
        info["requires_capcut_pro"] = True
    params = getattr(value, "params", None)
    if params:
        info["params"] = [
            {"name": p.name, "default": round(_to_percent(p), 1)} for p in params
        ]
    duration = getattr(value, "duration", None) or getattr(value, "default_duration", None)
    if isinstance(duration, int) and duration > 0:
        info["default_duration_s"] = round(duration / 1_000_000, 3)
    aliases = [alias for alias, target in ALIASES.get(category, {}).items() if target == member.name]
    if aliases:
        info["aliases"] = aliases
    return info


def _to_percent(param: Any) -> float:
    """Express a parameter default on the 0-100 scale the spec uses."""
    span = param.max_value - param.min_value
    if span == 0:
        return 0.0
    return (param.default_value - param.min_value) / span * 100.0


def _members(category: str) -> list[Enum]:
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category '{category}'. Use one of: {', '.join(CATEGORIES)}")
    out: list[Enum] = []
    for enum_cls in CATEGORIES[category]:
        out.extend(enum_cls)
    return out


def search(category: str, query: str = "", limit: int = 40, include_pro: bool = True) -> dict[str, Any]:
    members = _members(category)
    if not include_pro:
        members = [m for m in members if not getattr(m.value, "is_vip", False)]
    q = _norm(query)
    if q:
        alias_targets = {t for a, t in ALIASES.get(category, {}).items() if q in _norm(a)}
        members = [
            m for m in members
            if q in _norm(m.name) or q in _norm(_display_name(m)) or m.name in alias_targets
        ]
    total = len(members)
    return {
        "category": category,
        "about": CATEGORY_HELP[category],
        "total_matches": total,
        "results": [describe(m, category) for m in members[: max(1, limit)]],
        "note": (
            "Use the 'name' value in a draft spec. Names are matched ignoring case, spaces and "
            "underscores. Some resources need a CapCut Pro subscription, and CapCut downloads "
            "effects on first open, so a few may show as 'failed to load' until it retries."
        ),
    }


def resolve(category: str, name: str) -> Enum:
    """Find a member by its enum name, its shown name or an alias."""
    alias = ALIASES.get(category, {}).get(name.strip().lower().replace(" ", "_"))
    if alias:
        name = alias
    wanted = _norm(name)
    members = _members(category)
    for member in members:
        if _norm(member.name) == wanted:
            return member
    for member in members:
        if _norm(_display_name(member)) == wanted:
            return member

    choices = {member.name: member for member in members}
    close = difflib.get_close_matches(name, list(choices), n=6, cutoff=0.4)
    contains = [n for n in choices if wanted and wanted in _norm(n)][:6]
    suggestions = list(dict.fromkeys(contains + close))[:8]
    hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
    raise ValueError(
        f"No {category} named '{name}'.{hint} Use search_catalog(category='{category}') to browse."
    )
