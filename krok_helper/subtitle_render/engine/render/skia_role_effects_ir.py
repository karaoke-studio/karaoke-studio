"""把已排好的角色区间交给预览和导出，沿用同一组单元下标和唱词时钟。"""

from ..fx.particles import particle_paint_spec, particle_solid_color, particle_speed_factor
from ..layout.line.skia_geometry import write_horizontal_pivots
from ...domain.effect_catalog import CELL_SINGING, CELL_TRANSITIONS
from ...domain.models import SCANLINE_GLOBAL_ROLE_KEY, scanline_px_for_output
from ...domain.role_effects import SING_PARAMETERS
from ..role_effects import effects_for_role, role_duration_in_window, role_runs, singing_particle_style
from ..style.style_semantics import style_for_role_in_layout


def _icon_rect(run, cells, groups):
    size = run.image_size
    gap = run.image_gap
    part = cells[run.first:run.last + 1]
    left = min(c['wipe_left'] for c in part)
    right = max(c['wipe_right'] for c in part)
    top = min(c['baseline_y'] + c['metrics']['ink'][1] for c in part)
    bottom = max(c['baseline_y'] + c['metrics']['ink'][3] for c in part)
    if run.effect.image_position == 'above':
        for group in groups:
            if run.first <= group['style_cell'] <= run.last:
                for unit in group['units']:
                    top = min(top, unit['baseline_y'] + unit['metrics']['ink'][1])
        x, y = (left + right - size) / 2, top - gap - size
    else:
        before = run.effect.image_position == 'before'
        x = left - gap - size if before != run.look.right_to_left else right + gap
        y = (top + bottom - size) / 2
    return [x, y, x + size, y + size]


def _drop(look, run, overrides):
    # 液滴的根部跟随字形轮廓，其余粒子由 plan_line_bursts 统一编排。
    style = singing_particle_style(look, run.effect, overrides)
    if style.sing_fx == 'none' or 'drip' not in (style.sing_fx, *style.sing_fx_extra):
        return None
    size = style.fx_particle_size_em * run.look.font_size_px
    color = particle_solid_color(style, run.look)
    paint = particle_paint_spec(style, run.look, size, include_strokes=False)
    drop = {
        'size': style.fx_particle_size_em, 'count': style.fx_particle_count,
        'speed': particle_speed_factor(style.fx_particle_speed_pct), 'color': color,
    }
    if style.fx_particle_color_mode == 'color':
        drop['color2'] = style.fx_particle_color2
    if paint:
        drop['fill'] = paint['fill']
    if style.fx_particle_life_mode in ('fixed', 'range'):
        lo = style.fx_particle_life_min_ms
        hi = lo if style.fx_particle_life_mode == 'fixed' else style.fx_particle_life_max_ms
        drop['life_ms'] = sorted((lo, hi))
    return drop


def _parameter(fx, look, key):
    value = getattr(fx, key)
    return getattr(look, key) if value is None else value


def _role_ink(fx, look, height):
    """正文与整组注音使用同一份角色走字设置。未覆盖的项仍由行提供。"""
    ink = {}
    if fx.sing != 'inherit':
        ink['no_wipe'] = fx.sing == 'no_wipe'
    if fx.wipe_feather_px is not None:
        ink['feather_px'] = scanline_px_for_output(fx.wipe_feather_px, height)
    if fx.karaoke_stroke_flash is not None:
        ink['flash_pct'] = _parameter(fx, look, 'stroke_flash_strength_pct') if fx.karaoke_stroke_flash else 0
        if ink['flash_pct']:
            ink['flash_color'] = _parameter(fx, look, 'stroke_flash_color')
    return ink


