"""Owner-scoped layout geometry, rebound to current drawing styles."""
from collections import OrderedDict
from dataclasses import fields, replace

from krok_helper.subtitle_render.domain.models import (
    SCANLINE_SHAPE_FIELDS,
    FONT_EMBOLDEN_FIELDS, LYRICS_LAYOUT_FIELDS, STROKE_BEFORE_FIELDS, STROKE_BEFORE_BLUR_FIELDS,
    SHADOW_BEFORE_FIELDS, STROKE_BLUR_FIELDS, Style, SubtitleStyleScheme,
)
from ..layout_context import _LAYOUT_PASS, current_roll_shift_ms
from ..line.style import entry_animation_ms, exit_animation_ms
from ..display.skia_collision import SkiaCollisionGeometry
from ...ruby.skia_metrics import needs_zoom_reference
from ...ruby.skia_geometry import ruby_geometry_identity
from ...ruby.style_semantics import ruby_style_for_target_indices, ruby_script_stroke_style
from ...ruby.lower_semantics import lower_layout_style
from ...ruby.selection import effective_ruby_for_target
from ...text.skia_metrics import rebind_measured_track
from ...value_signature import value_signature
from .orchestrator import _rebind_plan_line_styles


# These fields are consumed after canonical text layout. Keep this an explicit
# allowlist: new or unknown fields must invalidate geometry until reviewed.
# In particular, stroke widths, font slots, ruby spacing and signal dimensions
# remain inputs (inline volume columns reserve space in the Skia layout).
_DRAW_FIELDS = frozenset((
    *SCANLINE_SHAPE_FIELDS,
    *FONT_EMBOLDEN_FIELDS, *STROKE_BLUR_FIELDS, *STROKE_BEFORE_BLUR_FIELDS, *SHADOW_BEFORE_FIELDS,
)) | frozenset('''
    base_color fill_color fill_gradient_enabled fill_gradient_start_color
    fill_gradient_end_color fill_gradient_angle_deg stroke_color shadow_color
    karaoke_colors ruby_color ruby_karaoke_colors
    ruby_horizontal_gradient_with_main decoration_kind decoration_kind_before
    decoration_before_sync glow_radius_px glow_before_radius_px glow_after_radius_px
    glow_concentration_level glow_before_concentration_level glow_concentration_sync glow_strength glow_before_strength
    shadow_offset_x shadow_offset_y shadow_before_offset_x shadow_before_offset_y
    shadow_blur_px shadow_spread_px ruby_decoration_kind ruby_decoration_kind_before
    ruby_glow_radius_px ruby_glow_before_radius_px ruby_glow_after_radius_px
    ruby_glow_concentration_level ruby_glow_before_concentration_level
    ruby_shadow_offset_x ruby_shadow_offset_y ruby_shadow_before_offset_x
    ruby_shadow_before_offset_y ruby_shadow_blur_px ruby_shadow_spread_px
    karaoke_anim reverse_karaoke_anim karaoke_stroke_flash stroke_flash_strength_pct stroke_flash_color
    scanline_enabled scanline_reverse_enabled scanline_forward_enabled
    scanline_width_px scanline_mode scanline_color scanline_role_name
    scanline_brightness_pct scanline_glow_px scanline_blend_mode wipe_feather_px
    scanline_effect scanline_effect_size_pct scanline_effect_count
    scanline_effect_speed_pct scanline_effect_color_mode scanline_effect_color
    scanline_effect_color2 scanline_effect_role_name scanline_effect_color_layers
    scanline_shape scanline_image_path scanline_image_band_enabled
    scanline_image_offset_x_px scanline_image_offset_y_px scanline_image_color_layers
    post_filter_enabled post_filters
    wind_entry_direction wind_exit_direction burn_entry_direction burn_exit_direction
    zoom_pulse_curve_level zoom_pulse_peak_pct pudding_strength_pct pudding_speed_pct
    entry_fx exit_fx sing_fx sing_fx_extra fx_particle_size_em fx_particle_count fx_particle_speed_pct
    fx_particle_above_text fx_particle_life_mode fx_particle_life_min_ms fx_particle_life_max_ms
    scanline_effect_life_mode scanline_effect_life_min_ms scanline_effect_life_max_ms
    fx_particle_color fx_particle_color2 fx_particle_color_layers fx_particle_color_mode
    fx_particle_role_name fx_apply_to_entry_exit anim_fx_size_em anim_fx_speed_pct
    anim_fx_color anim_fx_color2 anim_fx_color_mode anim_fx_color_layers anim_fx_role_name
'''.split())


