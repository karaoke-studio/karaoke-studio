"""角色在入场、唱字和退场时单独使用的动效。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .timing import SING_FX_KINDS, ParticleSettings, extra_singing_particles
from .effect_catalog import ROLE_ENTRY_OPTIONS, ROLE_EXIT_OPTIONS, ROLE_SING_OPTIONS


@dataclass(frozen=True)
class RoleEffects:
    """各项独立设置，inherit 表示跟随，none 表示关闭。逐行指定的同一项优先。"""

    entry: str = "inherit"
    exit: str = "inherit"
    sing: str = "inherit"
    particle: str = "inherit"
    sing_fx_extra: tuple[str, ...] = ()
    particle_settings: ParticleSettings | None = None
    entry_scope: str = "cell"
    entry_strength_pct: int = 100
    sing_scope: str = "cell"
    sing_strength_pct: int = 100
    run_accent_pct: int = 0
    exit_scope: str = "cell"
    exit_strength_pct: int = 100
    wave_pct: int | None = None
    wipe_shine_pct: int | None = None
    image_path: str | None = None
    image_motion: str = "float"
    image_position: str = "before"
    image_size_pct: int = 85
    image_strength_pct: int = 100
    image_scope: str = "run"
    # None 跟随所在行实际生效的值；显式 0 允许关闭本角色的效果。
    entry_duration_ms: int | None = None
    exit_duration_ms: int | None = None
    zoom_pulse_curve_level: int | None = None
    zoom_pulse_peak_pct: int | None = None
    pudding_strength_pct: int | None = None
    pudding_speed_pct: int | None = None
    wipe_feather_px: int | None = None
    karaoke_stroke_flash: bool | None = None
    stroke_flash_strength_pct: int | None = None
    stroke_flash_color: str | None = None


MOTION_PHASES = {"entry": "entry_anim", "sing": "karaoke_anim", "exit": "exit_anim"}
IMAGE_FIELDS = ("image_path", "image_motion", "image_position", "image_size_pct", "image_strength_pct", "image_scope")
MOTION_FIELDS = {
    phase: (f"{phase}_scope", f"{phase}_strength_pct") + (("run_accent_pct",) if phase == "sing" else ())
    for phase in MOTION_PHASES
}
WIPE_FIELDS = ("wave_pct", "wipe_shine_pct")
CELL_FIELDS = (*IMAGE_FIELDS, *WIPE_FIELDS, *(name for names in MOTION_FIELDS.values() for name in names))

# 控件切换与舞台单项预览共用分组。动作参数不应带走闪光或粒子的独立选择。
SING_PARAMETERS = {
    "zoom_pulse": ("zoom_pulse_peak_pct", "zoom_pulse_curve_level"),
    "pudding_sing": ("pudding_strength_pct", "pudding_speed_pct"),
}
ROLE_GROUP_FIELDS = {
    "entry": ("entry", *MOTION_FIELDS["entry"], "entry_duration_ms"),
    "exit": ("exit", *MOTION_FIELDS["exit"], "exit_duration_ms"),
    "sing": ("sing", *MOTION_FIELDS["sing"], *(k for names in SING_PARAMETERS.values() for k in names)),
    "particle": ("particle", "sing_fx_extra", "particle_settings"),
    "flash": ("karaoke_stroke_flash", "stroke_flash_color", "stroke_flash_strength_pct"),
    "image": IMAGE_FIELDS,
}


def role_effects_for_solo(fx: RoleEffects, phase: str) -> RoleEffects:
    fields = ROLE_GROUP_FIELDS.get(phase, ())
    if phase == "sing":
        fields += (*ROLE_GROUP_FIELDS["particle"], *ROLE_GROUP_FIELDS["flash"], *WIPE_FIELDS, "wipe_feather_px")
    return RoleEffects(**{key: getattr(fx, key) for key in fields})



def line_cell_changes(override) -> dict:
    """每项随它的效果一起继承。显式零值和空图片路径表示关闭。"""
    fields = []
    for phase, selector in MOTION_PHASES.items():
        if getattr(override, selector) != "inherit":
            fields.extend(MOTION_FIELDS[phase])
    fields.extend(name for name in WIPE_FIELDS if getattr(override, name) is not None)
    if override.image_path is not None:
        fields.extend(IMAGE_FIELDS)
    return {name: getattr(override, name) for name in fields}


_SCOPES = ("cell", "run", "line")
_CELL_CHOICES = {
    **{f"{phase}_scope": _SCOPES for phase in MOTION_PHASES},
    "image_motion": ("float", "pop", "swing"),
    "image_position": ("before", "after", "above"),
    "image_scope": ("run", "line", "section", "change", "section_change"),
}


def cell_values(payload: dict) -> dict:
    """全局、逐行和角色共用同一套可选值和百分比范围。"""
    values = {}
    for name in CELL_FIELDS:
        value = payload.get(name)
        if value is None or isinstance(value, bool):
            continue
        if name == "image_path":
            if isinstance(value, str) and "\0" not in value:
                values[name] = value.strip()
        elif name in _CELL_CHOICES:
            if value in _CELL_CHOICES[name]:
                values[name] = value
        else:
            try:
                percent = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            values[name] = max(10 if name == "image_size_pct" else 0, min(200, percent))
    return values


_CHOICES = {
    "entry": ("inherit", "none", *(key for _, key in ROLE_ENTRY_OPTIONS)),
    "exit": ("inherit", "none", *(key for _, key in ROLE_EXIT_OPTIONS)),
    "sing": ("inherit", "none", *(key for _, key in ROLE_SING_OPTIONS)),
    "particle": ("inherit", *SING_FX_KINDS),
}


_ROLE_RANGES = {
    "entry_duration_ms": (0, 10000), "exit_duration_ms": (0, 10000),
    "zoom_pulse_curve_level": (0, 5), "zoom_pulse_peak_pct": (100, 200),
    "pudding_strength_pct": (0, 400), "pudding_speed_pct": (25, 400),
    "wipe_feather_px": (0, 120), "stroke_flash_strength_pct": (0, 100),
}


def role_effects_from_dict(payload: object) -> RoleEffects | None:
    if not isinstance(payload, dict):
        return None
    values = cell_values(payload)
    for field, (low, high) in _ROLE_RANGES.items():
        value = payload.get(field)
        if value is None or isinstance(value, bool):
            continue
        try:
            values[field] = max(low, min(high, int(value)))
        except (ValueError, TypeError, OverflowError):
            continue
    if isinstance(payload.get("karaoke_stroke_flash"), bool):
        values["karaoke_stroke_flash"] = payload["karaoke_stroke_flash"]
    flash_color = payload.get("stroke_flash_color")
    if isinstance(flash_color, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", flash_color):
        values["stroke_flash_color"] = flash_color
    for name, options in _CHOICES.items():
        if payload.get(name) in options:
            values[name] = payload[name]
    particle = values.get("particle", "inherit")
    values["sing_fx_extra"] = extra_singing_particles(payload.get("sing_fx_extra"), particle)
    values["particle_settings"] = ParticleSettings.from_dict(payload.get("particle_settings"))
    return RoleEffects(**values)
