"""Canonical metrics -> existing semantic plan -> final Skia IR.

Font discovery and process IPC are injected configuration capabilities. No Qt
measurement or rendering is used here, and frame draws never call this module.
"""
from dataclasses import replace
from hashlib import sha256

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.gradient_path import rgba
from krok_helper.subtitle_render.domain.models import clamp_pudding_speed_pct, clamp_pudding_strength_pct, style_for_track
from krok_helper.subtitle_render.domain.timing import (
    CHARACTER_MOTION_ANIMS, VISUAL_DIRECTION_DEFAULTS, VISUAL_EXIT_LABELS,
    active_post_filters, post_filters_to_payload, visual_direction_field,
)
from krok_helper.subtitle_render.engine.layout.layout_context import layout_pass
from krok_helper.subtitle_render.engine.layout.display.section_edges import section_edge_context
from krok_helper.subtitle_render.engine.layout.line.style import style_for_line
from krok_helper.subtitle_render.engine.layout.line.skia_geometry import positioned_cells, write_horizontal_pivots
from krok_helper.subtitle_render.engine.layout.line.skia_vertical import (
    use_vertical_line_styles, validate_vertical_source, validate_vertical_style, vertical_cells,
    vertical_japanese_glyphs, vertical_solid_schema, vertical_text_cells)
from krok_helper.subtitle_render.engine.layout.plan.skia_plan import prepare_skia_layout
from krok_helper.subtitle_render.engine.style.style_semantics import (
    effective_karaoke_colors, style_for_role_in_layout, uses_authored_decoration,
)
from krok_helper.subtitle_render.engine.text.skia_batch import font_snapshot
from .render_ir import build_render_ir
from .skia_ruby_ir import prepared_ruby_layout
from .skia_ruby_paint_ir import ruby_decoration_kinds
from .skia_vertical_ruby_ir import vertical_ruby_layout
from krok_helper.subtitle_render.engine.guide.skia_vector import (
    compose_vector_guides, project_vector_guide_roles, validate_vector_guides,
)
from krok_helper.subtitle_render.engine.guide.skia_bitmap import (
    declare_bitmap_guides, has_bitmap_guides, is_undecorated_bitmap_line, uses_inline_bitmap_guides,
    validate_bitmap_guides,
)
from krok_helper.subtitle_render.engine.guide.semantics import guide_symbol_is_bitmap
from .skia_lower_ir import lower_sources
from ..text.font_slots import write_font_embolden
from ..role_effects import split_transition
from .skia_role_effects_ir import write_role_effects
from .skia_line_band_ir import write_line_band
from .skia_line_animation_ir import (
    declare_line_animations, is_noise_animation, ordinary_line_animation, project_vertical_line_animations,
    write_line_animation_schemas,
)
from .skia_singing_ir import reverse_singing_glow, vertical_singing_lines, write_utopia_pivots
from .skia_scanline_ir import (
    declare_vertical_scanline_viewport, reverse_singing_scale, scanline_features,
    suppress_inactive_scanline_bands, transformed_cell_band, write_scanline_schema,
)
from .skia_outline_ir import declare_outline_layers, outline_layout_style, uses_outline_blur, write_phase_outlines
from .skia_title_ir import build_title_sources, position_title_row, title_row_baselines, title_row_boxes
from .skia_particle_ir import (
    ENERGY_TRANSITIONS, FALLING_PARTICLES, PARTICLE_TRANSITIONS,
    RUBY_PARTICLE_ENTRIES, RUBY_PARTICLE_EXITS, RUBY_PAIRED_PARTICLES, RUBY_SYMBOL_ENTRIES,
    petal_entry_with_flame, petal_entry_with_scanline, petal_scanline_with_note_exit,
    vertical_singing_particle_modes, write_particle_anchors)
from .skia_gradient_ir import write_body_gradient_bounds
from .skia_direction_ir import validate_reverse_source, project_reverse_wipe
from krok_helper.subtitle_render.engine.ruby.skia_overlap import line_endpoints
from krok_helper.subtitle_render.engine.ruby.timing import is_utopia_group_marker


# horizontal_rtl_cell_schema=1: multi-codepoint cells whose whole-cell RTL
# placement is GPU-validated under cell_glyph_schema=1. Mirrors native
# skia_ir_projection exactly. Covers Latin (incl. Extended-A/B/Additional,
# double diacritics), soft hyphen, ZWNJ/ZWJ/CGJ/VS16, general punctuation,
# CJK (incl. Extension A, compatibility and supplementary ideographs),
# Hangul syllables, fullwidth/halfwidth forms and unpointed Hebrew/Arabic
# letters (nominal glyphs, as the GPU draws them). Hebrew points, Arabic
# harakat, emoji, other variation selectors and other scripts stay rejected:
# their mark positioning or colour glyphs differ from the GPU.
_RTL_CELL_RANGES = ((0x20, 0x7e), (0xa0, 0x24f), (0x300, 0x36f), (0x5d0, 0x5ea), (0x621, 0x64a),
                    (0x1e00, 0x1eff), (0x200c, 0x200d), (0x2010, 0x2027), (0x2030, 0x205e), (0x3400, 0x4dbf),
                    (0x4e00, 0x9fff), (0xac00, 0xd7a3), (0xf900, 0xfaff), (0xfe0f, 0xfe0f), (0xff01, 0xffee),
                    (0x20000, 0x323af))


# horizontal_rtl_kana_schema=1: kana, iteration marks and Japanese punctuation
# drawn from nominal glyphs. Combining U+3099/U+309A follow kana_mark_schema=1
# (isolated, repeated and non-kana-base marks also match the GPU).
_RTL_KANA_RANGES = ((0x3000, 0x3029), (0x3030, 0x303f), (0x3041, 0x3096), (0x309b, 0x309f),
                    (0x30a0, 0x30ff))


def _in(ranges, c):
    return any(low <= ord(c) <= high for low, high in ranges)


def _validated_rtl_cell(text):
    return all(c in '\u3099\u309a' or _in(_RTL_CELL_RANGES, c) or _in(_RTL_KANA_RANGES, c) for c in text)


def _rtl_kana_cell(text):
    return len(text) > 1 and any(_in(_RTL_KANA_RANGES, c) or c in '\u3099\u309a' for c in text)


def _validate_style(style):
    if style.layout_semantics not in {'legacy', 'n3_1074'}:
        raise ValueError(SourceMessage('Skia 当前规范布局不支持此语义'))
    if style.vertical:
        validate_vertical_style(style)
    if type(style.right_to_left) is not bool:
        raise ValueError(SourceMessage('Skia 右至左单元排列标记必须是布尔值'))
    if style.dual_line_layout:
        if style.line_horizontal_layout == 'asymmetric' and style.smart_horizontal not in {'none','center_position','equal_margins'}:
            raise ValueError(SourceMessage('Skia 智能水平布局模式无效'))
        if len(style.line_alignments) > 32:
            raise ValueError(SourceMessage('Skia 当前最多支持 32 行网格'))


def _inline_role_labels(item):
    return {cell.role_label for cell in item.render_line.chars
            if cell.role_label in item.layout_style.custom_style_schemes}


def _uses_role_decoration(item, kind):
    look = item.layout_style
    labels = _inline_role_labels(item)
    return bool(labels) and (uses_authored_decoration(look, kind) or any(
        uses_authored_decoration(style_for_role_in_layout(look, label), kind) for label in labels
    ))


def _composes_character_fade(source, item, *, entering=True, other_animations=()):
    look = item.layout_style
    phase, opposite = ('entry', 'exit') if entering else ('exit', 'entry')
    return (source.get(f'{phase}_anim') == 'char_fade'
            and source.get(f'{opposite}_anim') in ('none', *other_animations)
            and source.get('karaoke_anim') in {'none', 'utopia'} and not source.get('zoom_pulse')
            and not item.line.wipe_reverse
            and not (look.vertical or look.right_to_left or look.lower_ruby_enabled)
            and not (source.get('scanline') or source.get('stroke_flash') or source.get('fx_bursts')
                     or uses_authored_decoration(look, 'shadow'))
            and all(char.role_label is None and char.vector_glyph is None for char in item.render_line.chars))


def _validate_stroke_flash(plan, lines, ruby):
    composed = False
    for index, item in enumerate(plan.lines):
        line = lines[item.track_index]
        if not line.get('stroke_flash'):
            continue
        look = item.layout_style
        readings = ruby.lines[index].rubies if ruby is not None else ()
        composed = (composed or bool(readings) or uses_authored_decoration(look, 'glow')
                    or line.get('karaoke_anim') != 'none' or line.get('scanline'))
    return composed