# These dimensions affect measurement, but never select a different physical
# face. Keep ruby_font_size_px: its default value participates in inheritance.
_FONT_NEUTRAL_FIELDS = frozenset(LYRICS_LAYOUT_FIELDS) | {
    *STROKE_BEFORE_FIELDS,
    'ruby_colors_follow_main', 'font_size_px', 'latin_font_size_px', 'stroke_width_px', 'stroke2_enabled',
    'stroke2_width_px', 'latin_stroke_width_px', 'latin_stroke2_enabled',
    'latin_stroke2_width_px', 'ruby_stroke_width_px', 'ruby_stroke2_enabled',
    'ruby_stroke2_width_px', 'ruby_latin_stroke_width_px', 'ruby_latin_stroke2_enabled',
    'ruby_latin_stroke2_width_px', 'line_lead_in_ms', 'line_tail_ms', 'timing_offset_ms',
}


def _style_geometry_signature(style, *, font_discovery=False):
    cache = getattr(_LAYOUT_PASS, 'signatures', None)
    key = ('skia-layout-style', id(style), font_discovery)
    if cache is not None and key in cache:
        return cache[key]

    def nested(value):
        if isinstance(value, (Style, SubtitleStyleScheme)):
            return _style_geometry_signature(value, font_discovery=font_discovery)
        if isinstance(value, dict):
            return tuple((key, nested(item)) for key, item in sorted(value.items(), key=lambda pair: str(pair[0])))
        return value_signature(value)

    result = []
    for item in fields(style):
        if item.name in _DRAW_FIELDS or item.name in {'entry_anim', 'exit_anim'}:
            continue
        if font_discovery and item.name in _FONT_NEUTRAL_FIELDS:
            continue
        value = getattr(style, item.name)
        if item.name == 'lower_ruby_style':
            # This persisted override is a scheme payload rather than a scheme
            # object. Apply exactly the same paint/geometry boundary to it.
            value = {key: entry for key, entry in value.items() if key not in _DRAW_FIELDS}
        result.append((item.name, nested(value)))
    signature = (type(style).__name__, tuple(result))
    if cache is not None:
        cache[key] = signature
        _LAYOUT_PASS.signature_refs.append(style)
    return signature


def _target(target, current, authored, rendered, intervals, rubies):
    # Resolve the same role and lower-reading inheritance as cold preparation.
    # Copying only the global colour would leave old role/ruby paints attached.
    appearance = ruby_style_for_target_indices(current, rendered, target.indices)
    effective = target.effective
    if target.lower:
        appearance = lower_layout_style(appearance)
        effective = replace(effective, render_style=appearance)
    else:
        prefix = len(rendered.chars) - len(authored.chars)
        effective = effective_ruby_for_target(rubies[target.annotation_index],
            [index - prefix for index in target.indices], list(intervals[prefix:]))
    return replace(target, effective=effective,
                   style=ruby_script_stroke_style(appearance, effective.reading))


