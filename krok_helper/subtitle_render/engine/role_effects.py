"""角色动效使用现有的逐字角色和打轴单元，图片只占排版空间。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import groupby

from ..domain.models import Style
from ..domain.effect_catalog import CELL_SINGING, CELL_TRANSITIONS, SPLIT_TRANSITIONS
from ..domain.role_effects import IMAGE_FIELDS, MOTION_FIELDS, MOTION_PHASES, WIPE_FIELDS, RoleEffects
from ..domain.timing import DecorationContext, LineAnimationOverride, TimingLine, TimingTrack, timing_line_start_ms
from .guide.semantics import render_line_with_guide_symbols
from .layout.page.plan import section_head_line_indices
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


def _needs_context(fx: Style | RoleEffects | LineAnimationOverride | None) -> bool:
    return bool(fx and fx.image_path and fx.image_scope not in ("run", "line"))

def _uses_context(style: Style) -> bool:
    return _needs_context(style) or any(_needs_context(s.role_effects) for s in style.custom_style_schemes.values())

def _last_role(line: TimingLine) -> str | None:
    if not line.is_blank:
        for char in reversed(render_line_with_guide_symbols(line).chars):
            if char.vector_glyph is None and char.text.strip():
                return char.role_label or line.singer_label or ""
    return None

def decoration_context_for_row(track: TimingTrack, style: Style, row: int) -> DecorationContext | None:
    """特效舞台只截取一行，在截取前读取原轨的段首和上一句末尾的角色。"""
    if not _uses_context(style):
        return None
    heads = section_head_line_indices(track, style, section_gap_ms=max(style.section_gap_ms, 0))
    previous = None
    for index in range(row - 1, -1, -1):
        previous = _last_role(track.lines[index])
        if previous is not None:
            break
    return DecorationContext(row in heads, previous)

def with_decoration_context(track: TimingTrack, style: Style) -> TimingTrack:
    """每条轨独立判断，保留单行试播传来的原轨上下文。"""
    if not track.lines or style.vertical or track.lines[0].decoration_context is not None:
        return track
    if not _uses_context(style) and not any(_needs_context(line.animation_override) for line in track.lines):
        return track
    heads = section_head_line_indices(track, style, section_gap_ms=max(style.section_gap_ms, 0))
    previous = None
    lines = []
    for index, line in enumerate(track.lines):
        lines.append(replace(line, decoration_context=DecorationContext(index in heads, previous)))
        if (last := _last_role(line)) is not None:
            previous = last
    return replace(track, lines=lines)

def _image_owner(line: TimingLine, style: Style, name: str | None) -> str | None:
    """角色自己设置的图按角色计数，全局图和逐行图在整行内各算一份。"""
    if line.animation_override and line.animation_override.image_path is not None:
        return None
    scheme = style.custom_style_schemes.get(name) if name else None
    return name if scheme and scheme.role_effects and scheme.role_effects.image_path else None

def role_runs(line: TimingLine, style: Style, *, include_inherited: bool = False, include_guides: bool = False,
              include_vertical_particles: bool = False):
    """导唱符只参与入退场，单独分段以保留正文的唱字时钟、图片和粒子。"""
    if style.vertical and not include_vertical_particles:
        return
    base = _resolved_cells(style, _FOLLOW)
    drip = style.sing_fx != "none" and "drip" in (style.sing_fx, *style.sing_fx_extra)
    if not include_inherited and not style.custom_style_schemes and base is _FOLLOW and not drip:
        return

    def key(index):
        char = line.chars[index]
        return (char.vector_glyph is not None, char.role_label)

    context = line.decoration_context
    head = context is None or context.section_head
    previous = context.previous_role if context else None
    first = True
    owners = set()
    for (guide, name), indices in groupby(range(len(line.chars)), key):
        if guide and not include_guides:
            continue
        visible = [i for i in indices if line.chars[i].text.strip()]
        if not visible:
            continue
        fx = effects_for_role(line, style, name) if name else base
        if style.vertical:
            # 竖排只为移到列外的粒子建立区间。保留原有的整列动画和导唱符处理。
            raised = fx.particle_settings and fx.particle_settings.fx_particle_above_text
            if guide or not (style.fx_particle_above_text or raised):
                continue
            fx = RoleEffects(particle=fx.particle, sing_fx_extra=fx.sing_fx_extra,
                             particle_settings=fx.particle_settings)
        if not guide:
            role = name or line.singer_label or ""
            scope = fx.image_scope
            if fx.image_path and scope != "run":
                if scope == "line":
                    owner = _image_owner(line, style, name)
                    show = owner not in owners
                    owners.add(owner)
                elif scope == "section":
                    show = head and first
                else:
                    show = role != previous or (scope == "section_change" and head and first)
                if not show:
                    fx = replace(fx, image_path="")
            previous, first = role, False
        if (not include_inherited and fx.entry == fx.exit == fx.sing == fx.particle == "inherit"
                and fx.karaoke_stroke_flash is None and fx.wipe_feather_px is None
                and not fx.wave_pct and not fx.wipe_shine_pct and not fx.image_path and not drip):
            continue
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


def singing_particle_style(style: Style, fx: RoleEffects | None, overrides: LineAnimationOverride | None) -> Style:
    """只替换唱字粒子。逐行明确指定时优先，旧工程未设参数沿用全局参数。"""
    if overrides is not None and overrides.sing_fx != 'inherit':
        primary, options = overrides.sing_fx, overrides
    elif fx is not None and fx.particle != 'inherit':
        primary, options = fx.particle, fx
    else:
        return style
    changes = dict(sing_fx=primary, sing_fx_extra=options.sing_fx_extra)
    if options.particle_settings is not None:
        return options.particle_settings.apply(style, **changes)
    return replace(style, **changes)


def role_particle_styles(line: TimingLine, style: Style) -> dict[int, Style]:
    """按已有角色区间建立正文覆盖。行级覆盖已并入行样式，导唱符沿用行样式。"""
    if line.animation_override and line.animation_override.sing_fx != 'inherit':
        return {}
    result = {}
    looks = {}
    for run in role_runs(line, style, include_vertical_particles=True):
        if run.effect.particle != 'inherit':
            key = run.effect, run.look.font_size_px
            if key not in looks:
                look = singing_particle_style(style, run.effect, None)
                looks[key] = replace(look, font_size_px=run.look.font_size_px)
            result.update(dict.fromkeys(range(run.first, run.last + 1), looks[key]))
    # 反向走字只调换时钟，角色的粒子设置仍属于原来的字。
    if line.wipe_reverse:
        return {len(line.chars) - 1 - index: look for index, look in result.items()}
    return result


@dataclass(frozen=True)
class RoleTransitionRun(RoleRun):
    """可见性与区间下标都按同一份唱字时钟排列。"""
    visible: tuple[bool, ...]


def role_transition_runs(item) -> tuple[RoleTransitionRun, ...]:
    """入退场粒子沿用文字动作的实际时长，按唱字时钟编号。"""
    from ..domain.timing import ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS

    line, style = item.render_line, item.layout_style
    if not style.custom_style_schemes:
        return ()
    runs = []
    for run in role_runs(line, style, include_guides=True):
        fx = run.effect
        # 非粒子动作和显式“关”也会接管所在角色，屏蔽该阶段的行级粒子。
        if not ((fx.entry != "inherit" and (fx.entry in ENTRY_PARTICLE_ANIMS or style.entry_anim in ENTRY_PARTICLE_ANIMS))
                or (fx.exit != "inherit" and (fx.exit in EXIT_PARTICLE_ANIMS or style.exit_anim in EXIT_PARTICLE_ANIMS))):
            continue
        first, last = run.first, run.last
        visible = tuple(not ch.text.isspace() for ch in line.chars[first:last + 1])
        if line.wipe_reverse:
            first, last = len(line.chars) - 1 - last, len(line.chars) - 1 - first
            visible = visible[::-1]
        effect = replace(fx, entry_duration_ms=role_duration_in_window(item, fx, "entry"),
                         exit_duration_ms=role_duration_in_window(item, fx, "exit"))
        runs.append(RoleTransitionRun(first, last, run.look, effect, visible))
    return tuple(runs)
