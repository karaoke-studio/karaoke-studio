"""角色动效使用现有的逐字角色和打轴单元，图片只占排版空间。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

from ..domain.models import Style
from ..domain.effect_catalog import CELL_SINGING, CELL_TRANSITIONS, SPLIT_TRANSITIONS
from ..domain.role_effects import IMAGE_FIELDS, MOTION_FIELDS, MOTION_PHASES, WIPE_FIELDS, RoleEffects
from ..domain.timing import LineAnimationOverride, TimingLine, timing_line_start_ms
from .style.style_semantics import style_for_role_in_layout


@dataclass(frozen=True)
class RoleRun:
    first: int
    last: int
    look: Style
    effect: RoleEffects

    @property
    def image_size(self) -> float:
        return self.look.font_size_px * self.effect.image_size_pct / 100

    @property
    def image_gap(self) -> float:
        return self.look.font_size_px * 0.18


def role_effects_for_line(fx: RoleEffects, overrides: LineAnimationOverride | None) -> RoleEffects:
    """被逐行设置接管的项改用行样式，保留角色的其他项。"""
    if not overrides:
        return fx
    changes = {
        phase: "inherit" for phase, selector in MOTION_PHASES.items()
        if getattr(overrides, selector) != "inherit"
    }
    if overrides.karaoke_stroke_flash is not None:
        changes.update(karaoke_stroke_flash=None, stroke_flash_strength_pct=None, stroke_flash_color=None)
    if overrides.sing_fx != "inherit":
        changes.update(particle="inherit", sing_fx_extra=(), particle_settings=None)
    for name in WIPE_FIELDS:
        if getattr(overrides, name) is not None:
            changes[name] = None
    if overrides.image_path is not None:
        changes["image_path"] = None
    return replace(fx, **changes) if changes else fx


def _resolved_cells(style: Style, fx: RoleEffects) -> RoleEffects:
    """行样式已合入逐行覆盖。旧整行动画仍由整行绘制，逐字动画在这里展开。"""
    changes = {}
    for phase, selector in MOTION_PHASES.items():
        effect = getattr(style, selector)
        choices = CELL_SINGING if phase == "sing" else CELL_TRANSITIONS
        if getattr(fx, phase) == "inherit" and effect in choices:
            changes[phase] = effect
            changes.update({key: getattr(style, key) for key in MOTION_FIELDS[phase]})
            if phase in ("entry", "exit"):
                changes[f"{phase}_duration_ms"] = None
    for name in WIPE_FIELDS:
        if getattr(fx, name) is None and getattr(style, name):
            changes[name] = getattr(style, name)
    if fx.image_path is None and style.image_path:
        changes.update({key: getattr(style, key) for key in IMAGE_FIELDS})
    return replace(fx, **changes) if changes else fx


_FOLLOW = RoleEffects()


def effects_for_role(line: TimingLine, style: Style, name: str | None) -> RoleEffects:
    scheme = style.custom_style_schemes.get(name) if name else None
    if scheme and scheme.role_effects is not None:
        return _resolved_cells(style, role_effects_for_line(scheme.role_effects, line.animation_override))
    return _resolved_cells(style, _FOLLOW)


def role_runs(line: TimingLine, style: Style, *, include_inherited: bool = False, include_guides: bool = False):
    """导唱符只参与入退场，单独分段以保留正文的唱字时钟、图片和粒子。"""
    if style.vertical:
        return
    base = _resolved_cells(style, _FOLLOW)
    drip = style.sing_fx != "none" and "drip" in (style.sing_fx, *style.sing_fx_extra)
    if not include_inherited and not style.custom_style_schemes and base is _FOLLOW and not drip:
        return

    def key(index):
        char = line.chars[index]
        return (char.vector_glyph is not None, char.role_label)

    for (guide, name), indices in groupby(range(len(line.chars)), key):
        if guide and not include_guides:
            continue
        fx = effects_for_role(line, style, name) if name else base
        if (not include_inherited and fx.entry == fx.exit == fx.sing == fx.particle == "inherit"
                and fx.karaoke_stroke_flash is None and fx.wipe_feather_px is None
                and not fx.wave_pct and not fx.wipe_shine_pct and not fx.image_path and not drip):
            continue
        visible = [i for i in indices if line.chars[i].text.strip()]
        if visible:
            look = style_for_role_in_layout(style, name) if name else style
            yield RoleRun(visible[0], visible[-1], look, fx)


def role_duration_ms(style: Style, fx: RoleEffects, phase: str) -> int:
    """显式时长只随该角色选定的动作生效。"""
    effect = getattr(fx, phase)
    if effect == "none":
        return 0
    if effect in CELL_TRANSITIONS and not getattr(fx, f"{phase}_strength_pct"):
        return 0
    override = getattr(fx, f"{phase}_duration_ms")
    if effect != "inherit" and override is not None:
        return max(0, int(override))
    return max(0, int(style.entry_lead_ms if phase == "entry" else style.exit_fade_ms))


def role_duration_in_window(item, fx: RoleEffects, phase: str) -> int:
    """角色文字和装饰粒子共用同一时长，不挤占打轴区间。"""
    duration = role_duration_ms(item.animation_style, fx, phase)
    if phase == "entry" and item.display_start_ms is not None:
        return min(duration, max(0, timing_line_start_ms(item.line) - item.display_start_ms))
    if phase == "exit":
        if item.displace_exit_ms is not None:
            return min(duration, max(0, item.displace_exit_ms))
        if item.display_end_ms is not None and item.line.end_ms is not None:
            return min(duration, max(0, item.display_end_ms - item.line.end_ms))
    return duration


def split_transition(line: TimingLine, style: Style, phase: str) -> bool:
    field = MOTION_PHASES[phase]
    if style.vertical or not style.custom_style_schemes or getattr(style, field) not in SPLIT_TRANSITIONS:
        return False
    if line.animation_override and getattr(line.animation_override, field) != "inherit":
        return False
    for name in {c.role_label for c in line.chars if c.role_label and c.text.strip()}:
        scheme = style.custom_style_schemes.get(name)
        if scheme and scheme.role_effects and getattr(scheme.role_effects, phase) != "inherit":
            return True
    return False


def reserve_role_images(line, style, geometry):
    """给横排行内的前后图片留位，保留字形墨迹和走字权重。"""
    padding = {}
    if style.vertical:
        return padding
    for run in role_runs(line, style):
        effect = run.effect
        if not effect.image_path or effect.image_position == 'above':
            continue
        before = effect.image_position == 'before'
        index = run.first if before else run.last
        size = round(run.image_size + run.image_gap)
        left = size if before != style.right_to_left else 0
        width, offset = geometry[index]
        geometry[index] = width + size, offset + left
        padding[index] = (left, size - left)
    return padding