class SkiaLayoutCache:
    def __init__(self, *, capacity=8, cell_capacity=32768):
        self._entries = OrderedDict()
        self._capacity, self._cell_capacity = max(0, capacity), max(0, cell_capacity)
        self._cells = 0

    def clear(self):
        self._entries.clear()
        self._cells = 0

    def key(self, track, style, styles, resolve_font, dpr, options):
        identity = getattr(resolve_font, 'cache_identity', None)
        if identity is None or not all(hasattr(resolve_font, method) for method in ('validate_cached_resources', 'cached_resources')):
            return None
        # Source text/timing and all geometry-affecting fields remain exact.
        # Drawing parameters rebind below; they still rebuild current IR and
        # effect resources. Entry/exit windows and zoom font references guard
        # the few rendering settings that also change preparation requirements.
        lines = []
        for line in track.lines:
            override = line.animation_override
            if override is not None:
                override = replace(override,
                                   entry_anim=override.entry_anim if override.entry_anim in ('none', 'inherit') else 'anim',
                                   exit_anim=override.exit_anim if override.exit_anim in ('none', 'inherit') else 'anim',
                                   wind_entry_direction=None, wind_exit_direction=None,
                                   burn_entry_direction=None, burn_exit_direction=None,
                                   karaoke_anim='inherit', sing_fx='inherit', sing_fx_extra=(), particle_settings=None,
                                   karaoke_stroke_flash=None, scanline_enabled=None)
            # 后期只在绘制时生效；缓存命中后由 get() 用当前 track 和行样式重新绑定。
            if override is not None or line.post_filter_override is not None:
                line = replace(line, animation_override=override, post_filter_override=None)
            lines.append(line)
        normalized = replace(track, lines=lines)
        windows = tuple((entry_animation_ms(style, line), exit_animation_ms(style, line), needs_zoom_reference(appearance))
                        for line, appearance in zip(track.lines, styles, strict=True))
        return (identity(), value_signature(normalized),
                _style_geometry_signature(style),
                windows, dpr, options.get('logical_w'), options.get('logical_h'), current_roll_shift_ms())

    def get(self, key, track, style, styles, rendered, resolve_font):
        if key is None or key not in self._entries:
            return None
        cached, _, missing, resources = self._entries[key]
        ruby, vertical = cached.geometry.ruby, cached.vertical_readings
        if not resolve_font.validate_cached_resources(resources):
            return None
        self._entries.move_to_end(key)
        measured = rebind_measured_track(cached.measured, rendered, style)

        def bind(target, index, intervals):
            return _target(target, styles[index], track.lines[index], rendered.lines[index], intervals, track.rubies)

        if ruby is not None:
            lines = tuple(replace(line, rubies=tuple(
                replace(group, target=bind(group.target, index, line.intervals)) for group in line.rubies))
                for index, line in enumerate(ruby.lines))
            ruby = replace(ruby, lines=lines, main_identity=measured.identity,
                           identity=ruby_geometry_identity(measured, ruby.measured, track, styles, ruby.reference_identities))
        if vertical is not None:
            intervals = tuple(measured.snapshot.resolve_intervals(drawn, style) for drawn in rendered.lines)
            entries = tuple((clock, tuple((bind(target, line_index, intervals[line_index]), timing, index)
                                          for target, timing, index in groups))
                            for line_index, (clock, groups) in enumerate(vertical.entries))
            vertical = replace(vertical, entries=entries)
        geometry = SkiaCollisionGeometry(track, style, styles, measured, ruby_geometry=ruby, vertical_readings=vertical)
        plan = replace(cached.plan, lines=tuple(replace(item, line=track.lines[item.track_index],
                                                       render_line=rendered.lines[item.track_index]) for item in cached.plan.lines))
        plan = _rebind_plan_line_styles(plan, track, style)
        geometry.set_lanes(plan.lines)
        resolve_font.missing_fallbacks.update(missing)
        return replace(cached, plan=plan, measured=measured, geometry=geometry, vertical_readings=vertical)

    def put(self, key, prepared, resolve_font):
        if key is None:
            return
        cells = sum(len(line.cells) for line in prepared.measured.lines)
        ruby = prepared.geometry.ruby
        if ruby:
            cells += sum(len(group.cells) for line in ruby.lines for group in line.rubies)
        if prepared.vertical_readings:
            cells += sum(len(reading.cells) for reading in prepared.vertical_readings.measured.readings)
        if not self._capacity or cells > self._cell_capacity:
            return
        if key in self._entries:
            self._cells -= self._entries.pop(key)[1]
        while self._entries and (len(self._entries) >= self._capacity or self._cells + cells > self._cell_capacity):
            self._cells -= self._entries.popitem(last=False)[1][1]
        self._entries[key] = prepared, cells, dict(resolve_font.missing_fallbacks), resolve_font.cached_resources()
        self._cells += cells