def _write_motion(record, item, fx, split_phases, *, singing_run=None):
    look = item.animation_style
    for phase in ('entry', 'sing', 'exit'):
        if phase == 'sing' and singing_run is None:
            continue
        effect = getattr(fx, phase)
        if effect == 'inherit':
            if phase not in split_phases:
                continue
            effect = getattr(look, f'{phase}_anim')
            scope, strength = 'line', 1.0
        elif effect in CELL_TRANSITIONS or effect in CELL_SINGING:
            scope = getattr(fx, f'{phase}_scope')
            strength = getattr(fx, f'{phase}_strength_pct') / 100
        else:
            scope, strength = 'cell', 1.0
        motion = {'effect': effect, 'scope': scope, 'strength': strength}
        if phase == 'sing':
            for name in SING_PARAMETERS.get(effect, ()):
                motion[name] = _parameter(fx, look, name)
            if fx.run_accent_pct and scope == 'cell' and effect in CELL_SINGING and singing_run.last > singing_run.first:
                motion['run_accent'] = fx.run_accent_pct / 100
        else:
            motion['duration_ms'] = role_duration_in_window(item, fx, phase)
        record[phase] = motion


def _write_volume_motion(final, item, split_phases):
    # 自动分色由原生端直接复用实际取色单元。手动指定的角色也可以不出现在本行正文里。
    style = item.layout_style
    mode = style.volume_appearance_mode
    if 'volume_signal_anchor' not in final or mode == 'auto':
        return
    name = (style.volume_role_name or '').strip() if mode == 'role' else ''
    if name == SCANLINE_GLOBAL_ROLE_KEY:
        name = ''
    if name and name not in style.custom_style_schemes:
        return  # 悬空的外观引用按自动分色处理。
    fx = effects_for_role(item.render_line, style, name)
    record = {}
    _write_motion(record, item, fx, split_phases)
    if not record:
        return
    # 音量柱只取角色参数，时间沿用自己的倒数设置。
    record['role'] = name
    record['em'] = style_for_role_in_layout(style, name).font_size_px if name else style.font_size_px
    final['volume_role_effects'] = record


def write_role_effects(final, item, measured, *, split_phases=(), height=1080):
    cells = final['cells']
    look = item.animation_style
    groups = final.get('ruby_groups', ())
    effects = []
    use_body = False
    _write_volume_motion(final, item, split_phases)
    chars = item.render_line.chars
    for run in role_runs(item.render_line, item.layout_style, include_inherited=bool(split_phases), include_guides=True):
        fx = run.effect
        guide = chars[run.first].vector_glyph is not None
        if not guide and (ink := _role_ink(fx, look, height)):
            for i in range(run.first, run.last + 1):
                cells[i]['role_ink'] = ink
        record = {'first': run.first, 'last': run.last, 'em': run.look.font_size_px}
        _write_motion(record, item, fx, split_phases, singing_run=None if guide else run)
        if any(record.get(phase, {}).get('scope') == 'line' for phase in ('entry', 'sing', 'exit')):
            use_body = True
        if guide:
            if 'entry' in record or 'exit' in record:
                effects.append(record)
            continue
        if fx.wave_pct:
            record['wave'] = fx.wave_pct / 100
        if fx.wipe_shine_pct:
            record['shine'] = fx.wipe_shine_pct / 100
        if drop := _drop(look, run, item.line.animation_override):
            record['drip'] = drop
            record['follow_color'] = True
        if fx.image_path:
            record['image'] = fx.image_path
            record['image_motion'] = fx.image_motion
            record['image_strength'] = fx.image_strength_pct / 100
            record['icon_box'] = _icon_rect(run, cells, groups)
        if any(key in record for key in ('entry', 'sing', 'exit', 'wave', 'shine', 'drip', 'image')):
            effects.append(record)
    for group in groups:
        if ink := cells[group['style_cell']].get('role_ink'):
            group['role_ink'] = ink
    if effects:
        if not look.vertical and cells and 'layout_left' not in cells[0]:
            write_horizontal_pivots(cells, measured)
        final['role_effects'] = effects
        if use_body:
            body = [i for i, char in enumerate(item.render_line.chars)
                    if char.vector_glyph is None and char.text.strip()]
            if body:
                final['role_body_range'] = [body[0], body[-1]]
