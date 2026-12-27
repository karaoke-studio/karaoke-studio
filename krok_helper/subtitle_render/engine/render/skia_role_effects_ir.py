"""把已排好的角色区间交给预览和导出，沿用同一组单元下标和唱词时钟。"""

from ..layout.line.skia_geometry import write_horizontal_pivots
from ...domain.effect_catalog import CELL_SINGING, CELL_TRANSITIONS
from ...domain.models import SCANLINE_GLOBAL_ROLE_KEY
from ...domain.role_effects import SING_PARAMETERS
from ..role_effects import effects_for_role, role_duration_in_window, role_runs
from ..style.style_semantics import style_for_role_in_layout


def _parameter(fx, look, key):
    value = getattr(fx, key)
    return getattr(look, key) if value is None else value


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


def write_role_effects(final, item, measured, *, split_phases=()):
    cells = final['cells']
    look = item.animation_style
    effects = []
    use_body = False
    _write_volume_motion(final, item, split_phases)
    chars = item.render_line.chars
    for run in role_runs(item.render_line, item.layout_style, include_inherited=bool(split_phases), include_guides=True):
        fx = run.effect
        guide = chars[run.first].vector_glyph is not None
        record = {'first': run.first, 'last': run.last, 'em': run.look.font_size_px}
        _write_motion(record, item, fx, split_phases, singing_run=None if guide else run)
        if any(record.get(phase, {}).get('scope') == 'line' for phase in ('entry', 'sing', 'exit')):
            use_body = True
        if guide:
            if 'entry' in record or 'exit' in record:
                effects.append(record)
            continue
        if any(key in record for key in ('entry', 'sing', 'exit')):
            effects.append(record)
    if effects:
        if not look.vertical and cells and 'layout_left' not in cells[0]:
            write_horizontal_pivots(cells, measured)
        final['role_effects'] = effects
        if use_body:
            body = [i for i, char in enumerate(item.render_line.chars)
                    if char.vector_glyph is None and char.text.strip()]
            if body:
                final['role_body_range'] = [body[0], body[-1]]