def _validate_noise_transition(plan, lines, ruby):
    composed = False
    for index, item in enumerate(plan.lines):
        line = lines[item.track_index]
        entry, exit_ = line.get('entry_anim'), line.get('exit_anim')
        if 'noise' not in (entry, exit_):
            continue
        look = item.layout_style
        readings = ruby.lines[index].rubies if ruby is not None else ()
        lower_reading = any(group.target.lower for group in readings)
        composed = (composed or bool(readings) or line.get('karaoke_anim') == 'utopia'
                    or uses_authored_decoration(look, 'glow'))
    return composed


_HALO_TRANSFORMS = {'stretch_in', 'stretch_out', 'glow_in', 'glow_out'}
_GEOMETRY_TRANSFORMS = {'tracking_in', 'wave_in', 'scatter_out', 'converge_out', 'random_zoom'} | _HALO_TRANSFORMS | PARTICLE_TRANSITIONS.keys()
_TRANSFORMS = {'char_drip', 'spin_flip'} | _GEOMETRY_TRANSFORMS


def _character_transforms(ir, plan, measured, character_warp_lines, composed_geometry_lines, particle_band_tracks) -> int:
    """Write canonical cell and glyph pivots and return the required version."""
    version = 3
    translucent_outlines = False
    energy_outlines = False
    outlined_geometry = False
    whole_cell_transform = False
    directional_transform = False
    styled_cell_transform = False
    for index, item in enumerate(plan.lines):
        source = ir['track']['lines'][item.track_index]
        animations = {source.get('entry_anim'), source.get('exit_anim')}
        if not animations & _TRANSFORMS:
            continue
        geometry = bool(animations & _GEOMETRY_TRANSFORMS)
        if animations & PARTICLE_TRANSITIONS.keys():
            version = max(version, 7 if animations & (PARTICLE_TRANSITIONS.keys() - FALLING_PARTICLES) else 6)
            if animations & ENERGY_TRANSITIONS:
                version = 8
        elif geometry:
            version = max(version, 5 if animations & _HALO_TRANSFORMS else 4)
        line, look = item.line, item.layout_style
        chars = item.render_line.chars
        final = ir['skia_layout']['lines'][index]
        readings = final.get('ruby_groups', ())
        classic_pair = animations <= {'char_drip', 'spin_flip', 'none'}
        whole_cell = source.get('karaoke_anim') == 'no_wipe' and not readings and classic_pair
        simple = (not readings and source.get('karaoke_anim') == 'none'
                  and not (any(source.get(flag) for flag in ('scanline', 'zoom_pulse', 'stroke_flash', 'fx_bursts'))
                           or any(uses_authored_decoration(look, kind) for kind in ('glow', 'shadow'))))
        reversed_flow = look.right_to_left or line.wipe_reverse
        styled_cells = any(c.role_label is not None or c.vector_glyph is not None for c in chars)
        directional = (simple and classic_pair and reversed_flow and not styled_cells and not look.stroke_width_px
                       and not (look.stroke2_enabled and look.stroke2_width_px))
        styled = (simple and styled_cells and not reversed_flow
                  and ordinary_line_animation(source, extra_modes=('char_drip', 'spin_flip')))
        entry = source.get('entry_anim') in _TRANSFORMS and source['entry_duration_ms'] > 0
        exit_ = source.get('exit_anim') in _TRANSFORMS and source['exit_duration_ms'] > 0
        if not (entry or exit_):
            continue
        whole_cell_transform |= whole_cell
        directional_transform |= directional
        styled_cell_transform |= styled
        outlined = look.stroke_width_px > 0 or (look.stroke2_enabled and look.stroke2_width_px > 0)
        if geometry and outlined and index not in composed_geometry_lines:
            if not readings and animations & ENERGY_TRANSITIONS and animations <= ENERGY_TRANSITIONS | {'none'}:
                energy_outlines = True
            elif not readings and 'glow_out' not in animations:
                # Outline paths take the same per-cell transform as the body; the glow-out
                # halo of an outline still differs from the existing GPU.
                outlined_geometry = True
        if not geometry and not readings and (look.stroke_width_px > 0 or look.stroke2_enabled):
            colors = effective_karaoke_colors(look)
            layers = ['text']
            if look.stroke_width_px > 0:
                layers.append('stroke')
            if look.stroke2_enabled and look.stroke2_width_px > 0:
                layers.append('stroke2')
            if len(layers) > 1:
                translucent_outlines |= any(rgba(getattr(state, layer).color)[3] < 255
                                            for state in (colors.before, colors.after) for layer in layers)
        cells, metrics = final['cells'], measured.lines[item.track_index]
        write_horizontal_pivots(cells, metrics)
    if translucent_outlines:
        ir['required_features'].append('p07_translucent_character_outline')
    if energy_outlines:
        ir['required_features'].append('p07_energy_transition_outlines')
    if outlined_geometry:
        ir['required_features'].append('p07_outlined_character_geometry')
    if whole_cell_transform:
        ir['required_features'].append('p07_no_wipe_character_transform')
    if directional_transform:
        ir['required_features'].append('p07_directional_character_transform')
    if styled_cell_transform:
        ir['required_features'].append('p07_character_transform_cells')
    return version


def build_skia_render_ir(track, style, *, measure, resolve_font, extra_tracks=None, audio_visualizer=None, **kwargs):
    """``audio_visualizer`` 是 :meth:`VisualizerScene.to_ir` 的结果，附在场景上，画在字幕之下。"""
    if audio_visualizer is not None and not isinstance(audio_visualizer, dict):
        raise ValueError(SourceMessage('Skia 音频可视化描述无效'))
    ir = _build_skia_render_ir(track, style, measure=measure, resolve_font=resolve_font,
                               extra_tracks=extra_tracks, visualizer=audio_visualizer, **kwargs)
    if audio_visualizer is not None:
        audio_visualizer = dict(audio_visualizer)
        if info := audio_visualizer.get('song_info'):
            from ..visualizer.song_info import clock_only, compile_song_info
            if info.get("role_title"):
                info = clock_only(info)
            with layout_pass(), font_snapshot(resolve_font):
                audio_visualizer['song_info'] = compile_song_info(info, style, resolve_font)
        ir['audio_visualizer'] = audio_visualizer
    return ir


def _build_skia_render_ir(track, style, *, measure, resolve_font, extra_tracks=None, title_row_view=None, visualizer=None, **kwargs):
    from .linear_paints import linear_paint_style
    style = linear_paint_style(style)
    sources = tuple(extra_tracks or ())
    if len(sources) > 15:
        raise ValueError(SourceMessage('Skia 规范布局最多支持 15 条附加轨道'))
    with layout_pass(), font_snapshot(resolve_font):
        ir = _build_source_ir(track, style, measure=measure, resolve_font=resolve_font, **kwargs)
        titles = ir['titles']
        info = (visualizer or {}).get("song_info") or {}
        if info.get("role_title"):
            from ..visualizer.song_info import song_title
            from .render_ir import title_to_ir

            from ...domain.player_title import player_title_style

            song_track, overlay = song_title(info)
            look = player_title_style(style, info["role_title"].get("scene_style"))
            song = title_to_ir(song_track, look, overlay=overlay)
            if song is not None:
                # Ordered layers apply their own fades, keeping the role-shaped text unchanged.
                fade = 0 if info["role_title"].get("visualizer_layer") else 250
                song["windows"] = [[visualizer["start_ms"], visualizer["end_ms"], fade, fade]]
                song["fit_box"] = info["role_title"]
                titles.append(song)
        if not sources and not titles:
            return ir
        extras = [_build_source_ir(source, replace(style_for_track(style, source), title_overlays=[]),
                                   measure=measure, resolve_font=resolve_font, **kwargs)
                  for source in sources]
        title_sources = build_title_sources(titles, style, _build_source_ir, row_view=title_row_view,
                                            measure=measure, resolve_font=resolve_font, **kwargs)
    ir['titles'] = []
    if not extras and not title_sources:
        return ir
    if extras:
        ir['skia_extra_sources'] = extras
        ir['required_features'].append('p08_multiple_sources')
        if any('p05_vertical_solid' in source['required_features'] for source in (ir, *extras)):
            ir['required_features'].append('p08_multiple_vertical_sources')
    if title_sources:
        ir['skia_titles'] = title_sources
        ir['required_features'].append('p08_solid_title')
    identities = (source['skia_layout']['metrics_identity']
                  for source in (ir, *extras, *(title['source'] for title in title_sources)))
    ir['skia_layout']['metrics_identity'] = sha256(''.join(identities).encode('ascii')).hexdigest()
    return ir


def _signal_font_box(item, measured):
    """Return the (ascent, descent) of the font slots the signal host row actually uses.

    A role can switch the whole row to another family or size (e.g. a smaller
    harmony role); centring the lamp/volume group on the style's main font box
    would then float it away from the glyphs. Whitespace and bitmap guides own
    no font box, so a row without other cells keeps the main font metrics.
    """
    runs = [run for char, cell, run in zip(item.render_line.chars, measured.cells, measured.slot_metrics)
            if not cell.get('bitmap_guide') and (char.vector_glyph is not None or char.text.strip())]
    reference = runs or (measured.baseline_metrics,)
    return (max(float(run['ascent']) for run in reference),
            max(float(run['descent']) for run in reference))


def _build_source_ir(track, style, *, measure, resolve_font, title=None, layout_cache=None, on_layout=None,
                     on_title_rows=None, material_height=None, **kwargs):
    if style.vertical:
        track = use_vertical_line_styles(track)
        if style.lower_ruby_enabled or style.right_to_left:
            style = replace(style, lower_ruby_enabled=False, right_to_left=False)
    authored_style = style
    blur_outlines = uses_outline_blur(style)
    style = outline_layout_style(style)
    prepared = []
    # An animated title is placed like a title and drawn like a lyric line.
    static_title = title is not None and not title.get('timed')
    animated_bitmap_guides = False
    role_vector_guides = False

    def build_plan(source, source_style, **plan_kwargs):
        _validate_style(source_style)
        if source_style.right_to_left:
            if any(len(char.text) > 1 and not _validated_rtl_cell(char.text) for line in source.lines for char in line.chars):
                raise ValueError(SourceMessage('Skia 右至左排列的多码点单元包含尚未验证的字符'))
        validate_reverse_source(source)
        if source_style.vertical:
            validate_vertical_source(source)
        nonlocal animated_bitmap_guides, role_vector_guides
        role_vector_guides = validate_vector_guides(source, source_style)
        animated_bitmap_guides = validate_bitmap_guides(source, static_title=static_title)
        with layout_pass():
            section_edge_context(source, source_style)
            for line in source.lines:
                _validate_style(style_for_line(source_style, line))
            result = prepare_skia_layout(source, source_style, measure=measure, resolve_font=resolve_font,
                                         dpr=kwargs.get('dpr', 1), cache=layout_cache, **plan_kwargs)
        if source_style.vertical:
            result = replace(result, plan=project_vertical_line_animations(result.plan))
        if on_layout is not None:
            on_layout(result)
        prepared.append(result)
        return result.plan

    ir = build_render_ir(track, style, layout_plan_builder=build_plan,
                         vertical_scanline_particles=True, **kwargs)
    if material_height is not None:
        ir['screen']['material_height'] = max(1, int(material_height))
    # 剥离独立求值的入退场效果，保留布局已分配的显示窗口和唱字时钟。
    visual_transitions = {}
    scramble_lines = set()
    character_motion_lines = set()
    split_phases = {}
    for item in prepared[0].plan.lines:
        index = item.track_index
        source = ir['track']['lines'][index]
        for phase in ('entry', 'exit'):
            anim_key, duration_key = f'{phase}_anim', f'{phase}_duration_ms'
            kind = source[anim_key]
            # 星光和烛光按角色区间生成。普通整行动画保留原时钟，渲染时只排除单独设置的字。
            if kind in CHARACTER_MOTION_ANIMS and split_transition(item.render_line, item.layout_style, phase):
                split_phases.setdefault(index, set()).add(phase)
                # 角色只接管文字，背景带仍按整行原有的星光或烛光曲线淡入淡出。
                if style.line_band_enabled and style.line_band_image:
                    visual_transitions[index, f'visual_{phase}'] = {
                        'kind': kind, 'duration_ms': source[duration_key], 'band_only': True,
                    }
                source[anim_key], source[duration_key] = 'none', 0
                continue
            if kind == 'pudding_bounce':
                # 交给完整行组做变换，逐字填色、注音、粒子仍走各自原始时钟。
                visual_transitions[index, f'pudding_{phase}_ms'] = source[duration_key]
                source[anim_key], source[duration_key] = 'none', 0
            elif kind in VISUAL_EXIT_LABELS or kind in CHARACTER_MOTION_ANIMS:
                if kind == 'text_scramble':
                    scramble_lines.add(index)
                elif kind in CHARACTER_MOTION_ANIMS:
                    character_motion_lines.add(index)
                effect = {'kind': kind, 'duration_ms': source[duration_key]}
                field = visual_direction_field(kind, phase == 'entry')
                if field:
                    direction = getattr(item.animation_style, field)
                    # 旧场景省略入场方向和燃烧退场方向。与原默认相同时沿用该格式。
                    if field == 'wind_exit_direction' or direction != VISUAL_DIRECTION_DEFAULTS[field]:
                        effect['direction'] = direction
                visual_transitions[index, f'visual_{phase}'] = effect
                source[anim_key], source[duration_key] = 'none', 0
    project_vector_guide_roles(ir, prepared[0].plan.lines)
    suppress_inactive_scanline_bands(ir, prepared[0].plan)
    vertical_singing = vertical_singing_lines(ir, prepared[0].plan) if style.vertical else set()
    vertical_ruby = None
    if prepared[0].vertical_readings is not None:
        vertical_ruby, vertical_ruby_singing_shadow = vertical_ruby_layout(
            prepared[0], width=kwargs['width'], height=kwargs['height'],
            dpr=kwargs.get('dpr', 1), singing_tracks=vertical_singing)
    plan, measured, geometry = prepared[0].plan, prepared[0].measured, prepared[0].geometry
    geometry.set_lanes(plan.lines)
    reverse_bitmap_lines = set()
    mixed_reverse_bitmap_lines = False
    reverse_bitmap_singing = False
    reverse_bitmap_singing_outline = False
    reverse_bitmap_singing_glow = False
    for item in plan.lines:
        if item.layout_style.vertical or not (item.line.wipe_reverse and has_bitmap_guides((item.render_line,))):
            continue
        source = ir['track']['lines'][item.track_index]
        avatar_only = is_undecorated_bitmap_line(item.render_line)
        glow = reverse_singing_glow(item, source, allow_bitmap=True)
        singing = (not avatar_only and reverse_singing_scale(source, item.layout_style, allow_outline=True, allow_glow=glow)
                   and all(c.vector_glyph is None or (guide_symbol_is_bitmap(c.vector_glyph)
                           and (c.vector_glyph.bitmap_no_decor or glow))
                           for c in item.render_line.chars))
        modes = {'none', 'utopia'} if avatar_only or singing else {'none'}
        if avatar_only:
            # Direct2D poses no bitmap glyphs. Retain the resolved clock and skip glyph transforms.
            source['karaoke_anim'] = 'none'
            reverse_bitmap_lines.add(item.track_index)
        else:
            mixed_reverse_bitmap_lines = True
            reverse_bitmap_singing |= singing
            reverse_bitmap_singing_glow |= singing and glow
            look = item.layout_style
            reverse_bitmap_singing_outline |= singing and (
                look.stroke_width_px > 0 or (look.stroke2_enabled and look.stroke2_width_px > 0))
    spin_lines = set()
    drip_lines = set()
    paired_drips = False
    drip_glow = False
    translation_lines = set()
    affine_lines = set()
    stretch_lines = set()
    stretch_entry_lines = set()
    glow_lines = set()
    paired_geometry_lines = set()
    assembly_lines = set()
    assembly_pair = False
    particle_fade_lines = set()
    particle_affine_lines = set()
    energy_pair_lines = set()
    same_energy_pair = False
    particle_entry_lines = set()
    particle_entry_glow = False
    particle_entry_reading_glow = False
    symbol_entry_glow = False
    repeated_particle_pair = False
    mixed_particle_pair = False
    petal_note_pair = False
    petal_flame = False
    particle_band_tracks = set()
    if geometry.ruby is not None:
        for index, item in enumerate(plan.lines):
            source = ir['track']['lines'][item.track_index]
            entry, leave = source.get('entry_anim'), source.get('exit_anim')
            look = item.layout_style
            with_flame = petal_entry_with_flame(source, look)
            with_band = petal_entry_with_scanline(source, look)
            # Readings spin or drip with their owner cell whatever else the line composes.
            if ((entry == 'spin_flip' and source['entry_duration_ms'] > 0)
                    or (leave == 'spin_flip' and source['exit_duration_ms'] > 0)):
                spin_lines.add(index)
            dripping_in = entry == 'char_drip' and source['entry_duration_ms'] > 0
            dripping_out = leave == 'char_drip' and source['exit_duration_ms'] > 0
            if dripping_in or dripping_out:
                reading_decorations = {kind for reading in geometry.ruby.lines[index].rubies
                                       for kind in ruby_decoration_kinds(reading.target.style)}
                drip_lines.add(index)
                paired_drips |= dripping_in and dripping_out
                drip_glow |= bool({'glow', 'both'} & reading_decorations) or uses_authored_decoration(look, 'glow')
            # Readings take each geometry phase of their owner whatever the
            # other phase, karaoke mode, particles or decorations do.
            entering = source.get('entry_duration_ms', 0) > 0
            leaving = source.get('exit_duration_ms', 0) > 0
            if entering and entry in {'tracking_in', 'wave_in'}:
                translation_lines.add(index)
            if (entering and entry == 'random_zoom') or (leaving and leave in {'scatter_out', 'converge_out', 'random_zoom'}):
                affine_lines.add(index)
            if leaving and leave == 'stretch_out':
                stretch_lines.add(index)
            if entering and entry == 'stretch_in':
                stretch_entry_lines.add(index)
            if (entering and entry == 'glow_in') or (leaving and leave == 'glow_out'):
                glow_lines.add(index)
            if entering and leaving and entry == 'wave_in' and leave == 'scatter_out':
                paired_geometry_lines.add(index)
            if (source.get('karaoke_anim') not in {'none', 'utopia'} or source.get('zoom_pulse')
                    or (source.get('scanline') and not with_band) or source.get('stroke_flash')
                    or uses_authored_decoration(look, 'shadow')):
                continue
            if source.get('fx_bursts'):
                readings = geometry.ruby.lines[index].rubies
                if readings and (look.sing_fx == 'none' or with_flame):
                    both_phases = source['entry_duration_ms'] > 0 and source['exit_duration_ms'] > 0
                    if both_phases and (entry, leave) == ('assemble_in', 'dissolve_out'):
                        assembly_lines.add(index)
                        assembly_pair = True
                    if (entry in ENERGY_TRANSITIONS and leave in ENERGY_TRANSITIONS
                            and both_phases):
                        energy_pair_lines.add(index)
                        same_energy_pair |= entry == leave
                        if 'flame' in (entry, leave):
                            particle_affine_lines.add(index)
                    effect = (entry if leave == 'none' and source['entry_duration_ms'] > 0
                              else leave if entry == 'none' and source['exit_duration_ms'] > 0 else None)
                    if effect in {'assemble_in', 'dissolve_out'}:
                        assembly_lines.add(index)
                    paired = both_phases and ((entry in RUBY_PAIRED_PARTICLES and leave in RUBY_PAIRED_PARTICLES)
                                              or (entry == 'petal' and leave in {'sparkle', 'ripple'}))
                    note_exit = petal_scanline_with_note_exit(source, look)
                    if paired or note_exit or (leave == 'none' and effect in RUBY_PARTICLE_ENTRIES):
                        ruby_decorations = {kind for reading in readings
                                            for kind in ruby_decoration_kinds(reading.target.style)}
                        body_glow = uses_authored_decoration(look, 'glow')
                        reading_glow = bool({'glow', 'both'} & ruby_decorations)
                        glow_allowed = not paired and (not with_flame or note_exit)
                        particle_entry_glow |= body_glow
                        particle_entry_reading_glow |= reading_glow and not body_glow
                        symbol_entry_glow |= body_glow and entry in RUBY_SYMBOL_ENTRIES
                        particle_entry_lines.add(index)
                        repeated_particle_pair |= paired and entry == leave
                        mixed_particle_pair |= paired and entry != leave
                        petal_note_pair |= note_exit
                        petal_flame |= with_flame
                        if with_band:
                            particle_band_tracks.add(item.track_index)
                    if effect in ENERGY_TRANSITIONS or (entry == 'none' and effect in RUBY_PARTICLE_EXITS):
                        particle_fade_lines.add(index)
                        if effect == 'flame':
                            particle_affine_lines.add(index)
                continue
    character_warp_lines = spin_lines | drip_lines
    composed_particle_lines = assembly_lines | particle_fade_lines | energy_pair_lines | particle_entry_lines
    affine_geometry_lines = (affine_lines | stretch_lines | stretch_entry_lines | glow_lines
                             | paired_geometry_lines | particle_affine_lines)
    composed_geometry_lines = translation_lines | affine_geometry_lines | composed_particle_lines
    # Without readings, singing scale and per-character transitions are independent
    # layers of one glyph stack; only the reading transitions above need pairing rules.
    singing_transform_lines = set()
    for index, item in enumerate(plan.lines):
        source = ir['track']['lines'][item.track_index]
        look = item.layout_style
        readings = geometry.ruby.lines[index].rubies if geometry.ruby is not None else ()
        if (not readings and source.get('karaoke_anim') == 'utopia'
                and {source.get('entry_anim'), source.get('exit_anim')} & _TRANSFORMS
                and not (look.vertical or look.right_to_left or item.line.wipe_reverse)
                and not any(uses_authored_decoration(look, kind) for kind in ('shadow', 'glow'))
                and not any(source.get(flag) for flag in ('zoom_pulse', 'scanline', 'stroke_flash'))
                # Particle transitions carry their own bursts; singing particles are separate.
                and (not source.get('fx_bursts') or look.sing_fx == 'none')):
            singing_transform_lines.add(index)
    lines = []
    if vertical_ruby is None:
        if title is not None:
            baselines = title_row_baselines(title, track, measured, kwargs['height'])
            title_widths = {}
        for index, item in enumerate(plan.lines):
            if item.layout_style.vertical:
                line = {'cells': vertical_cells(geometry.locals[item.track_index], measured.lines[item.track_index], item,
                                               width=kwargs['width'], height=kwargs['height'],
                                               singing_scale=item.track_index in vertical_singing),
                        'text_flow': 'vertical'}
                if item.layout_style.dual_line_layout:
                    line['vertical_lane'] = item.lane
                lines.append(line)
                continue
            local = geometry.locals[index]
            if title is not None:
                local, position = position_title_row(
                    title, local, item, measured.lines[item.track_index], kwargs['width'], baselines)
                title_widths[item.line.track_line_index] = local.layout_width + item.layout_style.stroke_width_px
            else:
                position = geometry.position(item, kwargs['width'], kwargs['height'])
            cells = positioned_cells(local, position)
            ends, _ = line_endpoints(local.cells, measured.lines[item.track_index],
                                     dpr=kwargs.get('dpr', 1), reverse=item.line.wipe_reverse,
                                     right_to_left=item.layout_style.right_to_left)
            for cell, end in zip(cells, ends, strict=True):
                cell['wipe_end_position'] = end
            lines.append({'cells': cells})
        if on_title_rows is not None:
            on_title_rows([(title_widths.get(row, 0), ascent + descent)
                           for row, (ascent, descent) in enumerate(title_row_boxes(title, track, measured))])
    else:
        lines = vertical_ruby['lines']
    # Every canonical line carries the GPU's final wipe endpoint, so the
    # overlap contract is part of the base canonical feature set.
    ir['required_features'] = ['p05_resolved_horizontal', 'p05_single_line_placement', 'p05_inline_roles',
                               'p05_fixed_row_grid', 'p05_page_collisions', 'p05_smart_horizontal', 'p05_segmented_wipe',
                               'p05_overlap_wipe']
    ir['skia_layout'] = {'version': 2, 'wipe_schema': 1, 'overlap_schema': 1, 'metrics_identity': measured.identity,
                         'fonts': measured.fonts, 'runs': measured.runs, 'lines': lines}
    if style.vertical and style.dual_line_layout:
        ir['required_features'].append('p05_vertical_columns')
    if vertical_ruby is not None:
        ir['skia_layout'].update(vertical_ruby)
        ir['required_features'] += ['p05_resolved_ruby', 'p05_upper_ruby', 'p05_vertical_ruby']
        if vertical_ruby_singing_shadow:
            ir['required_features'].append('p07_vertical_ruby_singing_shadow')
        if style.dual_line_layout:
            ir['required_features'].append('p05_vertical_columns_ruby')
        if any(len(line['ruby_groups']) > 1 for line in lines):
            ir['required_features'].append('p05_vertical_ruby_groups')
        overlapping = [ir['track']['lines'][item.track_index]
                       for item, line in zip(plan.lines, lines, strict=True) if line.get('vertical_overlapping_ruby')]
        if overlapping:
            ir['required_features'].append('p05_vertical_overlapping_ruby')
        if vertical_ruby.get('vertical_ruby_shift_schema'):
            ir['required_features'].append('p05_vertical_shifted_ruby')
        if vertical_ruby.get('vertical_ruby_rotation_schema'):
            ir['required_features'].append('p05_vertical_rotated_ruby')
        if prepared[0].vertical_readings.extended:
            ir['required_features'].append('p05_vertical_ruby_extended_units')
        if 'ruby_unit_schema' in vertical_ruby:
            ir['required_features'].append('p05_ruby_units')
        if vertical_ruby.get('ruby_solid_outline_schema'):
            ir['required_features'] += ['p06_ruby_solid_outline', 'p06_vertical_ruby_outline']
        if vertical_ruby.get('ruby_outline_gradient_schema'):
            ir['required_features'].append('p06_ruby_outline_gradient')
        if vertical_ruby.get('ruby_horizontal_outline_schema'):
            ir['required_features'].append('p06_ruby_horizontal_outline')
        ir['required_features'].extend(f'p06_ruby_{kind}' for kind in ('shadow', 'glow')
                                       if vertical_ruby.get(f'ruby_{kind}_schema'))
    secondary_outline = declare_outline_layers(ir, plan, title=static_title)
    vector_guide_lines = [item for item in plan.lines if any(
        char.vector_glyph is not None and not guide_symbol_is_bitmap(char.vector_glyph)
        for char in item.render_line.chars)]
    if vector_guide_lines:
        ir['required_features'].append('p05_vector_guides')
        ir['skia_layout']['vector_guide_schema'] = 1
    if any(item.layout_style.vertical for item in vector_guide_lines):
        for item in vector_guide_lines:
            source = ir['track']['lines'][item.track_index]
        ir['required_features'].append('p05_vertical_vector_guides')
    declare_line_animations(ir)
    fade_lines = set()
    if any(line.get('entry_anim') == 'char_fade' or line.get('exit_anim') == 'char_fade'
           for line in ir['track']['lines']):
        ir['required_features'].append('p07_character_fade')
        exit_fade_lines = set()
        if geometry.ruby is not None:
            exit_fade_entry_modes = ('char_fade', 'fade', 'rise')
            exit_fade_lines = {
                index for index, (item, reading) in enumerate(zip(plan.lines, geometry.ruby.lines, strict=True))
                if reading.rubies
                and _composes_character_fade(ir['track']['lines'][item.track_index], item, entering=False,
                                             other_animations=(*exit_fade_entry_modes, 'spin_flip')
                                             if index in spin_lines else exit_fade_entry_modes)
                and all(not ({'shadow', 'both'} & set(ruby_decoration_kinds(group.target.style))) for group in reading.rubies)
            }
        paired_fade_lines = exit_fade_lines | spin_lines
        entry_fade_lines = {
            index for index, item in enumerate(plan.lines)
            if _composes_character_fade(ir['track']['lines'][item.track_index], item,
                                        other_animations=('char_fade', 'spin_flip')
                                        if index in paired_fade_lines else ())
            and (geometry.ruby is not None or uses_authored_decoration(item.layout_style, 'glow'))
        }
        if entry_fade_lines:
            ir['required_features'].append('p07_character_entry_fade_composition')
        if exit_fade_lines:
            ir['required_features'].append('p07_ruby_character_exit_fade')
        fade_lines = entry_fade_lines | exit_fade_lines
    if any(line.get('scanline') for line in ir['track']['lines']):
        ir['required_features'] += scanline_features(
            track, style, ir['track']['lines'], particle_band_tracks, vertical_singing, geometry.ruby)
        if vertical_ruby is not None:
            ir['required_features'].append('p07_ruby_scanline')
    decorations = [kind for kind in ('shadow', 'glow') if any(
        uses_authored_decoration(item.layout_style, kind) for item in plan.lines)]
    role_shadow_lines = [item for item in plan.lines if _uses_role_decoration(item, 'shadow')]
    if role_shadow_lines and 'shadow' not in decorations:
        decorations.append('shadow')
    # Role shadows are per cell on every line, guide lines included, as in Direct2D.
    if role_shadow_lines:
        role_shadow_motion = False
        role_shadow_singing = False
        for item in role_shadow_lines:
            look = item.layout_style
            source = ir['track']['lines'][item.track_index]
            moving = {source.get('entry_anim'), source.get('exit_anim')} != {'none'}
            singing = source.get('karaoke_anim') == 'utopia' and not (moving or track.rubies)
            bitmap = has_bitmap_guides((item.render_line,))
            solid_shadows = True
            if singing or bitmap:
                appearances = (look, *(style_for_role_in_layout(look, label) for label in _inline_role_labels(item)))
                palettes = [effective_karaoke_colors(appearance) for appearance in appearances]
                solid_shadows = all(palette.before.shadow.mode in {'solid', 'material'}
                                    and palette.after.shadow.mode in {'solid', 'material'}
                                    for palette in palettes)
                singing &= solid_shadows
            role_shadow_motion |= moving
            role_shadow_singing |= singing
        ir['required_features'].append('p06_role_static_shadow')
        if geometry.ruby is not None:
            ir['required_features'].append('p06_role_shadow_ruby')
        if role_shadow_motion:
            ir['required_features'].append('p07_role_shadow_line_animation')
        if role_shadow_singing:
            ir['required_features'].append('p07_role_singing_shadow')
    ir['required_features'].extend(f'p06_static_{kind}' for kind in decorations)
    if decorations and not (style.vertical or style.right_to_left):
        decorated_reverse = [item for item in plan.lines if item.line.wipe_reverse
                             and item.track_index not in reverse_bitmap_lines
                             and not reverse_singing_glow(item, ir['track']['lines'][item.track_index],
                                                          allow_bitmap=reverse_bitmap_singing_glow)
                             and any(uses_authored_decoration(item.layout_style, kind) for kind in decorations)]
        for item in decorated_reverse:
            source = ir['track']['lines'][item.track_index]
        if decorated_reverse:
            ir['required_features'].append('p06_reverse_decoration')
            if any(ir['track']['lines'][item.track_index].get('karaoke_anim') == 'no_wipe' for item in decorated_reverse):
                ir['required_features'].append('p07_reverse_decoration_no_wipe')
            if any({ir['track']['lines'][item.track_index].get(phase) for phase in ('entry_anim', 'exit_anim')} != {'none'}
                   for item in decorated_reverse):
                ir['required_features'].append('p07_reverse_decoration_line_animation')
    if any(_uses_role_decoration(item, 'glow') for item in plan.lines):
        ir['required_features'].append('p06_role_static_glow')
    ruby_decorations = vertical_ruby is not None and any(
        vertical_ruby.get(f'ruby_{kind}_schema') for kind in ('shadow', 'glow'))
    if style.vertical and (decorations or ruby_decorations):
        reverse_vertical = any(line.wipe_reverse for line in track.lines)
        columns = style.dual_line_layout
        vertical_paints = set(decorations) | {kind for kind in ('shadow', 'glow')
            if f'p06_ruby_{kind}' in ir['required_features']}
        vertical_no_wipe = bool(vertical_paints) and any(
            line.get('karaoke_anim') == 'no_wipe' for line in ir['track']['lines'])
        modes = {'none', 'no_wipe'} if vertical_no_wipe else {'none'}
        if any(line.get('fx_bursts') for line in ir['track']['lines']):
            ir['required_features'].append('p07_vertical_decorated_singing_particles')
        if 'p07_vertical_scanline_band' in ir['required_features']:
            ir['required_features'].append('p07_vertical_scanline_decoration')
        ir['required_features'].extend(f'p06_vertical_{kind}' for kind in decorations)
        if vertical_no_wipe:
            kind = next(iter(vertical_paints)) if len(vertical_paints) == 1 else 'mixed_decoration'
            ir['required_features'].append(f'p07_vertical_{kind}_no_wipe')
            if {'p07_line_fade', 'p07_line_motion'} & set(ir['required_features']):
                ir['required_features'].append('p07_vertical_decoration_no_wipe_animation')
        if columns:
            ir['required_features'].append('p06_vertical_columns_decoration')
            if vertical_ruby is not None:
                ir['required_features'].append('p06_vertical_columns_ruby_decoration')
            if vertical_no_wipe:
                ir['required_features'].append('p07_vertical_columns_decoration_no_wipe')
            if reverse_vertical and any(not line.wipe_reverse for line in track.lines):
                ir['required_features'].append('p06_vertical_mixed_column_decoration')
        if reverse_vertical:
            ir['required_features'].extend(f'p06_vertical_reverse_{kind}' for kind in decorations)
            if vertical_no_wipe:
                ir['required_features'].append('p07_vertical_reverse_decoration_no_wipe')
        if 'p07_line_fade' in ir['required_features']:
            ir['required_features'].append('p07_vertical_decoration_fade')
            if columns:
                ir['required_features'].append('p07_vertical_columns_decoration_fade')
        if 'p07_line_motion' in ir['required_features']:
            ir['required_features'].append('p07_vertical_decoration_line_motion')
        if vertical_ruby is not None:
            ir['required_features'].append('p06_vertical_ruby_decoration')
    if any(line.get('stroke_flash') for line in ir['track']['lines']):
        if _validate_stroke_flash(plan, ir['track']['lines'], geometry.ruby):
            ir['required_features'].append('p07_composed_stroke_flash')
        ir['required_features'].append('p07_stroke_flash')
    if any('noise' in (line.get('entry_anim'), line.get('exit_anim')) for line in ir['track']['lines']):
        if _validate_noise_transition(plan, ir['track']['lines'], geometry.ruby):
            ir['required_features'].append('p07_noise_composition')
        ir['required_features'].append('p07_noise_transition')
    if style.vertical:
        ir['required_features'].append('p05_vertical_solid')
        ir['skia_layout']['vertical_solid_schema'] = vertical_solid_schema(track)
        if vertical_text_cells(track):
            ir['required_features'].append('p05_vertical_text_cells')
        if any(any(item.layout_style.line_offsets_x) for item in plan.lines):
            ir['required_features'].append('p05_vertical_column_offsets')
        if vertical_japanese_glyphs(track):
            ir['required_features'].append('p05_vertical_japanese_glyphs')
            ir['skia_layout']['vertical_japanese_glyph_schema'] = 1
    utopia_entry_lines = set()
    utopia_entry_glow = False
    utopia_exit_lines = set()
    utopia_exit_ruby_glow = False
    utopia_exit_body_glow = False
    if geometry.ruby is not None:
        lower_enabled = any(item.layout_style.lower_ruby_enabled for item in plan.lines)
        for index, (item, reading) in enumerate(zip(plan.lines, geometry.ruby.lines, strict=True)):
            source = ir['track']['lines'][item.track_index]
            look = item.layout_style
            if not (reading.rubies and not item.line.wipe_reverse):
                continue
            body_glow = uses_authored_decoration(look, 'glow')
            ruby_glow = any({'glow', 'both'} & set(ruby_decoration_kinds(group.target.style)) for group in reading.rubies)
            phase = source.get('entry_anim'), source.get('exit_anim')
            if phase[0] == 'utopia':
                utopia_entry_lines.add(index)
                utopia_entry_glow |= body_glow or ruby_glow
            if phase[1] == 'utopia':
                utopia_exit_lines.add(index)
                utopia_exit_body_glow |= body_glow
                utopia_exit_ruby_glow |= ruby_glow
        rtl_shadow = False
        rtl_without_body_stroke = False
        rtl_motion = False
        rtl_motion_without_scale = False
        if style.right_to_left:
            for item, reading in zip(plan.lines, geometry.ruby.lines, strict=True):
                if not reading.rubies:
                    continue
                look = item.layout_style
                source = ir['track']['lines'][item.track_index]
                shadow = uses_authored_decoration(look, 'shadow') or any(
                    {'shadow', 'both'} & set(ruby_decoration_kinds(group.target.style)) for group in reading.rubies)
                moving = {source.get('entry_anim'), source.get('exit_anim')} != {'none'}
                karaoke = source.get('karaoke_anim')
                has_lower = any(group.target.lower for group in reading.rubies)
                rtl_without_body_stroke |= look.stroke_width_px <= 0
                rtl_shadow |= shadow
                rtl_motion |= moving and karaoke == 'utopia'
                rtl_motion_without_scale |= moving and karaoke != 'utopia'
        markers = any(is_utopia_group_marker(ruby) for ruby in track.rubies)
        sources, indices = lower_sources(prepared[0])
        zoom_lines = {
            index for index, (line, geometry_line) in enumerate(zip(ir['track']['lines'], geometry.ruby.lines, strict=True))
            if line.get('zoom_pulse') and geometry_line.rubies
        }
        zoom_noise = any(is_noise_animation(ir['track']['lines'][i]) for i in zoom_lines)
        zoom_motion = any(ordinary_line_animation(ir['track']['lines'][i])
                          and {ir['track']['lines'][i].get(phase) for phase in ('entry_anim', 'exit_anim')} != {'none'}
                          for i in zoom_lines)
        # Readings follow the singing pose of every Utopia line, whatever else the line composes.
        singing_lines = {
            index for index, line in enumerate(ir['track']['lines'])
            if line.get('karaoke_anim') == 'utopia' and not line.get('zoom_pulse')
        }
        # Readings on any other per-character transition follow the opacity and pose of their owner cell.
        known = (fade_lines | composed_geometry_lines | utopia_entry_lines | utopia_exit_lines | drip_lines
                 | spin_lines | affine_geometry_lines)
        follow_lines = {
            index for index, (item, reading) in enumerate(zip(plan.lines, geometry.ruby.lines, strict=True))
            if reading.rubies and index not in known and not item.line.wipe_reverse
            and ({ir['track']['lines'][item.track_index].get(phase) for phase in ('entry_anim', 'exit_anim')}
                 - {'none', 'fade', 'slide_in', 'slide_out', 'rise', 'noise'})
        }
        # 横排注音跟随目标组的首字，不能用组内提供配色的角色字代替。
        follow_lines.update(i for i, item in enumerate(plan.lines) if item.track_index in scramble_lines)
        ir['skia_layout'] = prepared_ruby_layout(prepared[0], width=kwargs['width'], height=kwargs['height'],
            dpr=kwargs.get('dpr', 1), lower_source_indices=indices if lower_enabled else None,
            lower_gradients='p07_lower_ruby_scanline_singing_particles' in ir['required_features'],
            singing_lines=singing_lines | zoom_lines | utopia_entry_lines | utopia_exit_lines, zoom_lines=zoom_lines,
            fade_lines=fade_lines | composed_geometry_lines | utopia_entry_lines | drip_lines | follow_lines | character_motion_lines,
            spin_lines=spin_lines, drip_lines=drip_lines,
            affine_lines=affine_geometry_lines | utopia_exit_lines, utopia_exit_lines=utopia_exit_lines)
        if 'p05_vector_guides' in ir['required_features']:
            ir['skia_layout']['vector_guide_schema'] = 1
        ir['track']['rubies'].extend(sources)
        ir['required_features'] += ['p05_resolved_ruby', 'p05_upper_ruby']
        if utopia_entry_lines:
            ir['required_features'].append('p07_ruby_utopia_entry')
        if utopia_entry_glow:
            ir['required_features'].append('p07_ruby_utopia_entry_glow')
        if utopia_exit_lines:
            ir['required_features'].append('p07_ruby_utopia_exit')
        if utopia_exit_ruby_glow:
            ir['required_features'].append('p07_ruby_utopia_exit_glow')
        if utopia_exit_body_glow:
            ir['required_features'].append('p07_ruby_utopia_exit_body_glow')
        if style.right_to_left:
            ir['required_features'].append('p05_horizontal_rtl_ruby')
            if rtl_without_body_stroke:
                ir['required_features'].append('p05_rtl_ruby_without_body_stroke')
            if rtl_shadow:
                ir['required_features'].append('p06_rtl_ruby_shadow')
            if rtl_motion:
                ir['required_features'].append('p07_rtl_ruby_line_animation')
            if rtl_motion_without_scale:
                ir['required_features'].append('p07_rtl_ruby_unscaled_line_animation')
            if singing_lines:
                ir['required_features'].append('p07_rtl_ruby_singing_scale')
        if zoom_lines:
            ir['required_features'].append('p07_ruby_zoom_pulse')
        if zoom_motion:
            ir['required_features'].append('p07_ruby_zoom_line_animation')
        if zoom_noise:
            ir['required_features'].append('p07_ruby_zoom_noise')
        if any(source.get('scanline') and final.get('ruby_groups') for source, final in
               zip(ir['track']['lines'], ir['skia_layout']['lines'], strict=True)):
            ir['required_features'].append('p07_ruby_scanline')
        if markers:
            ir['required_features'].append('p05_ruby_markers')
        if 'ruby_unit_schema' in ir['skia_layout']:
            ir['required_features'].append('p05_ruby_units')
        if 'standalone_mark_schema' in ir['skia_layout']:
            ir['required_features'].append('p05_standalone_marks')
        if lower_enabled:
            ir['required_features'].append('p05_lower_ruby')
            if style.right_to_left:
                ir['required_features'].append('p05_rtl_lower_ruby')
        if 'ruby_solid_outline_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_ruby_solid_outline')
        if 'ruby_outline_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_ruby_outline_gradient')
        if 'ruby_horizontal_outline_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_ruby_horizontal_outline')
        if 'ruby_shadow_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_ruby_shadow')
        if 'ruby_glow_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_ruby_glow')
            if any(_inline_role_labels(item) for item in plan.lines):
                ir['required_features'].append('p06_ruby_role_glow')
        if 'lower_ruby_glow_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_glow')
        if 'lower_ruby_fill_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_fill_gradient')
        if 'lower_ruby_static_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_static_gradient')
        if 'lower_ruby_static_image_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_static_image')
        if 'lower_ruby_shadow_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_shadow')
        if 'lower_ruby_shadow_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_shadow_gradient')
        if 'lower_ruby_shadow_image_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_shadow_image')
        if 'lower_ruby_outline_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_outline_gradient')
        if 'lower_ruby_glow_gradient_schema' in ir['skia_layout']:
            ir['required_features'].append('p06_lower_ruby_glow_gradient')
        spin_sources = [ir['track']['lines'][plan.lines[index].track_index] for index in spin_lines]
        for phase in ('entry', 'exit'):
            if any(source.get(f'{phase}_anim') == 'spin_flip' and source[f'{phase}_duration_ms'] > 0
                   for source in spin_sources):
                ir['required_features'].append(f'p07_ruby_character_{phase}_spin')
        if drip_lines:
            ir['required_features'].append('p07_ruby_character_drip')
        if paired_drips:
            ir['required_features'].append('p07_ruby_character_drip_pair')
        if drip_glow:
            ir['required_features'].append('p07_ruby_character_drip_glow')
        if translation_lines:
            ir['required_features'].append('p07_ruby_character_translation')
        if affine_lines:
            ir['required_features'].append('p07_ruby_character_affine_exit')
        if stretch_lines:
            ir['required_features'].append('p07_ruby_character_stretch_exit')
        if stretch_entry_lines:
            ir['required_features'].append('p07_ruby_character_stretch_entry')
        if glow_lines:
            ir['required_features'].append('p07_ruby_character_glow_transition')
        if paired_geometry_lines:
            ir['required_features'].append('p07_ruby_character_wave_scatter')
        if assembly_lines:
            ir['required_features'].append('p07_ruby_particle_assembly')
        if assembly_pair:
            ir['required_features'].append('p07_ruby_particle_assembly_pair')
        if particle_fade_lines:
            ir['required_features'].append('p07_ruby_particle_fade')
        if energy_pair_lines:
            ir['required_features'].append('p07_ruby_energy_pair')
        if same_energy_pair:
            ir['required_features'].append('p07_ruby_same_energy_pair')
        if particle_entry_lines:
            ir['required_features'].append('p07_ruby_particle_entry')
        if particle_entry_glow:
            ir['required_features'].append('p07_ruby_particle_entry_glow')
        if particle_entry_reading_glow:
            ir['required_features'].append('p07_ruby_particle_entry_reading_glow')
        if symbol_entry_glow:
            ir['required_features'].append('p07_ruby_symbol_entry_glow')
        if repeated_particle_pair:
            ir['required_features'].append('p07_ruby_particle_entry_exit')
        if mixed_particle_pair:
            ir['required_features'].append('p07_ruby_mixed_particle_entry_exit')
        if petal_note_pair:
            ir['required_features'].append('p07_ruby_petal_scanline_note_exit')
        if petal_flame:
            ir['required_features'].append('p07_ruby_petal_entry_flame_singing')
    if style.right_to_left:
        ir['required_features'].append('p05_horizontal_rtl')
        if 'p05_vector_guides' in ir['required_features']:
            ir['required_features'].append('p05_rtl_vector_guides')
        ir['skia_layout']['horizontal_rtl_schema'] = 1
        for final in ir['skia_layout']['lines']:
            final['text_flow'] = 'rtl'
        if any(len(char.text) > 1 for item in plan.lines for char in item.line.chars):
            ir['required_features'].append('p05_horizontal_rtl_cells')
            ir['skia_layout']['horizontal_rtl_cell_schema'] = 1
        if any(_rtl_kana_cell(char.text) for item in plan.lines for char in item.line.chars):
            ir['required_features'].append('p05_horizontal_rtl_kana_cells')
            ir['skia_layout']['horizontal_rtl_kana_schema'] = 1
        if any(any(c in '\u3099\u309a' for c in char.text) and len(char.text) > 1
               for item in plan.lines for char in item.line.chars):
            ir['required_features'].append('p05_horizontal_rtl_kana_marks')
            ir['skia_layout']['kana_mark_schema'] = 1
    if any({line.get('entry_anim'), line.get('exit_anim')} & _TRANSFORMS for line in ir['track']['lines']):
        ir['skia_layout']['character_transform_schema'] = _character_transforms(
            ir, plan, measured, character_warp_lines | singing_transform_lines, composed_geometry_lines,
            particle_band_tracks)
        ir['required_features'].append('p07_character_transform')
        if singing_transform_lines:
            ir['required_features'].append('p07_singing_character_transform')
    if not static_title and uses_inline_bitmap_guides(plan.lines):
        ir['required_features'].append('p08_inline_bitmap_guides')
    write_body_gradient_bounds(ir, plan)
    write_scanline_schema(ir, track, style)
    if any(line.get('fx_bursts') for line in ir['track']['lines']):
        ir['skia_layout']['sing_twinkle_schema'] = write_particle_anchors(ir, plan, measured, composed_particle_lines | singing_transform_lines)
        ir['required_features'].append('p07_sing_twinkle')
    if any(len(run['font_ids']) > 1 or 'font_options' in run for run in ir['skia_layout']['runs']):
        ir['required_features'].append('p05_font_fallback')
        ir['skia_layout']['font_chain_schema'] = 1
    if any(run.get('mixed_fallback') for run in ir['skia_layout']['runs']):
        ir['required_features'].append('p05_mixed_fonts')
        ir['skia_layout']['mixed_font_schema'] = 1
    if any(line.get("karaoke_anim") == "no_wipe" for line in ir["track"]["lines"]):
        if any(source.get('karaoke_anim') == 'no_wipe' and any(
                    cell['interval_ms'][0] == cell['interval_ms'][1]
                    for group in final.get('ruby_groups', []) for cell in group['units'])
               for source, final in zip(ir['track']['lines'], ir['skia_layout']['lines'], strict=True)):
            ir['required_features'].append('p07_zero_ruby_no_wipe')
            ir['skia_layout']['zero_ruby_no_wipe_schema'] = 1
        ir["required_features"].append("p07_no_wipe")
        ir["skia_layout"]["no_wipe_schema"] = 1
        if 'p05_horizontal_rtl_ruby' in ir['required_features']:
            ir['required_features'].append('p07_rtl_ruby_no_wipe')
        lower_decoration = any(source.get('karaoke_anim') == 'no_wipe' and any(
            'lower_glow' in group or 'lower_shadow' in group for group in final.get('ruby_groups', ()))
            for source, final in zip(ir['track']['lines'], ir['skia_layout']['lines'], strict=True))
        if lower_decoration:
            ir['required_features'].append('p07_lower_ruby_no_wipe_decoration')
        if ('p05_lower_ruby' not in ir['required_features'] or lower_decoration) and any(
                source.get('karaoke_anim') == 'no_wipe' and (source.get('stroke_flash')
                or uses_authored_decoration(item.layout_style, 'glow') or 'p06_ruby_glow' in ir['required_features'])
                for source, item in zip(ir['track']['lines'], plan.lines, strict=True)):
            ir['required_features'].append('p07_no_wipe_decoration')
    # Attach the outline schemas to the final layout, including ruby's separate layout projection.
    if 'p06_primary_solid_outline' in ir['required_features']:
        ir['skia_layout']['primary_solid_outline_schema'] = 1
        if style.vertical:
            if style.dual_line_layout:
                ir['required_features'].append('p06_vertical_columns_outline')
            if any(line.wipe_reverse for line in track.lines):
                ir['required_features'].append('p06_vertical_reverse_outline')
            if vertical_ruby is not None:
                if 'p06_vertical_ruby_outline' not in ir['required_features']:
                    ir['required_features'].append('p06_vertical_ruby_outline')
            ir['required_features'].append('p06_vertical_outline')
        if style.dual_line_layout:
            ir['required_features'].append('p06_multi_lane_outline')
        if 'p05_resolved_ruby' in ir['required_features']:
            ir['required_features'].append('p06_outline_ruby')
    if secondary_outline:
        ir['skia_layout']['secondary_solid_outline_schema'] = 1
    if ('p05_vertical_ruby_groups' in ir['required_features'] and (
            'p06_vertical_ruby_outline' in ir['required_features'] or 'p06_vertical_ruby_decoration' in ir['required_features'])):
        ir['required_features'].append('p06_vertical_ruby_group_paint')
    animates_line = write_line_animation_schemas(ir)
    if geometry.ruby is not None and animates_line:
        ir['required_features'].append('p07_ruby_line_animation')
        lower_motion_modes = {
            source.get('karaoke_anim')
            for source, final in zip(ir['track']['lines'], ir['skia_layout']['lines'], strict=True)
            if ordinary_line_animation(source) and {source.get('entry_anim'), source.get('exit_anim')} != {'none'}
            and any('lower_glow' in group or 'lower_shadow' in group for group in final['ruby_groups'])
        }
        if 'utopia' in lower_motion_modes:
            ir['required_features'].append('p07_lower_ruby_decoration_line_animation')
        if lower_motion_modes & {'none', 'no_wipe'}:
            ir['required_features'].append('p07_lower_ruby_unscaled_line_animation')
    features = set(ir['required_features'])
    role_glow = bool(features & {'p06_role_static_glow', 'p06_ruby_role_glow'})
    role_line_fade = 'p07_line_fade' in features and (
        role_glow or bool(features & {'p06_role_solid_outlines', 'p06_role_body_paints'}))
    if animates_line and not (style.vertical or style.right_to_left or style.lower_ruby_enabled):
        motion_decorations = set()
        for index, item in enumerate(plan.lines):
            source = ir['track']['lines'][item.track_index]
            if (source.get('karaoke_anim') in {'none', 'no_wipe'}
                    and {source.get('entry_anim'), source.get('exit_anim')} != {'none'} and ordinary_line_animation(source)
                    and not (source.get('zoom_pulse') or source.get('scanline') or source.get('stroke_flash')
                             or source.get('fx_bursts') or item.line.wipe_reverse or _inline_role_labels(item))
                    and all(not guide_symbol_is_bitmap(char.vector_glyph) for char in item.render_line.chars)):
                rubies = geometry.ruby.lines[index].rubies if geometry.ruby is not None else ()
                kinds = {kind for group in rubies for kind in ruby_decoration_kinds(group.target.style)}
                kinds.update(kind for kind in ('shadow', 'glow') if uses_authored_decoration(item.layout_style, kind))
                if {'shadow', 'both'} & kinds:
                    motion_decorations.add('shadow')
                if {'glow', 'both'} & kinds and not role_line_fade and 'p06_gradient_glow' not in features:
                    motion_decorations.add('glow')
        ir['required_features'].extend(f'p07_horizontal_{kind}_line_animation' for kind in sorted(motion_decorations))
    if 'p07_character_fade' in ir['required_features']:
        ir['skia_layout']['character_fade_schema'] = 1
    if role_vector_guides:
        ir['required_features'].append('p05_role_vector_guides')
    transitions = (fade_lines | character_warp_lines | composed_geometry_lines | utopia_entry_lines
                   | utopia_exit_lines | singing_transform_lines)
    if reverse_bitmap_singing:
        ir['required_features'].append('p08_reverse_bitmap_singing')
    if reverse_bitmap_singing_outline:
        ir['required_features'].append('p08_reverse_bitmap_singing_outline')
    if reverse_bitmap_singing_glow:
        ir['required_features'].append('p08_reverse_bitmap_singing_glow')
    write_utopia_pivots(ir, plan, measured, transitions,
                       particle_band_tracks, vertical_singing)
    if role_line_fade:
        ir['required_features'].append('p07_role_line_fade')
    if 'p07_singing_scale' in ir['required_features'] and (
            role_glow or 'p06_static_glow' in ir['required_features'] or 'p06_ruby_glow' in ir['required_features']):
        ir['required_features'].append('p07_singing_glow')
        if role_glow and 'p07_role_singing_scale' in ir['required_features']:
            ir['required_features'].append('p07_role_singing_glow')
    if any(line.get('zoom_pulse') and (
            line.get('stroke_flash') or 'p07_singing_glow' in ir['required_features'])
           for line in ir['track']['lines']):
        ir['required_features'].append('p07_zoom_pulse_decoration')
    project_reverse_wipe(ir)
    if reverse_bitmap_lines:
        ir['required_features'].append('p08_reverse_bitmap_guides')
    if mixed_reverse_bitmap_lines:
        ir['required_features'].append('p08_mixed_reverse_bitmap_guides')
    if not style.vertical and any(item.layout_style.lit_enabled and item.layout_style.lit_style != 'volume'
                                  for item in plan.lines):
        ir['required_features'].append('p08_custom_shape_signal')
        if any(item.layout_style.lit_enabled and item.layout_style.lit_style == 'image' for item in plan.lines):
            ir['required_features'].append('p08_custom_image_signal')
        if any(item.layout_style.lit_enabled and item.layout_style.lit_appearance_mode != 'custom' for item in plan.lines):
            ir['required_features'].append('p08_decorated_shape_signal')
        if any(item.layout_style.lit_enabled and item.layout_style.lit_style in {'star', 'note8', 'note16', 'notepair'}
               for item in plan.lines):
            ir['required_features'].append('p08_vector_shape_signal')
        for item, source, final in zip(plan.lines, ir['track']['lines'], ir['skia_layout']['lines'], strict=True):
            if item.layout_style.lit_enabled and item.layout_style.lit_style != 'volume' and source.get('lit_head'):
                position = geometry.position(item, kwargs['width'], kwargs['height'])
                ascent, _ = _signal_font_box(item, measured.lines[item.track_index])
                final['shape_signal_anchor'] = [position.offset_x, position.baseline_y - ascent]
    if not style.vertical and any(item.layout_style.volume_enabled
                                  or (item.layout_style.lit_enabled and item.layout_style.lit_style == 'volume')
                                  for item in plan.lines):
        ir['required_features'].append('p08_volume_signal')
        for item, final in zip(plan.lines, ir['skia_layout']['lines'], strict=True):
            if geometry.volume_widths[item.track_index]:
                position = geometry.position(item, kwargs['width'], kwargs['height'])
                # Centre on the font box like the retired D2D renderer, not on glyph ink.
                ascent, descent = _signal_font_box(item, measured.lines[item.track_index])
                centre = position.baseline_y + (descent - ascent) * .5
                final['volume_signal_anchor'] = [position.offset_x, centre]
    if (style.viewport_scale_pct != 100 or style.viewport_rotation_deg
            or style.viewport_offset_x or style.viewport_offset_y):
        ir['required_features'].append('p08_viewport')
        if style.vertical:
            ir['required_features'].append('p08_vertical_viewport')
            if {'p06_static_shadow', 'p06_ruby_shadow'}.intersection(ir['required_features']):
                ir['required_features'].append('p08_vertical_shadow_viewport')
            declare_vertical_scanline_viewport(ir)
    write_line_band(ir, style, prepared[0], width=kwargs['width'], height=kwargs['height'])
    compose_vector_guides(plan.lines, ir)
    declare_bitmap_guides(plan.lines, ir, static_title=static_title)
    # A vertical reading's style_cell is its first owner in the final column.
    if style.vertical:
        for index in character_motion_lines:
            for group in ir['skia_layout']['lines'][index].get('ruby_groups', ()):
                group['fade_owner'] = group['style_cell']
    for (index, field), effect in visual_transitions.items():
        ir['skia_layout']['lines'][index][field] = effect
    for index in scramble_lines:
        final = ir['skia_layout']['lines'][index]
        if style.vertical:
            # 竖排的 style_cell 始终是注音组首字。
            for group in final.get('ruby_groups', ()):
                group.setdefault('fade_owner', group['style_cell'])
        elif final['cells'] and 'layout_left' not in final['cells'][0]:
            write_horizontal_pivots(final['cells'], measured.lines[index])
    for item in plan.lines:
        look = item.animation_style
        final = ir['skia_layout']['lines'][item.track_index]
        if title is None and track.lines[item.track_index].hidden:
            final['hidden'] = True
        layout = item.layout_style
        roles = {label: style_for_role_in_layout(layout, label) for label in _inline_role_labels(item)}
        if any(s.font_embolden_px or s.latin_font_embolden_px for s in (layout, *roles.values())):
            for char, cell in zip(item.render_line.chars, final['cells'], strict=True):
                if char.vector_glyph is None:
                    write_font_embolden(cell, roles.get(char.role_label, layout), char.text)
        if blur_outlines or style is not authored_style:
            write_phase_outlines(final, item.render_line, style_for_line(authored_style, item.line), blur=blur_outlines)
        write_role_effects(final, item, measured.lines[item.track_index],
                           split_phases=split_phases.get(item.track_index, ()), height=kwargs['height'])
        if look.karaoke_anim == 'pudding_sing':
            strength = clamp_pudding_strength_pct(look.pudding_strength_pct)
            if strength:
                line = ir['skia_layout']['lines'][item.track_index]
                line['pudding_sing_pct'] = strength
                speed = clamp_pudding_speed_pct(look.pudding_speed_pct)
                if speed != 100:
                    line['pudding_speed_pct'] = speed
        if track.lines[item.track_index].post_filter_override is not None:
            # 继承行继续使用轨道样式；仅覆盖行携带最终的滤镜参数，包含显式关闭。
            ir['skia_layout']['lines'][item.track_index]['post_filters'] = post_filters_to_payload(
                active_post_filters(look.post_filter_enabled, look.post_filters)
            )
    if animated_bitmap_guides:
        ir['required_features'].append('p08_animated_title_guides' if title is not None
                                       else 'p08_animated_bitmap_guides')
    return ir
