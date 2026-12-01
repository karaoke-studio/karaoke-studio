"""单帧 QPainter 绘制（A4 阶段）。

入口 :func:`paint_frame` 把一行已唱 / 未唱字符渲染到给定 ``QImage`` 上；
预览路径可用 :func:`paint_frame_to_painter` 直接画到已有 ``QPainter``，避免每帧
额外分配整张离屏图。

绘制顺序（自底向上）：

1. **阴影**：整行文本按 ``shadow_offset_*`` 偏移绘一份阴影色
2. **描边**：用 ``QPainterPath.addText`` 取字形轮廓，``strokePath`` 描宽线
3. **底色**：整行字符（``base_color``）
4. **Ruby 注音**：按 ``@Ruby`` 时间区间映射到主歌词字符范围，画在主行上方
5. **填充层**：同样字符以 ``fill_color`` 重绘，但用 ``setClipRect`` 把每个字符
   裁切到"已唱比例"（左→右扫光）

预览路径与渲染路径**共用本函数**——预览给到的 image 是缩放后的 QImage、
渲染管线给的是 1080p QImage，绘制逻辑一致。

**性能优化**：1~3 步（阴影 + 描边 + 底色）每帧的内容 *完全不依赖* ``t_ms``，
只随 line text + font + style 变化。横排文本会按连续同 style 的 glyph run
烘焙成透明 QImage 缓存，绘制时一次 ``drawImage`` blit；每帧只重画 5 步的逐字 clip。1080p 双行场景下，单帧
``paintEvent`` 工作量从 ~2× ``QPainterPath.addText + strokePath`` 降到一次
位图 blit，CPU 时间降幅 3~5×。缓存按 line/font/style 哈希索引，LRU 退役，
样式实时改动会自动 invalidate。

P1 阶段会在本函数基础上加：渐变填充（B3）、入场退场动画（B4）、
多歌手分色（B2）。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, replace
from collections import OrderedDict
from threading import Lock, local as thread_local
from typing import Hashable, Optional

import numpy as np
from krok_helper.subtitle_render.engine.render.effects.energy_pulse import paint_energy_pulse
from krok_helper.subtitle_render.domain.timing import VISUAL_EXIT_LABELS, visual_direction_field
from krok_helper.subtitle_render.engine.render.effects.visual_exit import (
    entry_reverse_phase, exit_progress, paint_visual_exit_layer,
)

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QPen,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QTransform,
)

from krok_helper.subtitle_render.engine.render.core.layers import (
    BakedLayer,
    LayerAnimation,
    LayerCache,
    LayerCompositor,
    LayerContext,
    SCOPE_GROUP,
    SCOPE_LINE,
)
from krok_helper.subtitle_render.engine.render.effects import (
    HARD_BAND_BRUSH_CACHE as _HARD_BAND_BRUSH_CACHE,
    IMAGE_BRUSH_CACHE as _IMAGE_BRUSH_CACHE,
    IMAGE_FILL_CACHE as _IMAGE_FILL_CACHE,
    IMAGE_FILL_LOCK as _IMAGE_FILL_LOCK,
    anchor_texture_brush as _anchor_texture_brush,
    brush_for_fill as _brush_for_fill,
    cached_fill_image as _cached_fill_image,
    cached_image_brush as _cached_image_brush,
    clear_fill_caches as _clear_fill_caches,
    fill_brush_rect as _fill_brush_rect,
    fill_is_alpha as _fill_is_alpha,
    fill_signature as _fill_signature,
    glow_blur_radii as _glow_blur_radii,
    glow_concentration_level as _glow_concentration_level,
    decoration_kind_for_state as _decoration_kind_for_state,
    shadow_offset_x as _shadow_offset_x,
    shadow_offset_y as _shadow_offset_y,
    glow_extent as _glow_extent,
    glow_pen_width as _glow_pen_width,
    glow_radius as _glow_radius,
    gradient_stop_position as _gradient_stop_position,
    gradient_stops as _gradient_stops,
    karaoke_state_signature as _karaoke_state_signature,
    linear_gradient_brush as _linear_gradient_brush,
    main_stroke2_width as _main_stroke2_width,
    paint_fill_path as _paint_fill_path,
    paint_glow_path as _paint_glow_path,
    paint_shadow_silhouette as _paint_shadow_silhouette,
    paint_split_glow_path as _paint_split_glow_path,
    paint_stroke_path as _paint_stroke_path,
    paint_text_layer_stack as _paint_text_layer_stack,
    stroke_outline_path as _stroke_outline_path,
    ruby_baseline_y as _ruby_baseline_y,
    ruby_decoration_kind as _ruby_decoration_kind,
    ruby_glow_concentration_level as _ruby_glow_concentration_level,
    ruby_glow_radius as _ruby_glow_radius,
    ruby_paint_style as _ruby_paint_style,
    ruby_shadow_dx as _ruby_shadow_dx,
    ruby_shadow_dy as _ruby_shadow_dy,
    ruby_stroke_extent as _ruby_stroke_extent,
    ruby_vertical_extra as _ruby_vertical_extra,
    ruby_visual_padding as _ruby_visual_padding,
    scaled_glow_radius as _scaled_glow_radius,
    split_gradient_stops as _split_gradient_stops,
    split_vertical_brush as _split_vertical_brush,
    stroke2_pen_width as _stroke2_pen_width,
    stroke_pen_width as _stroke_pen_width,
    text_visual_padding as _text_visual_padding,
    title_visual_padding as _title_visual_padding,
    visual_stroke_extent as _visual_stroke_extent,
    visual_text_padding as _visual_text_padding,
    valid_color as _valid_color,
)
from krok_helper.subtitle_render.engine.layout.layout_context import (
    _LAYOUT_PASS,
    layout_pass,
    roll_shift_scope,
)
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    section_edge_context as _section_edge_context,
)
from krok_helper.subtitle_render.engine.guide import (
    guide_symbol_is_bitmap as _guide_symbol_is_bitmap,
    render_line_with_guide_symbols as _line_with_guide_symbol,
)
from krok_helper.subtitle_render.engine.guide import (
    bitmap_guide_content_size as _bitmap_guide_content_size,
    bitmap_guide_image as _bitmap_guide_image,
    vector_glyph_width as _vector_glyph_width,
)
from krok_helper.subtitle_render.engine.render.image_resource import (
    image_file_signature as _image_file_signature,
    warn_image_resource_skipped as _warn_image_fill_skipped,
)
from krok_helper.subtitle_render.engine.layout.plan.cache import (
    clear_track_layout_plan_cache,
)
from krok_helper.subtitle_render.engine.render_progress import (
    report_display_measure_progress,
    report_render_progress,
)
from krok_helper.subtitle_render.engine.render.core.cache_keys import (
    layout_cache_signature as _layout_cache_sig,
    line_layout_signature as _line_layout_signature,
    track_layout_signature as _track_layout_signature,
)
from krok_helper.subtitle_render.engine.render.frame_analysis import (
    FrameAnalysisPorts,
    frame_content_intervals as _analyze_frame_content_intervals,
    frame_has_content as _analyze_frame_has_content,
    frame_vertical_bounds as _analyze_frame_vertical_bounds,
)
from krok_helper.subtitle_render.engine.value_signature import (
    lyric_layout_style_signature as _lyric_layout_style_signature,
    value_signature as _value_signature,
)
from krok_helper.subtitle_render.serialization.paint import (
    paint_fill_from_dict as _paint_fill_from_dict,
)
from krok_helper.subtitle_render.engine.layout.plan.semantic import (
    LayoutPlanResolvers,
    build_track_layout_plan as _build_semantic_layout_plan,
)
from krok_helper.subtitle_render.engine.layout.plan.projection import (
    active_page_offsets_from_layout_plan as _active_page_offsets_from_layout_plan,
    visible_lines_from_layout_plan as _visible_lines_from_layout_plan,
)
from krok_helper.subtitle_render.engine.layout.line.style import (
    entry_animation_ms as _entry_animation_ms,
    exit_animation_ms as _exit_animation_ms,
    lane_count as _lane_count,
    layout_style_for_line as _layout_style_for_line,
    line_end_ms as _line_end_ms,
    line_start_ms as _line_start_ms,
    row_count_resolver as _row_count_resolver,
    style_for_line as _style_for_line,
    style_for_line_display_window as _style_for_line_display_window,
)
from krok_helper.subtitle_render.engine.layout.page.pagination import (
    line_center_override as _line_center_override,
    renderable_page_lines as _renderable_page_lines,
    renderable_page_map as _renderable_page_map,
)
from krok_helper.subtitle_render.engine.layout.line.geometry import (
    line_has_role_labels as _line_has_role_labels,
)
from krok_helper.subtitle_render.engine.layout.display.signal import (
    display_style_for_signal_window as _display_style_for_signal_window,
    lit_signal_active as _lit_signal_active,
    lit_signal_head_context as _lit_signal_head_context,
    resolve_signal_display_lines as _resolve_signal_display_lines,
    volume_signal_head_context as _volume_signal_head_context,
)
from krok_helper.subtitle_render.engine.ruby import (
    active_rubies_for_line as _active_rubies_for_line,
    effective_ruby_for_target as _effective_ruby_for_target,
    find_ruby_text_indices as _find_ruby_text_indices,
    find_ruby_text_span as _find_ruby_text_span,
    ruby_explicit_target_indices as _ruby_explicit_target_indices,
    ruby_owns_line as _ruby_owns_line,
    ruby_target_indices as _ruby_target_indices,
    ruby_target_x_range as _ruby_target_x_range,
    ruby_text_span_x_range as _ruby_text_span_x_range,
    ruby_time_indices as _ruby_time_indices,
    text_span_indices as _text_span_indices,
)
from krok_helper.subtitle_render.engine.ruby import (
    _RUBY_MEASURE_CACHE,
    _RUBY_UNIT_LAYOUT_CACHE,
    build_ruby_font as _build_ruby_font,
    build_ruby_font_for_text as _build_ruby_font_for_text,
    resolve_ruby_alignment as _resolve_ruby_alignment,
    ruby_font_size as _ruby_font_size,
    ruby_char_gaps as _ruby_char_gaps,
    ruby_interval_px as _ruby_interval_px,
    ruby_layout_draw_bounds as _ruby_layout_draw_bounds,
    ruby_layout_gap as _ruby_layout_gap,
    ruby_layout_left_offset as _ruby_layout_left_offset,
    ruby_layout_left_overhang as _ruby_layout_left_overhang,
    ruby_layout_origins as _ruby_layout_origins,
    ruby_layout_units as _ruby_layout_units,
    ruby_layout_width as _ruby_layout_width,
    ruby_scale as _ruby_scale,
    ruby_script_stroke_style as _ruby_script_stroke_style,
    ruby_style_for_target_indices as _ruby_style_for_target_indices,
    ruby_stroke2_enabled as _ruby_stroke2_enabled,
    ruby_stroke2_width as _ruby_stroke2_width,
    ruby_stroke2_width_value as _ruby_stroke2_width_value,
    ruby_stroke_width as _ruby_stroke_width,
    ruby_uses_main_font as _ruby_uses_main_font,
    ruby_unit_layouts as _ruby_unit_layouts,
    scaled_px as _scaled_px,
    scaled_signed_px as _scaled_signed_px,
)
from krok_helper.subtitle_render.engine.text import (
    build_font as _build_font,
    build_latin_font as _build_latin_font,
    embolden_glyph_path as _embolden_glyph_path,
    char_advance as _char_advance,
    char_layout_width as _char_layout_width,
    char_path_left_offset as _char_path_left_offset,
    clamp_weight as _clamp_weight,
    clear_char_metric_cache,
    is_emoji_text as _is_emoji_text,
    is_n3_latin_text as _is_n3_latin_text,
    latin_font_size as _latin_font_size,
    latin_font_weight as _latin_font_weight,
    letter_spacing as _letter_spacing,
    line_text_width as _line_text_width,
    make_font_for as _make_font_for,
    n3_char_box_descent as _n3_char_box_descent,
    n3_char_box_ascent as _n3_char_box_ascent,
    nicokara_char_geometry_left_offset as _nicokara_char_geometry_left_offset,
    nicokara_layout_width as _nicokara_layout_width,
    truncate_div as _truncate_div,
)
from krok_helper.subtitle_render.engine.text import (
    GlyphLayout as _GlyphLayout,
    TextLayout as _TextLayout,
    build_role_text_layout as _build_role_text_layout,
    build_text_layout as _build_text_layout,
    char_left_positions as _char_left_positions,
    main_script_stroke_style as _main_script_stroke_style,
    role_char_geometry_by_index as _role_char_geometry_by_index,
    style_for_role_in_layout as _style_for_role_in_layout,
)
from krok_helper.subtitle_render.engine.layout.line.qt_geometry import (
    resolved_char_intervals_for_line,
)
from krok_helper.subtitle_render.engine.layout.plan.page_offsets import (
    MeasuredPageLine,
    PageOffsetResolvers,
    clear_page_offset_cache,
    page_offsets_at_time,
    resolve_page_offset_windows,
)
from krok_helper.subtitle_render.engine.layout.display.schedule import (
    DisplayScheduleResolvers,
    collision_time_window_name as _collision_time_window_name,
    extend_page_display_boundary as _extend_page_display_boundary,
    resolve_display_schedule,
    resolve_visible_display_lines,
    resolve_display_windows,
)
from krok_helper.subtitle_render.engine.layout.display.resolver import (
    AnimationGuardPorts,
    CollisionLineGeometry,
    DisplayResolutionPorts,
    StyleDisplayResolutionPorts,
    apply_animation_time_guard,
    build_measured_collision_bands as _build_measured_collision_bands,
    clear_display_line_resolution_cache,
    collision_squeeze_pairs as _collision_squeeze_pairs,
    display_line_collision_time_window as _display_line_collision_time_window,
    display_line_compute_kwargs,
    display_line_static_collision_window as _display_line_static_collision_window,
    enforce_page_exit_order as _enforce_page_exit_order,
    fill_section_time_from_measurements as _fill_section_time_from_measurements,
    retime_measured_collision_bands as _retime_measured_collision_bands,
    resolve_display_lines_for_style,
    resolve_display_timing,
    secondary_displacement_squeeze_pairs as _resolve_secondary_displacement_pairs,
)
from krok_helper.subtitle_render.sources.guide_symbols import scaled_guide_symbol_path
from krok_helper.subtitle_render.n3.font_catalog import resolve_qt_font_family


# 横排 glyph run 层缓存：普通行与分色行都按连续同 style 的 run 烘焙。
# 每个 run 的「未唱」层（含 before-glow）、「已唱」主体层与 after-glow
# 各烘焙一次；逐帧只按扫光半平面 clip blit。
_TEXT_RUN_LAYER_CACHE = LayerCache(max_items=128)
_TEXT_RUN_COMPOSITOR = LayerCompositor(_TEXT_RUN_LAYER_CACHE)
# 行级布局缓存：_LineLayout（纯几何 + 字体资源）与 t_ms 无关，但此前每帧重算
# （full 场景约 30% paint 时间）。key = (整 track 值签名, display_style 值签名,
# 行索引, 画布尺寸, baseline/line_x/lane)——签名每帧从当前值重建（models 是可变
# dataclass、前端不调失效接口），track/style 就地改动下一帧自然 miss，不会取脏值。
# 行索引而非行内容进 key：SmartHorizon 的页定位用 `item is line` 身份判断，
# 值相同的两行也可能落在不同页。
# 一次排版会把每行的布局问上三遍，但三遍是分批扫全轨的：48 项装不下一条曲目，
# 等第二遍回到第一行时它早被挤掉了，长曲目命中率直接归零。按整轨都能留住来定容量。
_LINE_LAYOUT_CACHE = LayerCache(max_items=2048)
# Scratch buffers for N3-style opacity layers; see _paint_through_opacity_layer.
_OPACITY_LAYER_LOCAL = thread_local()


def _vertical_layer_enabled() -> bool:
    """竖排（縦書き）整条路径（主文本 + ruby）走 LayerCompositor + bake 缓存。

    默认开启：与横排一致地把 before/after/ruby 烘焙成位图缓存，逐帧只 blit + clip，
    省掉每帧重光栅化。``KROK_SUBTITLE_VERTICAL_LAYER=0`` 回退到旧的逐帧直绘路径
    （亦作像素一致性 A/B oracle）。
    """
    return os.environ.get("KROK_SUBTITLE_VERTICAL_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _horizontal_layer_enabled() -> bool:
    """横排主文本走 LayerCompositor + bake 缓存。

    默认开启；``KROK_SUBTITLE_HORIZONTAL_LAYER=0`` 保留同 layout 的矢量直绘
    oracle，供 direct-vs-bake 像素回归使用。
    """
    return os.environ.get("KROK_SUBTITLE_HORIZONTAL_LAYER", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def clear_before_layer_cache() -> None:
    """测试 / 调试用：把字幕层位图缓存全部丢掉。"""
    _clear_fill_caches()
    _TEXT_RUN_LAYER_CACHE.clear()
    _clear_horizontal_ruby_glow_cache()
    _clear_utopia_glow_cache()
    clear_char_metric_cache()
    _RUBY_MEASURE_CACHE.clear()
    _RUBY_UNIT_LAYOUT_CACHE.clear()
    _LINE_LAYOUT_CACHE.clear()
    clear_display_line_resolution_cache()
    clear_track_layout_plan_cache()
    clear_page_offset_cache()


from krok_helper.subtitle_render.engine.timing.timeline import (
    DisplayLine,
    assign_lanes,
    char_fill_ratio,
    compute_char_intervals,
    compute_display_lines,
    track_duration_ms,
)
from krok_helper.subtitle_render.engine.layout.page.plan import (
    resolve_page_plan,
)
from krok_helper.subtitle_render.engine.layout.page.placement import (
    LineVisualBand,
)
from krok_helper.subtitle_render.engine.layout.plan.model import (
    LineLayoutPlan,
    TrackLayoutPlan,
)
from krok_helper.subtitle_render.engine.layout.page.assignment import (
    apply_layout_to_page,
    assign_layout_to_all,
    auto_assign_layouts_by_page,
)
from krok_helper.subtitle_render.engine.render.core.animator import line_animation_state, scale_pudding
from krok_helper.subtitle_render.engine.render.effects.noise import (
    noise_level, paint_noise_layer,
)
from krok_helper.subtitle_render.engine.ruby.timing import (
    _main_text_ruby_progress_ratio,
    _main_text_ruby_progress_time_at_ratio,
    _reading_unit_progress_ratio,
    _ruby_main_text_slot_times,
    _ruby_progress_parts_and_intervals,
    _ruby_progress_ratio,
    _ruby_progress_time_at_ratio,
    _ruby_reading_boundaries,
    _ruby_reading_intervals,
    _ruby_reading_intervals_with_pauses,
    _ruby_reading_unit_progress_points,
    _ruby_reading_units,
    _ruby_utopia_reading_units_and_intervals,
    _ruby_utopia_visual_units,
    _ruby_visual_units_and_intervals,
    character_fill_ratio as _character_fill_ratio,
    is_utopia_group_marker as _is_utopia_group_marker,
    resolve_char_ruby_groups as _resolve_char_ruby_groups,
    ruby_for_char_index as _ruby_for_char_index,
    ruby_main_uses_base_timing as _ruby_main_uses_base_timing,
    utopia_main_group_for_index as _utopia_main_group_for_index,
    utopia_wipe_window_for_index as _utopia_wipe_window_for_index,
)
from krok_helper.subtitle_render.engine.render.core.raster_blur import (
    _blur_image,
    _gaussian_blur_image,
    _n3_gaussian_kernel_1d,
)
from krok_helper.subtitle_render.engine.render.effects.raster import (
    paint_transition_glow_halo as _paint_transition_glow_halo,
)

from krok_helper.subtitle_render.engine.render.elements.signal import (
    SignalLayoutMetrics as _SignalLayoutMetrics,
    SignalLineMeasurement,
    SignalLitGroup as _SignalLitGroup,
    VolumeSignalGeometry as _VolumeSignalGeometry,
    active_lit_indices as _resolve_active_lit_indices,
    inline_volume_geometry as _inline_volume_geometry,
    line_has_active_signal as _line_has_active_signal,
    lit_extinguish_transition_state as _lit_extinguish_transition_state,
    lit_transition_state as _lit_transition_state,
    paint_signal_lits as _paint_signal_lits_with_ports,
    resolve_signal_layers as _resolve_signal_layers_with_ports,
    resolve_signal_lit_groups as _resolve_signal_lit_groups,
    set_signal_auto_basis as _set_signal_auto_basis,
    shape_active_index_and_phase as _shape_active_index_and_phase,
    signal_layout_metrics as _signal_layout_metrics,
    signal_auto_basis as _signal_auto_basis,
    signal_lit_x as _signal_lit_x,
    signal_lit_y as _signal_lit_y,
    signal_local_x as _signal_local_x,
    signal_offset_x as _signal_offset_x,
    signal_stroke_extent as _signal_stroke_extent,
    volume_active_index_and_phase as _volume_active_index_and_phase,
    volume_flash_alpha as _volume_flash_alpha,
    volume_signal_column_rects as _volume_signal_column_rects,
    volume_signal_geometry as _volume_signal_geometry,
    volume_signal_state as _volume_signal_state,
    volume_style as _volume_style,
)
from krok_helper.subtitle_render.engine.render.elements.title import (
    TitleGlyphLayout as _TitleGlyphLayout,
    TitleOverlayLayout as _TitleOverlayLayout,
    TitleRenderPorts,
    build_title_font as _build_title_font,
    build_title_latin_font as _build_title_latin_font,
    layout_title_overlay as _layout_title_overlay,
    make_title_font_for as _make_title_font_for,
    make_title_overlay_layer as _make_title_overlay_layer,
    paint_title_text_stack as _paint_title_text_stack,
    paint_title_overlay as _paint_title_overlay_with_ports,
    title_block_origin as _title_block_origin,
)
from krok_helper.subtitle_render.engine.render.elements.horizontal import (
    BitmapGuideLayer as _HorizontalBitmapGuideLayer,
    BitmapGuidePorts,
    HORIZONTAL_GLYPH_LAYER_PORTS as _GLYPH_LAYER_PORTS,
    HORIZONTAL_RUBY_GLOW_CACHE as _RUBY_GLOW_CACHE,
    HORIZONTAL_RUBY_LAYER_PORTS as _RUBY_LAYER_PORTS,
    LayerStackPorts,
    TransitionLayerStackPorts,
    GlyphRunAfterGlowLayer as _HorizontalGlyphRunAfterGlowLayer,
    GlyphRunBeforeGlowLayer as _HorizontalGlyphRunBeforeGlowLayer,
    GlyphRunGroupedGlowLayer as _HorizontalGlyphRunGroupedGlowLayer,
    GlyphRunLayer as _HorizontalGlyphRunLayer,
    GlyphRunSplitGlowLayer as _HorizontalGlyphRunSplitGlowLayer,
    ScopeBoundsLayer as _ScopeBoundsLayer,
    UTOPIA_RUN_GLOW_CACHE as _RUN_GLOW_CACHE,
    CHAR_FADE_IN_TIME_MS as _CHAR_FADE_IN_TIME_MS,
    CHAR_FADE_INTRO_DELAY_MS as _CHAR_FADE_INTRO_DELAY_MS,
    CHAR_FADE_OUT_TIME_MS as _CHAR_FADE_OUT_TIME_MS,
    FillSegment as _FillSegment,
    HorizontalLayoutPorts,
    LineCharTransition as _LineCharTransition,
    LineLayout as _LineLayout,
    RubyLayout as _RubyLayout,
    RubyGlowLayer as _HorizontalRubyGlowLayer,
    RubyLayoutPorts,
    RubyStackPorts,
    RubySplitGlowLayer as _HorizontalRubySplitGlowLayer,
    RubyTextLayer as _HorizontalRubyTextLayer,
    RubyWipeSegment as _RubyWipeSegment,
    SayatooLineLayout as _SayatooLineLayout,
    ScanlineParams as _ScanlineParams,
    after_glow_loose_clip_rect as _after_glow_loose_clip_rect,
    after_glow_source_clip_rect as _after_glow_source_clip_rect,
    afterglow_strip_enabled as _afterglow_strip_enabled,
    adjust_fill_release_edges as _adjust_fill_release_edges,
    build_glyph_run_after_glow_layer as _build_glyph_run_after_glow_layer,
    build_glyph_run_glow_layer as _build_glyph_run_glow_layer,
    build_glyph_run_layer as _build_glyph_run_layer,
    build_ruby_glow_layer as _build_ruby_glow_layer,
    build_ruby_text_layer as _build_ruby_text_layer,
    blit_cached_run_glow as _blit_cached_run_glow,
    blit_cached_ruby_glow as _blit_cached_ruby_glow,
    blit_tinted_run_glow_mask as _blit_tinted_run_glow_mask,
    char_fade_opacity as _char_fade_opacity,
    char_drip_char_transform as _char_drip_char_transform,
    character_scale_origin as _character_scale_origin,
    character_transform as _character_transform,
    line_char_transition_context as _line_char_transition_context,
    aligned_x0 as _aligned_x0,
    bitmap_guide_anchor_descent as _bitmap_guide_anchor_descent,
    bitmap_guide_band_for_glyph as _horizontal_bitmap_guide_band_for_glyph,
    bitmap_guide_band_for_segments as _horizontal_bitmap_guide_band_for_segments,
    bitmap_guide_glyphs as _bitmap_guide_glyphs,
    bitmap_guide_is_no_wipe as _bitmap_guide_is_no_wipe,
    bitmap_guide_target_rect as _horizontal_bitmap_guide_target_rect,
    bottom_short_page_alignment as _bottom_short_page_alignment,
    before_glow_source_clip_rect as _before_glow_source_clip_rect,
    char_transition_layer_stack as _build_char_transition_layer_stack,
    clear_horizontal_ruby_glow_cache as _clear_horizontal_ruby_glow_cache,
    clear_utopia_glow_cache as _clear_utopia_glow_cache,
    clamp_role_baseline_y as _clamp_role_baseline_y,
    glyph_is_bitmap_guide as _glyph_is_bitmap_guide,
    glyph_path as _glyph_path,
    glyph_run_path as _glyph_run_path,
    glyph_run_rect as _glyph_run_rect,
    glyph_run_signature as _glyph_run_signature,
    glyph_run_after_glow_key as _glyph_run_after_glow_key,
    glyph_run_layer_key as _glyph_run_layer_key,
    glyph_run_can_combine_split_glow as _glyph_run_can_combine_split_glow,
    glyph_run_needs_after_glow as _glyph_run_needs_after_glow,
    glyph_run_needs_before_glow_split as _glyph_run_needs_before_glow_split,
    get_or_build_run_glow as _get_or_build_run_glow,
    get_or_build_run_glow_mask as _get_or_build_run_glow_mask,
    get_or_build_ruby_glow as _get_or_build_ruby_glow,
    glyph_runs as _glyph_runs,
    glyph_runs_for_indices as _glyph_runs_for_indices,
    fixed_line_geometry as _fixed_line_geometry,
    fill_clip_band as _fill_clip_band,
    fill_clip_band_for_glyphs as _fill_clip_band_for_glyphs,
    fill_clip_band_for_indices as _fill_clip_band_for_indices,
    fill_extent_end as _fill_extent_end,
    fill_extent_left as _fill_extent_left,
    fill_extent_start as _fill_extent_start,
    main_scanline_front as _main_scanline_front,
    map_front_through_transform as _map_scanline_front,
    paint_scanline_strip as _paint_scanline_strip,
    paint_scanline_column as _paint_scanline_column,
    scanline_params_for_style as _scanline_params_for_style,
    lane_alignment as _lane_alignment,
    karaoke_fill_segments as _build_horizontal_karaoke_fill_segments,
    layout_page_lines as _layout_page_lines,
    layout_line_uncached as _build_horizontal_line_uncached,
    layout_plain_line as _build_horizontal_plain_line,
    layout_role_line as _build_horizontal_role_line,
    layout_rubies as _build_horizontal_ruby_layouts,
    measure_display_line_horizontal_bounds,
    line_total_width as _line_total_width,
    horizontal_after_clip_rect as _horizontal_after_clip_rect,
    horizontal_before_clip_rect as _horizontal_before_clip_rect,
    inflate_rect as _inflate_rect,
    karaoke_glow_states_differ as _karaoke_glow_states_differ,
    karaoke_state_uses_image as _karaoke_state_uses_image,
    line_lane_alignment as _line_lane_alignment,
    line_layer_stack as _build_horizontal_line_layer_stack,
    n3_smart_font_size as _n3_smart_font_size,
    n3_char_wipe_ranges_by_index as _n3_char_wipe_ranges_by_index,
    n3_main_fill_rect as _n3_main_fill_rect,
    n3_following_wipe_band as _n3_following_wipe_band,
    n3_transformed_wipe_span as _n3_transformed_wipe_span,
    n3_ruby_fill_rect as _n3_ruby_fill_rect,
    paint_ruby_karaoke_fragment as _paint_ruby_karaoke_fragment,
    paint_glyph_run_after_glow_direct as _paint_glyph_run_after_glow_direct,
    paint_glyph_run_direct as _paint_glyph_run_direct,
    paint_line_direct as _paint_horizontal_line_direct,
    paint_bitmap_guide_glyph as _paint_horizontal_bitmap_guide_glyph,
    paint_bitmap_guide_glyphs as _paint_horizontal_bitmap_guide_glyphs,
    paint_bitmap_guide_transition_glyph as _paint_horizontal_bitmap_guide_transition_glyph,
    paint_cached_run_glow_source_wipe as _paint_cached_run_glow_source_wipe,
    paint_cached_run_split_glow_source_wipe as _paint_cached_run_split_glow_source_wipe,
    paint_char_karaoke_stack as _paint_char_karaoke_stack,
    paint_full_glow_source_wipe as _paint_full_glow_source_wipe,
    paint_glyph_run_after_glow_wipe as _paint_glyph_run_after_glow_wipe,
    paint_glyph_run_before_glow_direct as _paint_glyph_run_before_glow_direct,
    paint_glyph_run_combined_glow as _paint_glyph_run_combined_glow,
    offset_fill_segments as _offset_fill_segments,
    resolve_line_x as _resolve_line_x,
    resolve_line_x_smart as _resolve_line_x_smart,
    resolve_role_baseline_y as _resolve_role_baseline_y,
    relative_fill_rect_signature as _relative_fill_rect_signature,
    resolve_baseline_y as _resolve_baseline_y,
    resolve_display_baselines as _resolve_display_baselines,
    role_char_ink_ranges_by_index as _role_char_ink_ranges_by_index,
    role_glyphs_by_index as _role_glyphs_by_index,
    role_visual_text_padding as _role_visual_text_padding,
    role_ruby_vertical_extra as _role_ruby_vertical_extra,
    row_layout_params as _row_layout_params,
    run_fill_complete as _run_fill_complete,
    smart_horizontal_dx as _smart_horizontal_dx,
    segment_fill_ratio as _segment_fill_ratio,
    segment_wipe_band_at as _segment_wipe_band_at,
    segment_wipe_edges as _segment_wipe_edges,
    segment_wipe_times as _segment_wipe_times,
    spin_flip_skew as _spin_flip_skew,
    spin_flip_char_transform as _spin_flip_char_transform,
    ruby_after_clip_rect as _ruby_after_clip_rect,
    ruby_after_clip_rect_at_time as _ruby_after_clip_rect_at_time,
    ruby_before_clip_rect_at_time as _ruby_before_clip_rect_at_time,
    ruby_glow_layer_key as _ruby_glow_layer_key,
    ruby_glow_can_combine_split as _ruby_glow_can_combine_split,
    ruby_glow_states_differ as _ruby_glow_states_differ,
    ruby_glow_layers as _build_horizontal_ruby_glow_layers,
    ruby_front_is_moving as _ruby_front_is_moving,
    ruby_horizontal_gradient_rect_signature as _ruby_horizontal_gradient_rect_signature,
    ruby_segment_wipe_state as _ruby_segment_wipe_state,
    ruby_text_path_and_rect as _ruby_text_path_and_rect,
    ruby_text_rect as _ruby_text_rect,
    ruby_text_layers as _build_horizontal_ruby_text_layers,
    ruby_text_layer_key as _ruby_text_layer_key,
    ruby_wipe_geometry as _ruby_wipe_geometry,
    ruby_wipe_state as _ruby_wipe_state,
    ruby_layer_stack as _build_horizontal_ruby_layer_stack,
    text_glyph_runs as _text_glyph_runs,
    transition_char_state as _transition_char_state,
    transition_char_glow as _transition_char_glow,
    utopia_glow_cache_enabled as _glow_cache_enabled,
    utopia_main_scope_layers as _utopia_main_scope_layers,
    utopia_following_done_time as _utopia_following_done_time,
    utopia_ruby_scope_layers as _utopia_ruby_scope_layers,
    utopia_ruby_scope_rect as _utopia_ruby_scope_rect,
    utopia_scope_id as _utopia_scope_id,
)
from krok_helper.subtitle_render.engine.render.elements.horizontal.positioning import horizontal_ink_anchor as _horizontal_ink_anchor
from krok_helper.subtitle_render.engine.text.layout import positioned_glyph_path as _positioned_glyph_path
from krok_helper.subtitle_render.engine.render.elements.horizontal.layout import (
    lower_annotation_ink_rect as _lower_annotation_ink_rect,
)
from krok_helper.subtitle_render.engine.render.elements.scanline_image import (
    paint_scanline_image as _paint_scanline_image,
)
from krok_helper.subtitle_render.domain.timing import (
    EXIT_GEO_ANIMS as _EXIT_GEO_ANIMS,
)
from krok_helper.subtitle_render.engine.render.elements.vertical import (
    VerticalCachePorts,
    VerticalLayerPorts,
    VerticalLineLayout as _VerticalLineLayout,
    VerticalProgressPorts,
    VerticalRasterPorts,
    VerticalRubyPorts,
    layout_vertical_line as _layout_vertical_line,
    paint_line_vertical_direct as _paint_line_vertical_direct_with_ports,
    paint_line_vertical_layers as _paint_line_vertical_layers_with_ports,
    paint_rubies_vertical as _paint_rubies_vertical_with_ports,
    resolve_vertical_columns as _resolve_vertical_columns,
    resolve_vertical_top as _resolve_vertical_top,
    vertical_after_clip_rect as _vertical_after_clip_rect,
    vertical_after_clip_pad as _vertical_after_clip_pad_with_ports,
    vertical_before_clip_rect as _vertical_before_clip_rect,
    vertical_before_clip_pad as _vertical_before_clip_pad_with_ports,
    vertical_cell_width as _vertical_cell_width,
    vertical_glyph_offset as _vertical_glyph_offset,
    vertical_glyph_path as _vertical_glyph_path,
    vertical_fill_band as _vertical_fill_band_with_ports,
    vertical_orientation as _vertical_orientation,
    vertical_main_path_signature as _vertical_main_path_sig,
    vertical_layer_stack as _vertical_layer_stack_with_ports,
    vertical_ruby_allowance as _vertical_ruby_allowance,
)
from krok_helper.subtitle_render.engine.render.elements.band import (
    band_rect as _band_rect,
    band_spec as _band_spec,
    paint_band as _paint_band,
)
from krok_helper.subtitle_render.engine.style.style_semantics import (
    effective_karaoke_colors as _effective_karaoke_colors,
    effective_ruby_karaoke_colors as _effective_ruby_karaoke_colors,
    legacy_after_text_fill as _legacy_after_text_fill,
    solid_fill as _solid_fill,
    style_for_role as _style_for_role,
)
from krok_helper.subtitle_render.engine.style.title_semantics import (
    resolve_title_overlay,
    resolve_title_role_overlay as _resolve_title_role_overlay,
    resolve_title_text as _resolve_title_text,
    title_layout_source as _title_layout_source,
    title_overlay_opacity as _title_overlay_opacity,
    title_overlay_phase as _title_overlay_phase,
    title_show_specs as _title_show_specs,
    title_show_window as _title_show_window,
)
from krok_helper.subtitle_render.domain.paint import (
    KaraokeColors,
    PaintFill,
)
from krok_helper.subtitle_render.domain.timing import (
    GuideSymbol,
    RubyAnnotation,
    TimingChar,
    TimingLine,
    TimingTrack,
)
from krok_helper.subtitle_render.domain.models import (
    Style,
    TitleOverlay,
    effective_karaoke_animation,
    effective_karaoke_scanline,
    resolve_lit_appearance,
    style_for_track,
    style_with_output_scanline,
    style_with_output_signal_offsets,
)


def _resolve_visible_content(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    duration_ms: Optional[int] = None,
    logical_w: int | None = None,
    logical_h: int | None = None,
    roll_shift_ms: int = 0,
):
    """计算某帧的可见内容元组：``(track_t_ms, display_style, display_lines,
    signal_lines, title_states)``。``title_states`` 为当前帧可见的
    ``(TitleOverlay, opacity)`` 条目对（多标题，按条目列表顺序）。

    :func:`paint_frame_to_painter` 的早退判断与 :func:`frame_has_content` 共用本函数，
    保证"是否有可见内容"两处口径一致（A4 空帧短路用）。
    """
    resolved = _resolve_visible_content_with_plan(
        track,
        t_ms,
        style,
        duration_ms=duration_ms,
        logical_w=logical_w,
        logical_h=logical_h,
        roll_shift_ms=roll_shift_ms,
    )
    return resolved[:5]


def _resolve_visible_content_with_plan(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    duration_ms: Optional[int] = None,
    logical_w: int | None = None,
    logical_h: int | None = None,
    roll_shift_ms: int = 0,
):
    """Resolve visible content and retain its shared dual-line layout plan.

    每轨入口的按轴样式解析点：主轨 / 跟随副轨拿到原全局 style 对象，
    非跟随副轨拿到 ``with_timing`` 叠加后的 effective style；本函数内
    之后的全部阶段（偏移、显示窗、布局计划、信号、绘制样式）只用这一份。

    ``roll_shift_ms``：前黑开启时的歌词展示层整体后移量（标题不受影响，
    标题窗口本身就是展示坐标）。GPU 侧经 style payload 的
    ``timing_offset_ms`` 平移实现同一口径（见 ``build_render_ir``）。
    """
    style = style_for_track(style, track)
    # 入场/信号窗口的钳制下界随前黑偏移放宽（schedule 侧消费）。
    with roll_shift_scope(roll_shift_ms):
        return _resolve_visible_content_with_plan_inner(
            track, t_ms, style, roll_shift_ms=roll_shift_ms,
            duration_ms=duration_ms, logical_w=logical_w, logical_h=logical_h,
        )


def _resolve_visible_content_with_plan_inner(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    roll_shift_ms: int = 0,
    duration_ms: Optional[int] = None,
    logical_w: int | None = None,
    logical_h: int | None = None,
):
    track_t_ms = _effective_track_time_ms(track, t_ms - roll_shift_ms, style)
    display_style = _display_style_for_signal_window(style)
    layout_plan: TrackLayoutPlan | None = None
    if display_style.dual_line_layout:
        layout_plan = build_track_layout_plan(
            track,
            display_style,
            logical_w=logical_w,
            logical_h=logical_h,
        )
        display_lines = _visible_lines_from_layout_plan(layout_plan, track_t_ms)
    else:
        # Single-line mode deliberately selects one best live/lead/tail line
        # when authored windows overlap; that policy is frame-dependent and is
        # kept separate from the frame-independent track plan.
        display_lines = _visible_lines_for_style(
            track,
            track_t_ms,
            display_style,
            logical_w=logical_w,
            logical_h=logical_h,
        )
    signal_lines = _signal_display_lines_for_style(
        track,
        track_t_ms,
        display_style,
        logical_w=logical_w,
        logical_h=logical_h,
    )
    # Lyrics follow the track/global offset; the project title does not. N3
    # anchors title show times to the background movie timeline.
    title_states = tuple(
        (overlay, opacity)
        for overlay in style.title_overlays
        if (opacity := _title_overlay_opacity(
            overlay, track, t_ms, duration_ms=duration_ms
        )) > 0.0
    )
    return (
        track_t_ms,
        display_style,
        display_lines,
        signal_lines,
        title_states,
        layout_plan,
    )


def _frame_title_vertical_bounds(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    track_t_ms: int,
    style: Style,
    overlay: TitleOverlay,
    opacity: float,
) -> tuple[int, int] | None:
    if "crystal_shatter" in (overlay.entry_effect, overlay.exit_effect) and opacity < 1.0:
        # 碎片可以飞出原字框，保守覆盖这一帧以免裁切。
        return 0, logical_h - 1
    resolved_title = resolve_title_overlay(style, overlay)
    title_layout = _layout_title_overlay(
        logical_w,
        logical_h,
        track,
        resolved_title,
        style=style,
    )
    if title_layout is None:
        return None
    return _TEXT_RUN_COMPOSITOR.vertical_bounds(
        LayerContext(
            t_ms=track_t_ms,
            logical_w=logical_w,
            logical_h=logical_h,
        ),
        [
            _make_title_overlay_layer(
                title_layout,
                resolved_title,
                opacity,
                ports=_TITLE_RENDER_PORTS,
            )
        ],
    )


def _frame_analysis_ports() -> FrameAnalysisPorts:
    """Bind frame queries to the current Painter adapters."""

    return FrameAnalysisPorts(
        resolve_visible_content=_resolve_visible_content,
        subtitle_vertical_bounds=_subtitle_lines_vertical_bounds,
        title_vertical_bounds=_frame_title_vertical_bounds,
    )


def _register_section_edge_contexts(
    track: Optional[TimingTrack],
    style: Style,
    extra_tracks: Optional[list[TimingTrack]],
) -> None:
    """为帧分析涉及的全部轨道注册段边缘页标记（含副字幕源）。

    每轨用各自的按轴样式注册，段边缘页判定与该轨实际生效的时间字段
    保持一致（防止主轴时间策略经标记泄漏到副轴）。
    """

    for entry in (track, *(extra_tracks or ())):
        if entry is not None:
            _section_edge_context(entry, style_for_track(style, entry))


def frame_has_content(
    track: Optional[TimingTrack],
    t_ms: int,
    style: Style,
    extra_tracks: Optional[list[TimingTrack]] = None,
    *,
    duration_ms: Optional[int] = None,
    logical_w: int | None = None,
    logical_h: int | None = None,
    roll_shift_ms: int = 0,
) -> bool:
    """该帧是否会画出任何字幕内容（行 / 信号 / 标题）。

    用于导出 / 预览的"空帧短路"：返回 ``False`` 时可直接写全透明帧，省去
    ``fill`` + 光栅化 + 字节拷贝。与 :func:`paint_frame_to_painter` 的早退条件同源。

    ``extra_tracks``：副字幕源（N3 多歌词文件，如コーラス轨）；任一轨有内容即为真。
    标题只随主轨。
    """
    return _analyze_frame_has_content(
        track,
        t_ms,
        style,
        extra_tracks,
        duration_ms=duration_ms,
        logical_w=logical_w,
        logical_h=logical_h,
        roll_shift_ms=roll_shift_ms,
        ports=_frame_analysis_ports(),
    )


def frame_content_intervals(
    logical_w: int,
    logical_h: int,
    track: Optional[TimingTrack],
    t_ms: int,
    style: Style,
    extra_tracks: Optional[list[TimingTrack]] = None,
    *,
    duration_ms: Optional[int] = None,
    roll_shift_ms: int = 0,
) -> list[tuple[int, int]] | None:
    """Return per-source (lyric / title) vertical content intervals, **unmerged**.

    Each entry is a clamped ``(top, bottom)`` for one content group (the lyric +
    signal group, and the title overlay group).  Disjoint groups stay separate so
    the export pipeline can pack them into multiple strips (A2 方案 B).  Returns
    ``None`` for paths not yet migrated to layer bounds (竖排 / viewport 旋转 /
    逐字 transition)，调用方应回退到整帧 / alpha 扫描。
    """
    # 边界测量会在本函数内重新逐行解析样式（无外层 pass 时拿不到段边缘页
    # 替换），这里统一包一层 pass 并注册标记，保证与绘制同一套结果。
    with layout_pass():
        _register_section_edge_contexts(track, style, extra_tracks)
        # 边界含信号层：灯/柱尺寸必须与绘制同基准（主轨最高频角色方案），
        # 否则导出裁条按旧尺寸裁切会把 auto 档灯组裁掉一截。
        _set_signal_auto_basis(style, track)
        return _analyze_frame_content_intervals(
            logical_w,
            logical_h,
            track,
            t_ms,
            style,
            extra_tracks,
            duration_ms=duration_ms,
            roll_shift_ms=roll_shift_ms,
            ports=_frame_analysis_ports(),
        )


def frame_vertical_bounds(
    logical_w: int,
    logical_h: int,
    track: Optional[TimingTrack],
    t_ms: int,
    style: Style,
    extra_tracks: Optional[list[TimingTrack]] = None,
    *,
    duration_ms: Optional[int] = None,
    roll_shift_ms: int = 0,
) -> tuple[int, int] | None:
    """Return conservative vertical content bounds (union) for the current frame.

    This is the P1.b layer-bounds query used by export strip selection and
    preview dirty updates.  It deliberately returns ``None`` for render paths
    that have not migrated to layer bounds yet; callers should then fall back to
    the existing pixel scan / full repaint path.
    """
    with layout_pass():
        _register_section_edge_contexts(track, style, extra_tracks)
        # 同 frame_content_intervals：边界与绘制共用信号尺寸基准。
        _set_signal_auto_basis(style, track)
        return _analyze_frame_vertical_bounds(
            logical_w,
            logical_h,
            track,
            t_ms,
            style,
            extra_tracks,
            duration_ms=duration_ms,
            roll_shift_ms=roll_shift_ms,
            ports=_frame_analysis_ports(),
        )


def paint_frame(
    image: QImage,
    track: Optional[TimingTrack],
    t_ms: int,
    style: Style,
    extra_tracks: Optional[list[TimingTrack]] = None,
    *,
    duration_ms: Optional[int] = None,
    roll_shift_ms: int = 0,
) -> QImage:
    """把 ``track`` 在 ``t_ms`` 时刻的活跃行渲染到 ``image``（原地修改）。

    若无活跃行则不画任何字（image 不变）。返回同一个 image 以便链式调用。
    ``extra_tracks`` 为副字幕源（N3 多歌词文件），在主轨之上依次叠绘。
    """
    painter = QPainter(image)
    try:
        # QImage 上 setDevicePixelRatio 后，QPainter 在该 image 上的坐标系
        # 自动按 dpr 缩放——绘制坐标用"逻辑像素"，而 image.width()/height()
        # 返回的是物理像素。这里取逻辑尺寸，让上层布局算居中等都按屏幕
        # 实际可见尺寸来。
        dpr = image.devicePixelRatioF() or 1.0
        logical_w = max(int(round(image.width() / dpr)), 1)
        logical_h = max(int(round(image.height() / dpr)), 1)
        paint_frame_to_painter(
            painter,
            logical_w,
            logical_h,
            track,
            t_ms,
            style,
            extra_tracks,
            duration_ms=duration_ms,
            roll_shift_ms=roll_shift_ms,
        )
    finally:
        painter.end()
    return image


def paint_frame_to_painter(
    painter: QPainter,
    logical_w: int,
    logical_h: int,
    track: Optional[TimingTrack],
    t_ms: int,
    style: Style,
    extra_tracks: Optional[list[TimingTrack]] = None,
    *,
    duration_ms: Optional[int] = None,
    roll_shift_ms: int = 0,
) -> None:
    """把当前字幕帧直接绘制到已打开的 ``QPainter``。

    ``logical_w`` / ``logical_h`` 使用 Qt 逻辑像素；调用方负责先绘制背景。

    ``extra_tracks``：副字幕源（对标 N3 ``SourceLyricsInfos`` 多歌词文件，
    如コーラス轨）。每轨独立分页 / 分 lane / 计算显示窗口，依次叠绘到同一帧；
    标题 overlay 只随主轨绘制一次。

    ``roll_shift_ms``：前黑开启时的歌词展示层整体后移量（标题时间戳本身
    已随前黑数据级平移，不在此重复偏移）。
    """
    # 扫字线像素字段与指示灯/音量柱偏移存储恒为 1080 基准,绘制入口一次
    # 性换算成当前输出高度下的实画值;深处的各消费点继续直读画布值。
    from krok_helper.subtitle_render.engine.ruby.lower import snapshot_lower_romaji_options
    style = snapshot_lower_romaji_options(style)
    style = style_with_output_signal_offsets(
        style_with_output_scanline(style, logical_h), logical_h
    )
    with layout_pass():
        # 「跟随字体」大小推导基准（主轨信号宿主行最高频首角色方案）在
        # 区间顶部登记一次，深处的信号布局/绘制物化点经 _signal_auto_basis
        # 取同一份；主轨恒为本函数的 track 参数——native IR 只物化一份基准
        # 值给全部字幕源，CPU 侧副轨也必须用主轨基准，两后端才会一致。
        _set_signal_auto_basis(style, track)
        if track is not None:
            _paint_track_to_painter(
                painter,
                logical_w,
                logical_h,
                track,
                t_ms,
                style,
                draw_title=True,
                duration_ms=duration_ms,
                roll_shift_ms=roll_shift_ms,
            )
        for extra in extra_tracks or ():
            _paint_track_to_painter(
                painter,
                logical_w,
                logical_h,
                extra,
                t_ms,
                style,
                draw_title=False,
                roll_shift_ms=roll_shift_ms,
            )


def _paint_track_to_painter(
    painter: QPainter,
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    draw_title: bool,
    duration_ms: Optional[int] = None,
    roll_shift_ms: int = 0,
) -> None:
    (
        track_t_ms,
        display_style,
        display_lines,
        signal_lines,
        title_states,
        layout_plan,
    ) = _resolve_visible_content_with_plan(
            track,
            t_ms,
            style,
            duration_ms=duration_ms if draw_title else None,
            logical_w=logical_w,
            logical_h=logical_h,
            roll_shift_ms=roll_shift_ms,
    )
    if not draw_title:
        title_states = ()
    tail_items = _exit_particle_tail_items(
        display_style, layout_plan, display_lines, track_t_ms
    )
    prelude_items = _entry_particle_prelude_items(
        display_style, layout_plan, display_lines, track_t_ms
    )
    if (
        not display_lines
        and not signal_lines
        and not title_states
        and not tail_items
        and not prelude_items
    ):
        return

    # 标题字幕 overlay（B7）：静态文字，画在屏幕坐标系（不随「视图」变换 / 行布局），
    # 外观由各条目引用的配色方案与布局解析。**钉在最下层**——先画标题，本轨歌词与
    # 随后叠绘的副字幕源都压在它之上（GPU 侧对应 compositeOrder 最小）；多条目按
    # 列表顺序依次叠放。
    for overlay, opacity in title_states:
        crystal_in = overlay.entry_effect == "crystal_shatter"
        crystal_out = overlay.exit_effect == "crystal_shatter"
        if crystal_in or crystal_out:
            _, enter_alpha, leave_phase = _title_overlay_phase(overlay, track, t_ms, duration_ms=duration_ms)
            # 短窗口两端可能重叠。取碎裂更深的一端，普通淡变仍独立作用于底图。
            phase = max(1.0 - enter_alpha if crystal_in else 0.0, leave_phase if crystal_out else 0.0)
            if phase > 0:
                layer_alpha = min(1.0 if crystal_in else enter_alpha, 1.0 if crystal_out else 1.0 - leave_phase)
                title = resolve_title_overlay(style, overlay)

                def draw_title_layer(target: QPainter) -> None:
                    _paint_title_overlay(
                        target, logical_w, logical_h, track, style, overlay, layer_alpha, track_t_ms
                    )

                paint_visual_exit_layer(painter, draw_title_layer, "crystal_shatter", phase, title.font_size_px)
                continue
        _paint_title_overlay(
            painter, logical_w, logical_h, track, style, overlay, opacity, track_t_ms
        )

    painter.save()
    try:
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        _apply_viewport_transform(painter, logical_w, logical_h, display_style)
        # 竖排时 baselines 字典里存的是每 lane 的「列中心 x」，横排时存基线 y；
        # 含义由 style.vertical 区分，_paint_line_static 据此走对应几何。
        line_plans = (
            {id(item.line): item for item in layout_plan.lines}
            if layout_plan is not None
            else {}
        )
        if display_style.vertical:
            baselines = _resolve_vertical_columns(logical_w, track, display_lines, display_style)
            line_layouts = {}
            per_line_axes = {
                id(display_line.line): _resolve_vertical_columns(
                    logical_w,
                    track,
                    [display_line],
                    (
                        line_plans[id(display_line.line)].layout_style
                        if id(display_line.line) in line_plans
                        else _style_for_line(display_style, display_line.line)
                    ),
                ).get(display_line.lane)
                for display_line in display_lines
            }
        else:
            baselines = (
                _resolve_display_baselines(logical_h, track, display_lines, display_style)
                if display_lines
                else {}
            )
            line_layouts = _resolve_sayatoo_line_layouts(
                logical_w,
                logical_h,
                track,
                display_lines,
                baselines,
                track_t_ms,
                display_style,
            )
            per_line_axes = {}
        layout_cache_sig = (
            _layout_cache_sig(track, display_style) if display_lines else None
        )
        track_offsets = (
            _active_page_offsets_from_layout_plan(layout_plan, track_t_ms)
            if layout_plan is not None
            else resolved_page_offsets_for_style(
                logical_w, logical_h, track, display_style, t_ms=track_t_ms
            )
        )
        line_offsets = {
            id(line): track_offsets.get(index, (0.0, 0.0))
            for index, line in enumerate(track.lines)
        }
        # 两遍绘制的第一遍：先铺完所有行背景带，再画字。带子按上下边距可能
        # 高过行距，逐行随字画会让下一行的带子盖住上一行的文字。
        _paint_line_bands(
            painter,
            logical_w,
            logical_h,
            track,
            display_lines,
            track_t_ms,
            display_style,
            line_plans=line_plans,
            line_layouts=line_layouts,
            baselines=baselines,
            per_line_axes=per_line_axes,
            line_offsets=line_offsets,
            layout_cache_sig=layout_cache_sig,
        )
        for display_line in display_lines:
            line_plan = line_plans.get(id(display_line.line))
            line_layout = line_layouts.get(id(display_line.line))
            # 角色混排行同样消费 union 的 text_x：音量柱参与行宽布局时文字
            # 右移让位，否则柱体按 union 框放置会压住独立锚定的正文前几个字。
            line_x = line_layout.text_x if line_layout is not None else None
            offset_x, offset_y = line_offsets.get(
                id(display_line.line), (0.0, 0.0)
            )
            painter.save()
            try:
                if offset_x or offset_y:
                    painter.translate(offset_x, offset_y)
                _paint_line(
                    painter,
                    logical_w,
                    logical_h,
                    track,
                    display_line.line,
                    track_t_ms,
                    display_style,
                    baseline_y=(
                        per_line_axes.get(id(display_line.line))
                        if display_style.vertical
                        else line_layout.baseline_y
                        if line_layout is not None
                        else baselines.get(
                            display_line.lane,
                            next(iter(baselines.values()), logical_h // 2),
                        )
                    ),
                    line_x=line_x,
                    lane=display_line.lane if display_style.dual_line_layout else None,
                    display_start_ms=display_line.display_start_ms,
                    display_end_ms=display_line.display_end_ms,
                    layout_cache_sig=layout_cache_sig,
                    resolved_style=(
                        line_plan.animation_style if line_plan is not None else None
                    ),
                    line_plan=line_plan,
                )
            finally:
                painter.restore()
        # 入场粒子预演（分离口径）：显示窗尚未开始的行，入场粒子已按
        # 提前量开始播放——此处只画粒子，文字仍按原窗口渐显。
        particle_only_kwargs = {
            "baselines": baselines if not display_style.vertical else {},
            "layout_cache_sig": layout_cache_sig,
        }
        _paint_particle_only_items(
            painter,
            logical_w,
            logical_h,
            track,
            display_style,
            track_t_ms,
            prelude_items,
            **particle_only_kwargs,
        )
        # 退场粒子尾奏（分离口径）：行窗已结束的行在此续播标准寿命粒子。
        _paint_particle_only_items(
            painter,
            logical_w,
            logical_h,
            track,
            display_style,
            track_t_ms,
            tail_items,
            **particle_only_kwargs,
        )
        if not display_style.vertical and signal_lines:
            _paint_signal_lits(
                painter,
                logical_w,
                logical_h,
                track,
                signal_lines,
                baselines,
                track_t_ms,
                display_style,
                line_layouts=line_layouts,
                line_offsets=line_offsets,
                line_animations=_signal_line_animations(
                    display_style,
                    signal_lines,
                    track_t_ms,
                    line_plans,
                ),
                line_entry_animations=_signal_line_animations(
                    display_style,
                    signal_lines,
                    track_t_ms,
                    line_plans,
                    entry_only=True,
                ),
            )
    finally:
        painter.restore()


# ---------------------------------------------------------------------------
# 标题字幕 overlay（B7）
# ---------------------------------------------------------------------------


def _paint_title_overlay(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    style: Style,
    overlay: TitleOverlay,
    opacity: float,
    t_ms: int = 0,
) -> None:
    _paint_title_overlay_with_ports(
        painter,
        img_w,
        img_h,
        track,
        style,
        overlay,
        opacity,
        compositor=_TEXT_RUN_COMPOSITOR,
        t_ms=t_ms,
        ports=_TITLE_RENDER_PORTS,
    )


def _raster_scale_key(device_pixel_ratio: float) -> int:
    return max(int(round(max(float(device_pixel_ratio or 1.0), 0.01) * 1000)), 1)


def _make_raster_image(logical_w: int, logical_h: int, device_pixel_ratio: float) -> QImage:
    dpr = max(float(device_pixel_ratio or 1.0), 0.01)
    physical_w = max(int(math.ceil(max(int(logical_w), 1) * dpr)), 1)
    physical_h = max(int(math.ceil(max(int(logical_h), 1) * dpr)), 1)
    image = QImage(physical_w, physical_h, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    return image


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------


def _effective_track_time_ms(track: TimingTrack, t_ms: int, style: Style) -> int:
    """Convert playback time to subtitle time after LRC and UI offsets.

    Positive offsets delay subtitles: at playback ``t_ms`` the renderer samples an
    earlier subtitle timestamp.
    """
    return t_ms - (track.meta.offset_ms + style.timing_offset_ms)


# 九宫格锚点在画布上的相对坐标（横向, 纵向），用于缩放 / 旋转的轴心。
_VIEWPORT_PIVOT_FRACTIONS: dict[str, tuple[float, float]] = {
    "top_left": (0.0, 0.0),
    "top_center": (0.5, 0.0),
    "top_right": (1.0, 0.0),
    "center_left": (0.0, 0.5),
    "center": (0.5, 0.5),
    "center_right": (1.0, 0.5),
    "bottom_left": (0.0, 1.0),
    "bottom_center": (0.5, 1.0),
    "bottom_right": (1.0, 1.0),
}


def _apply_viewport_transform(
    painter: QPainter, logical_w: int, logical_h: int, style: Style
) -> None:
    """对整体字幕层套用 Sayatoo「视图」组的 2D 变换。

    位移直接平移；缩放与旋转围绕 ``viewport_align`` 指定的九宫格锚点。
    默认值（位移 0、缩放 100%、旋转 0）下不改动 painter 坐标系。
    """
    scale = max(style.viewport_scale_pct, 1) / 100.0
    angle = style.viewport_rotation_deg
    offset_x = style.viewport_offset_x
    offset_y = style.viewport_offset_y
    if offset_x == 0 and offset_y == 0 and scale == 1.0 and angle == 0:
        return
    frac_x, frac_y = _VIEWPORT_PIVOT_FRACTIONS.get(
        style.viewport_align, _VIEWPORT_PIVOT_FRACTIONS["center"]
    )
    pivot_x = logical_w * frac_x
    pivot_y = logical_h * frac_y
    if offset_x or offset_y:
        painter.translate(offset_x, offset_y)
    if scale != 1.0 or angle:
        painter.translate(pivot_x, pivot_y)
        if angle:
            painter.rotate(angle)
        if scale != 1.0:
            painter.scale(scale, scale)
        painter.translate(-pivot_x, -pivot_y)


def _subtitle_lines_vertical_bounds(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    track_t_ms: int,
    style: Style,
    display_lines: list[DisplayLine],
    signal_lines: list[DisplayLine],
) -> tuple[int, int] | None:
    """Aggregate migrated layer bounds for the lyric layer.

    ``None`` means the current frame uses a path whose visual extent still needs
    the older pixel-scan fallback.
    """
    if style.vertical or style.viewport_rotation_deg:
        return None

    baselines = (
        _resolve_display_baselines(logical_h, track, display_lines, style)
        if display_lines
        else {}
    )
    line_layouts = (
        _resolve_sayatoo_line_layouts(
            logical_w,
            logical_h,
            track,
            display_lines,
            baselines,
            track_t_ms,
            style,
        )
        if display_lines
        else {}
    )
    layout_cache_sig = _layout_cache_sig(track, style) if display_lines else None
    track_offsets = resolved_page_offsets_for_style(
        logical_w, logical_h, track, style, t_ms=track_t_ms
    )
    line_offsets = {
        id(line): track_offsets.get(index, (0.0, 0.0))
        for index, line in enumerate(track.lines)
    }
    bounds: list[tuple[int, int]] = []
    for display_line in display_lines:
        line_bounds = _display_line_vertical_bounds(
            logical_w,
            logical_h,
            track,
            track_t_ms,
            style,
            display_line,
            baselines,
            line_layouts,
            layout_cache_sig=layout_cache_sig,
        )
        if line_bounds is None:
            return None
        _offset_x, offset_y = line_offsets.get(
            id(display_line.line), (0.0, 0.0)
        )
        bounds.append(
            (
                int(math.floor(line_bounds[0] + offset_y)),
                int(math.ceil(line_bounds[1] + offset_y)),
            )
        )
    if signal_lines:
        signal_bounds = _TEXT_RUN_COMPOSITOR.vertical_bounds(
            LayerContext(t_ms=track_t_ms, logical_w=logical_w, logical_h=logical_h),
                _resolve_signal_layers_with_ports(
                    track,
                signal_lines,
                baselines,
                logical_w,
                logical_h,
                    track_t_ms,
                style,
                measure_line=_measure_signal_line,
                line_layouts=line_layouts,
                line_offsets=line_offsets,
                line_animations=_signal_line_animations(
                    style, signal_lines, track_t_ms, {}
                ),
                line_entry_animations=_signal_line_animations(
                    style, signal_lines, track_t_ms, {}, entry_only=True
                ),
            ),
        )
        if signal_bounds is not None:
            bounds.append(signal_bounds)
    if not bounds:
        return None

    top = min(item[0] for item in bounds)
    bottom = max(item[1] for item in bounds)
    return _transform_vertical_bounds(top, bottom, logical_h, style)


def _display_line_vertical_bounds(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    track_t_ms: int,
    style: Style,
    display_line: DisplayLine,
    baselines: dict[int, int],
    line_layouts: dict[int, _SayatooLineLayout],
    layout_cache_sig: tuple | None = None,
) -> tuple[int, int] | None:
    line = display_line.line
    line_style = _style_for_line_display_window(
        style,
        line,
        display_line.display_start_ms,
        display_line.display_end_ms,
    )
    animation = line_animation_state(
        line_style,
        t_ms=track_t_ms,
        display_start_ms=display_line.display_start_ms
        if display_line.display_start_ms is not None
        else _line_start_ms(line),
        display_end_ms=display_line.display_end_ms
        if display_line.display_end_ms is not None
        else _line_end_ms(line),
        lane=display_line.lane if line_style.dual_line_layout else None,
    )
    if animation.opacity <= 0.0 or animation.squash:
        # 整行含注音的纵向缩放会改变包络，活动帧使用完整画布。
        return None

    line_layout = line_layouts.get(id(display_line.line))
    line_x = line_layout.text_x if line_layout is not None else None
    layout = _layout_line(
        track,
        line,
        line_style,
        logical_w,
        logical_h,
        baseline_y=line_layout.baseline_y if line_layout is not None else baselines[display_line.lane],
        line_x=line_x,
        lane=display_line.lane if line_style.dual_line_layout else None,
        cache_sig=layout_cache_sig,
    )
    if layout is None:
        return None

    transition = _line_char_transition_context(
        line_style,
        line,
        track_t_ms,
        display_line.display_start_ms,
        display_line.display_end_ms,
        len(line.chars),
        intervals=layout.intervals,
    )
    if transition is not None:
        if transition.effect == "utopia":
            ctx = LayerContext(t_ms=track_t_ms, logical_w=logical_w, logical_h=logical_h)
            line_bounds = _TEXT_RUN_COMPOSITOR.vertical_bounds(
                ctx,
                _utopia_transition_scope_layers(
                    layout,
                    line,
                    line_style,
                    track_t_ms,
                    transition,
                    logical_h,
                ),
            )
            if line_bounds is not None:
                dy = int(math.floor(animation.dy)) if animation.dy < 0 else int(math.ceil(animation.dy))
                return line_bounds[0] + dy, line_bounds[1] + dy
        return None

    ctx = LayerContext(t_ms=track_t_ms, logical_w=logical_w, logical_h=logical_h)
    layers = _line_layer_stack(
        layout,
        track_t_ms,
        int(display_line.display_start_ms)
        if display_line.display_start_ms is not None
        else _line_start_ms(line),
    )
    if layout.ruby_layouts and layout.ruby_metrics is not None:
        layers.extend(_ruby_layer_stack(layout, line, track_t_ms, line_style))
    line_bounds = _TEXT_RUN_COMPOSITOR.vertical_bounds(ctx, layers)
    if line_bounds is None:
        return None
    dy = int(math.floor(animation.dy)) if animation.dy < 0 else int(math.ceil(animation.dy))
    noise_pad = (
        int(math.ceil(line_style.font_size_px * 0.23)) + 1
        if "noise" in {line_style.entry_anim, line_style.exit_anim} else 0
    )
    return line_bounds[0] + dy, line_bounds[1] + dy + noise_pad


def resolved_page_offset_windows_for_style(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
) -> dict[int, tuple[tuple[int, int, float, float], ...]]:
    """Return one persistent per-line page translation window.

    Each tuple is ``(start_ms, end_ms, offset_x, offset_y)`` in the pre-viewport
    logical canvas.  Once a page is displaced, the same translation remains
    active until that page finishes.  The solver accepts only positions whose
    complete static ink envelope remains inside the canvas; it searches the
    authored anchor direction first, then the opposite direction, and falls
    back to the authored position when neither side can contain the page.
    """

    return resolve_page_offset_windows(
        logical_w,
        logical_h,
        track,
        style,
        PageOffsetResolvers(
            display_lines=display_lines_for_style,
            measure_lines=_measure_page_offset_lines,
        ),
    )


def _measure_page_offset_lines(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    display_lines: list[DisplayLine],
) -> list[MeasuredPageLine]:
    """Measure Painter ink geometry required by the page-offset policy."""

    index_of = {id(line): index for index, line in enumerate(track.lines)}
    measurements: list[MeasuredPageLine] = []
    measured_total = max(len(display_lines), 1)
    measured_done = 0
    report_render_progress("page_offsets", 0, measured_total)

    if style.vertical:
        baselines: dict[int, int] = {}
        line_layouts: dict[int, _SayatooLineLayout] = {}
        layout_cache_sig = None
    else:
        baselines = _resolve_display_baselines(
            logical_h, track, display_lines, style
        )
        # The map is keyed by TimingLine identity, not lane.  Several pages can
        # be visible at once and may legitimately reuse the same lane number.
        line_layouts = _resolve_sayatoo_line_layouts(
            logical_w,
            logical_h,
            track,
            display_lines,
            baselines,
            0,
            style,
        )
        layout_cache_sig = _layout_cache_sig(track, style)

    for display_line in display_lines:
        measured_done += 1
        report_render_progress("page_offsets", measured_done, measured_total)
        track_index = index_of.get(id(display_line.line))
        if track_index is None:
            continue
        page_id = (int(display_line.section_index), int(display_line.page_index))
        line_style = _style_for_line(style, display_line.line)
        if style.vertical:
            ink_rect = _display_line_vertical_ink_rect(
                logical_w,
                logical_h,
                track,
                display_line,
                line_style,
            )
            axis_bounds = (
                None if ink_rect is None else (ink_rect[0], ink_rect[2])
            )
            cross_bounds = (
                None if ink_rect is None else (ink_rect[1], ink_rect[3])
            )
            axis_anchor = _resolve_vertical_columns(
                logical_w, track, [display_line], line_style
            ).get(display_line.lane)
        else:
            ink_rect = _display_line_horizontal_ink_rect(
                logical_w,
                logical_h,
                track,
                display_line,
                style,
                baselines,
                line_layouts,
                layout_cache_sig=layout_cache_sig,
            )
            axis_bounds = (
                None if ink_rect is None else (ink_rect[1], ink_rect[3])
            )
            cross_bounds = (
                None if ink_rect is None else (ink_rect[0], ink_rect[2])
            )
            line_layout = line_layouts.get(id(display_line.line))
            axis_anchor = (
                line_layout.baseline_y
                if line_layout is not None
                else baselines.get(display_line.lane)
            )
        # 空间避让的判碰时间窗与 ②（时间压缩/守卫）同口径：关「允许出入场
        # 动画重叠」时用完整显示窗，时间压不动的残余重叠（常落在动画边距
        # 里）也能触发挪页；开时用稳定段窗，动画互相穿越不算冲突、不挪页。
        collision_window = (
            _display_line_collision_time_window(
                display_line,
                style,
                time_window=_collision_time_window_name(style),
            )
            if axis_bounds is not None
            else None
        )
        measurements.append(
            MeasuredPageLine(
                track_index=track_index,
                page_id=page_id,
                display_start_ms=int(display_line.display_start_ms),
                display_end_ms=int(display_line.display_end_ms),
                page_style=line_style,
                collision_start_ms=(
                    None if collision_window is None else collision_window[0]
                ),
                collision_end_ms=(
                    None if collision_window is None else collision_window[1]
                ),
                axis_bounds=axis_bounds,
                cross_bounds=cross_bounds,
                axis_anchor=(
                    None if axis_anchor is None else float(axis_anchor)
                ),
            )
        )

    return measurements


def resolved_page_offsets_for_style(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    *,
    t_ms: int | None = None,
) -> dict[int, tuple[float, float]]:
    """Resolve the page translation active at ``t_ms`` for each track line.

    ``t_ms=None`` keeps the older inspection API useful by returning the first
    placement interval for each line.  Rendering consumers always pass the
    current display time.
    """

    return page_offsets_at_time(
        resolved_page_offset_windows_for_style(
            logical_w,
            logical_h,
            track,
            style,
        ),
        t_ms=t_ms,
    )


def _display_line_vertical_envelope(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    display_line: DisplayLine,
    style: Style,
    baselines: dict[int, int],
    line_layouts: dict[int, _SayatooLineLayout],
    *,
    layout_cache_sig: tuple | None,
) -> tuple[int, int] | None:
    """Return the final static Y ink interval used for placement checks."""

    bounds = _display_line_horizontal_ink_rect(
        logical_w,
        logical_h,
        track,
        display_line,
        style,
        baselines,
        line_layouts,
        layout_cache_sig=layout_cache_sig,
    )
    if bounds is None:
        return None
    return bounds[1], bounds[3]


def _display_line_horizontal_ink_rect(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    display_line: DisplayLine,
    style: Style,
    baselines: dict[int, int],
    line_layouts: dict[int, _SayatooLineLayout],
    *,
    layout_cache_sig: tuple | None,
) -> tuple[int, int, int, int] | None:
    """Return the static placement rectangle used by collision checks.

    Content: the undecorated main-text glyph ink plus -- when enabled -- the
    generated lower-annotation ink (reading ink and its stroke allowance) for
    top/bottom/left/right.  Authored upper Ruby keeps its historical
    main-glyph-only treatment so existing upper-Ruby projects do not regress.
    Glow, shadow, both main strokes, layout cells and animation trajectories
    stay excluded, so decoration parameters cannot move lyrics.
    """

    line = display_line.line
    line_style = _style_for_line(style, display_line.line)
    line_layout = line_layouts.get(id(line))
    line_x = line_layout.text_x if line_layout is not None else None
    baseline_y = (
        line_layout.baseline_y
        if line_layout is not None
        else baselines.get(display_line.lane, logical_h // 2)
    )
    lane = display_line.lane if line_style.dual_line_layout else None
    # 碰撞避让要反复收缩、反复重量，同一行的墨迹在一轮里会被问上十来遍（真实工程
    # 56 行问出 627 次）。结果只取决于下面这几项，排版区间内它们不变，缓存住。
    cache = getattr(_LAYOUT_PASS, "ink_rects", None)
    cache_key = None
    if cache is not None:
        cache_key = (
            logical_w,
            logical_h,
            id(track),
            id(line),
            id(line_style),
            baseline_y,
            line_x,
            lane,
            layout_cache_sig,
        )
        if cache_key in cache:
            return cache[cache_key]
    layout = _layout_line(
        track,
        line,
        line_style,
        logical_w,
        logical_h,
        baseline_y=baseline_y,
        line_x=line_x,
        lane=lane,
        cache_sig=layout_cache_sig,
    )
    rect = None if layout is None else _line_placement_ink_rect(layout)
    if cache_key is not None:
        cache[cache_key] = rect
        # 键里有 id()：对象被回收后地址会被复用，这里把它们按住。
        _LAYOUT_PASS.tracks.append(track)
        _LAYOUT_PASS.lines.append(line)
        _LAYOUT_PASS.styles.append(line_style)
    return rect


def _line_placement_ink_rect(
    layout: _LineLayout,
) -> tuple[int, int, int, int] | None:
    """Main-glyph ink unioned with the generated lower-annotation ink.

    Upper authored Ruby is intentionally absent: its collision treatment stays
    main-glyph-only.  The lower contribution comes from the already-built
    ``ruby_layouts`` (no re-lowering or per-query text shaping) and only
    extends the main rectangle, never shrinks it.
    """

    main = _line_main_text_ink_rect(layout)
    lower = _lower_annotation_ink_rect(layout)
    if lower is None:
        return main
    if main is None:
        return lower
    return (
        min(main[0], lower[0]),
        min(main[1], lower[1]),
        max(main[2], lower[2]),
        max(main[3], lower[3]),
    )


def _line_main_text_ink_rect(
    layout: _LineLayout,
) -> tuple[int, int, int, int] | None:
    """Union of main-text glyph paths, before every painted decoration.

    文本字符按 ``GlyphLayout.ink_box``（字体签名进程级缓存）平移合成，
    矢量导唱符仍走 path——合并 path 的 boundingRect 本就是各子 path
    控制点包围盒的并集，逐字符合成与之逐位同值。
    """

    ink_left = ink_top = ink_right = ink_bottom = None
    for run in _text_glyph_runs(layout.text_layout, layout.has_inline_styles):
        for glyph in run:
            ink_box = glyph.ink_box
            if ink_box is None:
                # 空墨迹文本与原 isEmpty 分支一致跳过；矢量导唱符量少走
                # path（_text_glyph_runs 已滤除 bitmap guide，这里只会是
                # vector 符号）。
                if glyph.vector_glyph is None:
                    continue
                rect = _glyph_path(glyph, layout.baseline_y).boundingRect()
                if rect.isEmpty():
                    continue
                left, top = float(rect.left()), float(rect.top())
                right, bottom = float(rect.right()), float(rect.bottom())
            else:
                base_x = glyph.left + glyph.path_offset_x
                baseline_y = layout.baseline_y
                left = base_x + ink_box[0]
                top = baseline_y + ink_box[1]
                right = base_x + ink_box[2]
                bottom = baseline_y + ink_box[3]
            ink_left = left if ink_left is None else min(ink_left, left)
            ink_top = top if ink_top is None else min(ink_top, top)
            ink_right = right if ink_right is None else max(ink_right, right)
            ink_bottom = bottom if ink_bottom is None else max(ink_bottom, bottom)
    if ink_left is None:
        return None
    return (
        int(math.floor(ink_left)),
        int(math.floor(ink_top)),
        int(math.ceil(ink_right)),
        int(math.ceil(ink_bottom)),
    )


def _line_static_ink_rect(
    layout: _LineLayout,
    *,
    include_glow: bool = True,
) -> tuple[int, int, int, int] | None:
    """Return the painted main/Ruby rectangle without layout line spacing."""

    bounds: list[tuple[float, float, float, float]] = []
    for run in _text_glyph_runs(layout.text_layout, layout.has_inline_styles):
        path = _glyph_run_path(run, layout.baseline_y)
        visual = _painted_path_ink_rect(
            path,
            run[0].style,
            ruby=False,
            include_glow=include_glow,
        )
        if visual is not None:
            bounds.append(visual)
    for glyph in _bitmap_guide_glyphs(layout.text_layout):
        rect = _bitmap_guide_target_rect(glyph, layout.baseline_y)
        if rect is not None and not rect.isEmpty():
            bounds.append(
                (
                    float(rect.left()),
                    float(rect.top()),
                    float(rect.right()),
                    float(rect.bottom()),
                )
            )

    for ruby_layout in layout.ruby_layouts:
        ruby_style = ruby_layout.style
        ruby_font = ruby_layout.font or layout.ruby_font
        ruby_metrics = ruby_layout.metrics or layout.ruby_metrics
        if ruby_metrics is None:
            continue
        reading = (
            "".join(reversed(_ruby_utopia_visual_units(ruby_layout.ruby.reading)))
            if layout.rtl
            else ruby_layout.ruby.reading
        )
        path, _rect = _ruby_text_path_and_rect(
            reading,
            ruby_font,
            ruby_metrics,
            ruby_layout.x,
            ruby_layout.baseline_y,
            ruby_layout.target_width,
            ruby_style,
            base_text=ruby_layout.ruby.kanji,
        )
        visual = _painted_path_ink_rect(
            path,
            ruby_style,
            ruby=True,
            include_glow=include_glow,
        )
        if visual is not None:
            bounds.append(visual)

    if not bounds:
        return None
    return (
        int(math.floor(min(left for left, _top, _right, _bottom in bounds))),
        int(math.floor(min(top for _left, top, _right, _bottom in bounds))),
        int(math.ceil(max(right for _left, _top, right, _bottom in bounds))),
        int(math.ceil(max(bottom for _left, _top, _right, bottom in bounds))),
    )


def _line_static_vertical_ink_bounds(
    layout: _LineLayout,
    *,
    include_glow: bool = True,
) -> tuple[int, int] | None:
    """Return the static painted Y envelope without layout line spacing.

    Counts main-text/Ruby glyph geometry plus stroke, shadow and glow
    extents. Placement collisions deliberately do NOT consume this: they
    measure the undecorated main glyphs plus, for horizontal lines, the
    generated lower-annotation ink (``_display_line_horizontal_ink_rect`` /
    ``_display_line_vertical_ink_rect``), so main/upper decoration parameters
    cannot move lyrics; this painted-ink envelope stays as a test reference.
    Font metric cells and ``line_gap_px`` are absent; consumers add the
    overlapped layout's line gap at most once.
    """

    bounds = _line_static_ink_rect(layout, include_glow=include_glow)
    if bounds is None:
        return None
    return bounds[1], bounds[3]


def _painted_path_ink_rect(
    path: QPainterPath,
    style: Style,
    *,
    ruby: bool,
    include_glow: bool = True,
) -> tuple[float, float, float, float] | None:
    """Return one path's static painted rectangle for both colour states."""

    rect = path.boundingRect()
    if rect.isEmpty():
        return None
    if ruby:
        stroke_width = _ruby_stroke_width(style)
        stroke2_width = _ruby_stroke2_width(style)
        glow_extent_value = 0
        shadow_left = shadow_right = shadow_top = shadow_bottom = 0
        for after in (False, True):
            decoration = _ruby_decoration_kind(style, after=after)
            if decoration == "glow":
                glow_extent_value = max(
                    glow_extent_value,
                    _glow_extent(
                        stroke_width,
                        stroke2_width,
                        _ruby_glow_radius(style, after=after),
                    ),
                )
            elif decoration == "shadow":
                shadow_dx = _ruby_shadow_dx(style, after=after)
                shadow_dy = _ruby_shadow_dy(style, after=after)
                shadow_left = min(shadow_left, shadow_dx)
                shadow_right = max(shadow_right, shadow_dx)
                shadow_top = min(shadow_top, shadow_dy)
                shadow_bottom = max(shadow_bottom, shadow_dy)
    else:
        stroke_width = max(int(style.stroke_width_px), 0)
        stroke2_width = _main_stroke2_width(style)
        glow_extent_value = 0
        shadow_left = shadow_right = shadow_top = shadow_bottom = 0
        for after in (False, True):
            decoration = _decoration_kind_for_state(style, after=after)
            if decoration == "glow":
                glow_extent_value = max(
                    glow_extent_value,
                    _glow_extent(
                        stroke_width,
                        stroke2_width,
                        _glow_radius(style, after=after),
                    ),
                )
            elif decoration == "shadow":
                shadow_dx = _shadow_offset_x(style, after=after)
                shadow_dy = _shadow_offset_y(style, after=after)
                shadow_left = min(shadow_left, shadow_dx)
                shadow_right = max(shadow_right, shadow_dx)
                shadow_top = min(shadow_top, shadow_dy)
                shadow_bottom = max(shadow_bottom, shadow_dy)

    stroke_extent = _visual_stroke_extent(stroke_width, stroke2_width)
    extent = max(stroke_extent, glow_extent_value if include_glow else 0)
    return (
        float(rect.left()) - extent + shadow_left,
        float(rect.top()) - extent + shadow_top,
        float(rect.right()) + extent + shadow_right,
        float(rect.bottom()) + extent + shadow_bottom,
    )


def _painted_path_vertical_bounds(
    path: QPainterPath,
    style: Style,
    *,
    ruby: bool,
    include_glow: bool = True,
) -> tuple[float, float] | None:
    """Return one path's painted static Y bounds for both karaoke colour states."""

    rect = path.boundingRect()
    if rect.isEmpty():
        return None
    if ruby:
        stroke_width = _ruby_stroke_width(style)
        stroke2_width = _ruby_stroke2_width(style)
        glow_extent_value = 0
        shadow_top = shadow_bottom = 0
        for after in (False, True):
            decoration = _ruby_decoration_kind(style, after=after)
            if decoration == "glow":
                glow_extent_value = max(
                    glow_extent_value,
                    _glow_extent(
                        stroke_width,
                        stroke2_width,
                        _ruby_glow_radius(style, after=after),
                    ),
                )
            elif decoration == "shadow":
                shadow_dy = _ruby_shadow_dy(style, after=after)
                shadow_top = min(shadow_top, shadow_dy)
                shadow_bottom = max(shadow_bottom, shadow_dy)
    else:
        stroke_width = max(int(style.stroke_width_px), 0)
        stroke2_width = _main_stroke2_width(style)
        glow_extent_value = 0
        shadow_top = shadow_bottom = 0
        for after in (False, True):
            decoration = _decoration_kind_for_state(style, after=after)
            if decoration == "glow":
                glow_extent_value = max(
                    glow_extent_value,
                    _glow_extent(
                        stroke_width,
                        stroke2_width,
                        _glow_radius(style, after=after),
                    ),
                )
            elif decoration == "shadow":
                shadow_dy = _shadow_offset_y(style, after=after)
                shadow_top = min(shadow_top, shadow_dy)
                shadow_bottom = max(shadow_bottom, shadow_dy)

    stroke_extent = _visual_stroke_extent(stroke_width, stroke2_width)
    extent = max(stroke_extent, glow_extent_value if include_glow else 0)
    return (
        float(rect.top()) - extent + shadow_top,
        float(rect.bottom()) + extent + shadow_bottom,
    )


def _display_line_horizontal_envelope(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    display_line: DisplayLine,
    line_style: Style,
) -> tuple[int, int] | None:
    """Return the final static X ink interval for a vertical lyric line."""

    bounds = _display_line_vertical_ink_rect(
        logical_w,
        logical_h,
        track,
        display_line,
        line_style,
    )
    if bounds is None:
        return None
    return bounds[0], bounds[2]


def _display_line_vertical_ink_rect(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    display_line: DisplayLine,
    line_style: Style,
) -> tuple[int, int, int, int] | None:
    """Return the undecorated main-glyph rectangle for a vertical line."""

    column = _resolve_vertical_columns(
        logical_w, track, [display_line], line_style
    ).get(display_line.lane)
    render_line = _line_with_guide_symbol(display_line.line)
    layout = _layout_vertical_line(
        track,
        render_line,
        line_style,
        logical_w,
        logical_h,
        column_x=column,
        source_line=display_line.line,
    )
    if layout is None:
        return None
    path_bounds = layout.text_path.boundingRect()
    if path_bounds.isEmpty():
        return None
    return (
        int(math.floor(path_bounds.left())),
        int(math.floor(path_bounds.top())),
        int(math.ceil(path_bounds.right())),
        int(math.ceil(path_bounds.bottom())),
    )


def _line_effect_extent(
    style: Style,
    *,
    vertical_axis: bool,
    include_glow: bool = True,
) -> int:
    stroke2 = _main_stroke2_width(style)
    extent = _visual_stroke_extent(style.stroke_width_px, stroke2)
    glow_extent_value = 0
    shadow_extent = 0
    for after in (False, True):
        kind = _decoration_kind_for_state(style, after=after)
        if kind == "glow":
            glow_extent_value = max(
                glow_extent_value,
                _glow_extent(
                    style.stroke_width_px,
                    stroke2,
                    _glow_radius(style, after=after),
                ),
            )
        elif kind == "shadow":
            shadow = (
                _shadow_offset_y(style, after=after)
                if vertical_axis
                else _shadow_offset_x(style, after=after)
            )
            shadow_extent = max(shadow_extent, abs(int(shadow)))
    if include_glow:
        extent = max(extent, glow_extent_value)
    extent += shadow_extent
    return max(int(extent), 0)


def _line_envelope_sample_times(
    display_line: DisplayLine, style: Style
) -> tuple[int, ...]:
    start = int(display_line.display_start_ms)
    end = max(int(display_line.display_end_ms), start + 1)
    sing_start = _line_start_ms(display_line.line)
    sing_end = _line_end_ms(display_line.line)
    candidates = {
        start,
        start + 1,
        start + max(int(style.entry_lead_ms), 0) // 2,
        start + max(int(style.entry_lead_ms), 0),
        sing_start,
        (sing_start + sing_end) // 2,
        max(sing_end - 1, start),
        end - max(int(style.exit_fade_ms), 0),
        end - max(int(style.exit_fade_ms), 0) // 2,
        end - 1,
    }
    return tuple(sorted(min(max(value, start), end - 1) for value in candidates))


def _transform_vertical_bounds(
    top: int,
    bottom: int,
    logical_h: int,
    style: Style,
) -> tuple[int, int]:
    scale = max(style.viewport_scale_pct, 1) / 100.0
    offset_y = style.viewport_offset_y
    if scale == 1.0 and offset_y == 0:
        return top, bottom
    _frac_x, frac_y = _VIEWPORT_PIVOT_FRACTIONS.get(
        style.viewport_align, _VIEWPORT_PIVOT_FRACTIONS["center"]
    )
    pivot_y = logical_h * frac_y
    mapped_top = offset_y + pivot_y + (top - pivot_y) * scale
    mapped_bottom = offset_y + pivot_y + (bottom - pivot_y) * scale
    return int(math.floor(mapped_top)), int(math.ceil(mapped_bottom))


def _resolve_sayatoo_line_layouts(
    img_w: int,
    img_h: int,
    track: TimingTrack,
    display_lines: list[DisplayLine],
    baselines: dict[int, int],
    t_ms: int,
    style: Style,
) -> dict[int, _SayatooLineLayout]:
    """Resolve row-local union bounds before applying row alignment.

    Sayatoo's CoreSuites aligns the complete ``LineDrawingData``.  Signal modules
    therefore contribute to the line width before ``row1/row2`` alignment is
    applied, instead of being painted later in screen coordinates.
    """
    # 每次要量整轨墨迹都会先解一遍行布局（真实工程一次 28ms），而碰撞避让一轮里
    # 要量好几遍。同样的入参在排版区间内答案不变，缓存住。
    cache = getattr(_LAYOUT_PASS, "sayatoo_layouts", None)
    cache_key = None
    if cache is not None:
        cache_key = (
            img_w,
            img_h,
            id(track),
            id(style),
            int(t_ms),
            tuple(
                (id(dl.line), dl.lane) for dl in display_lines
            ),
            tuple(sorted(baselines.items())),
        )
        hit = cache.get(cache_key)
        if hit is not None:
            return hit
    layouts: dict[int, _SayatooLineLayout] = {}
    # 只有音量柱插入字幕行首并参与 union；形状灯悬浮，不改变文字布局。
    # 形状灯 auto 外观（灯大小跟随主文字字号）在这里物化：signal_y 的
    # y 锚点要拿推导后的灯尺寸（与 signal.resolve_signal_layers 同门）。
    # 推导基准同入口登记的主轨信号宿主行口径（无登记时回退全局主样式）。
    _auto_basis = _signal_auto_basis(style)
    signal_layout_style = (
        _volume_style(style, auto_basis=_auto_basis)
        if style.volume_enabled
        else resolve_lit_appearance(style, auto_basis=_auto_basis)
    )
    signal_metrics = (
        _signal_layout_metrics(signal_layout_style)
        if style.volume_enabled or style.lit_enabled
        else None
    )
    # union 布局（signal_x/union 让位）的宿主口径：音量柱模块启用时柱组
    # 才参与行宽 union（含 legacy lit_style="volume"），按 volume 宿主行
    # （含行级覆盖）门控；仅形状灯时灯不改变文字布局，按 lit 宿主行取
    # signal_x 锚点。形状灯悬浮行（柱被行级覆盖关掉）不进 union，灯按
    # text_anchor 锚在文字实际起点。
    if signal_metrics:
        _volume_head_ids = _volume_signal_head_context(track, style)
        if _volume_head_ids is not None:
            signal_head_ids = _volume_head_ids
        else:
            signal_head_ids = _lit_signal_head_context(track, style)
    else:
        signal_head_ids = None
    index_of_signal_lines = (
        {id(line): index for index, line in enumerate(track.lines)}
        if signal_head_ids is not None
        else None
    )
    layout_total = max(len(display_lines), 1)
    for layout_index, display_line in enumerate(display_lines):
        # 冷缓存时逐行字形排版（字体构建 + 逐字宽度）是整轨重排的主要耗时，
        # 且发生在 measure_collision_bands 的逐行循环之前：在此同样按当前
        # display 槽位逐行上报，消除整段无刻度死区（无 reporter 时为 no-op）。
        report_display_measure_progress(layout_index, layout_total)
        line = display_line.line
        if line.is_blank or not line.chars:
            continue
        line_style = _style_for_line(style, line)
        render_line = _line_with_guide_symbol(line)
        font = _build_font(line_style)
        metrics = QFontMetrics(font)
        latin_font = _build_latin_font(line_style)
        font_for = _make_font_for(line_style, font, latin_font)
        latin_metrics = QFontMetrics(latin_font) if font_for is not None else metrics
        active_rubies = _active_rubies_for_line(track.rubies, line)
        ruby_metrics = QFontMetrics(_build_ruby_font(line_style)) if active_rubies else None
        if _line_has_role_labels(render_line):
            measure_layout = _build_role_text_layout(
                render_line, line_style, x0=0, baseline_y=0
            )
            char_widths, _measure_ranges = _role_char_geometry_by_index(
                render_line, measure_layout
            )
        else:
            char_widths = [
                (
                    _vector_glyph_width(
                        c.vector_glyph,
                        _style_for_role_in_layout(line_style, c.role_label),
                    )
                    if c.vector_glyph is not None
                    else _char_layout_width(
                        c.text, font, metrics, latin_metrics, font_for, line_style
                    )
                )
                for c in render_line.chars
            ]
        char_gaps, ruby_left, ruby_right = _ruby_char_gaps(
            render_line, char_widths, active_rubies, line_style
        )
        text_w = _line_text_width(char_widths, line_style) + sum(char_gaps)
        if line_style.include_ruby_in_line_width and not line_style.vertical:
            text_left, text_right = _horizontal_ink_anchor(
                render_line, line_style, char_widths, char_gaps, None, active_rubies,
            )
        else:
            text_left, text_right = -ruby_left, text_w + ruby_right
        text_line_w = max(int(round(text_right - text_left)), 1)
        center_line = _line_center_override(track, line, line_style)
        signal_x: float | None = None
        # 信号模块关闭时下方 if 不进入，但 _SayatooLineLayout 构造恒引用
        # signal_band——必须在此默认初始化，否则无信号渲染全崩。
        signal_band: tuple[float, float] | None = None
        # 独立音量柱参与 union 的窗口必须跟随音量柱时序（volume_* 投影后的
        # signals_duration_ms 等字段）；直接传 line_style 会读到形状灯的
        # signals_duration_ms，闪烁熄灭帧 union 失效，文字错误回到单独居中。
        active_signal_style = (
            _volume_style(line_style)
            if style.volume_enabled
            else line_style
        )
        if (
            signal_metrics is not None
            and _line_has_active_signal(
                line,
                t_ms,
                active_signal_style,
                is_signal_head=(
                    signal_head_ids is None
                    or index_of_signal_lines.get(id(line)) in signal_head_ids
                ),
                display_start_ms=display_line.display_start_ms,
                display_end_ms=display_line.display_end_ms,
            )
        ):
            # Sayatoo CoreSuites aligns the *union* of the lyric text box and the
            # signal-module bounds (the LineDrawingData width), then applies
            # row1/row2 alignment to that union.  So an enabled guide cue widens
            # the line: under left/centre alignment the signal takes the row
            # anchor and the lyric text shifts right by the group width; under
            # right alignment the text stays put and the signal extends left.
            #
            # The union uses the indicator's *offset-free* span so that the
            # volume/lit X offset nudges only the indicator, not the text layout:
            # ``volume_offset_x`` therefore moves the bars (``signal_x``) while
            # ``text_x`` stays put, which is what the offset control should do.
            #
            # Only the volume bars sit beside the text and therefore widen the
            # anchored line box.  Shape lamps float above the text start, so
            # they never contribute horizontal room: their span stays outside
            # the union and they overhang freely at ``lit_offset_x``.
            draw_left = _signal_local_x(signal_metrics, active_signal_style)
            if signal_metrics.is_volume:
                natural_left = draw_left - _signal_offset_x(active_signal_style)
                natural_right = natural_left + signal_metrics.group_width
                union_left = min(text_left, natural_left)
                union_right = max(text_right, natural_right)
            else:
                union_left = text_left
                union_right = text_right
            union_w = max(int(round(union_right - union_left)), 1)
            union_x = _resolve_line_x_smart(
                img_w, union_w, track, line, line_style, display_line.lane,
                center_override=center_line,
            )
            text_x = float(union_x) - union_left
            signal_x = text_x + draw_left
            # 「真一组」渐变带（本地，相对 text_x）：左 = 柱组左缘，右 =
            # 第一角色（与柱体装饰源同款取法）推进右缘。柱体横向渐变画刷
            # 取此跨度，正文第一角色跨度左缘同步拓宽到同一左缘（horizontal/
            # layout 的 signal_band_left）——柱与文字共用一条渐变带。
            signal_band: tuple[float, float] | None = None
            if (
                signal_metrics.is_volume
                and active_signal_style.volume_appearance_mode in {"auto", "role"}
                and not (line_style.right_to_left != line.wipe_reverse)
            ):
                # 首个非空白字符所属角色（role_label=None 是合法键：无角色
                # 行的角色就是基础样式，与 style_for_role / role_fill_rects
                # 的键口径一致）；哨兵区分「无可见字符」。
                first_role = next(
                    (
                        char.role_label
                        for char in render_line.chars
                        if char.text and not char.text.isspace()
                    ),
                    "__none__",
                )
                if first_role != "__none__":
                    lefts = _char_left_positions(
                        char_widths,
                        0,
                        False,
                        _letter_spacing(line_style),
                        char_gaps=char_gaps,
                        n3_no_backtracking=(
                            line_style.layout_semantics == "n3_1074"
                        ),
                    )
                    signal_band = (
                        draw_left + signal_metrics.stroke_extent,
                        max(
                            float(lefts[index]) + float(char_widths[index])
                            for index, char in enumerate(render_line.chars)
                            if char.role_label == first_role
                        ),
                    )
        else:
            text_x = float(
                _resolve_line_x_smart(
                    img_w, text_line_w, track, line, line_style, display_line.lane,
                    center_override=center_line,
                )
                - text_left
            )
        if int(getattr(line, "layout_index", 0) or 0) > 0:
            # 行引用了额外布局 → 垂直几何（锚点/余白/行距/行数）按该布局单独解析。
            baseline_y = _resolve_display_baselines(
                img_h, track, [display_line], line_style, source_style=style,
            ).get(display_line.lane)
        else:
            baseline_y = baselines.get(display_line.lane)
        if baseline_y is None:
            baseline_y = _resolve_baseline_y(metrics, img_h, line_style, ruby_metrics)
        resolved = _SayatooLineLayout(
            baseline_y=baseline_y,
            text_x=int(round(text_x)),
            line_style=line_style,
            metrics=metrics,
            total_w=text_w,
            signal_x=signal_x,
            signal_y=(
                _signal_lit_y(
                    baseline_y,
                    metrics,
                    signal_metrics.size,
                    active_signal_style,
                    signal_metrics.stroke_extent,
                )
                if signal_metrics is not None and signal_x is not None
                else None
            ),
            signal_band=signal_band,
        )
        # Identity is authoritative for rendering because overlapping pages can
        # reuse a lane.  Keep the lane alias for older helpers/tests that inspect
        # one page at a time; the renderer itself never consumes that alias.
        layouts[id(display_line.line)] = resolved
        layouts[display_line.lane] = resolved
    if cache_key is not None:
        cache[cache_key] = layouts
        # 键里有 id()：对象被回收后地址会被复用，这里把它们按住。
        _LAYOUT_PASS.tracks.append(track)
        _LAYOUT_PASS.styles.append(style)
        _LAYOUT_PASS.lines.extend(dl.line for dl in display_lines)
    return layouts


def _measure_signal_line(
    track: TimingTrack,
    display_line: DisplayLine,
    baselines: dict[int, int],
    img_h: int,
    style: Style,
) -> SignalLineMeasurement:
    line = display_line.line
    line_style = _style_for_line(style, line)
    font = _build_font(line_style)
    metrics = QFontMetrics(font)
    latin_font = _build_latin_font(line_style)
    font_for = _make_font_for(line_style, font, latin_font)
    latin_metrics = QFontMetrics(latin_font) if font_for is not None else metrics
    active_rubies = _active_rubies_for_line(track.rubies, line)
    ruby_metrics = QFontMetrics(_build_ruby_font(line_style)) if active_rubies else None
    render_line = _line_with_guide_symbol(line)
    char_widths = [
        (
            _vector_glyph_width(
                char.vector_glyph,
                _style_for_role_in_layout(line_style, char.role_label),
            )
            if char.vector_glyph is not None
            else _char_layout_width(
                char.text,
                font,
                metrics,
                latin_metrics,
                font_for,
                line_style,
            )
        )
        for char in render_line.chars
    ]
    baseline_y = baselines.get(display_line.lane)
    if baseline_y is None:
        baseline_y = _resolve_baseline_y(metrics, img_h, line_style, ruby_metrics)
    return SignalLineMeasurement(
        baseline_y=baseline_y,
        line_style=line_style,
        metrics=metrics,
        total_w=_line_text_width(char_widths, line_style),
    )


def _signal_line_animations(
    style: Style,
    signal_lines: list[DisplayLine],
    t_ms: int,
    line_plans: dict[int, LineLayoutPlan] | None,
    *,
    entry_only: bool = False,
) -> dict[int, tuple[float, float, float]]:
    """段首行的入退场动画状态，供柱体/灯组与正文同步位移与淡变。

    与 :func:`_paint_line` / :func:`_display_line_vertical_bounds` 同一来源
    （``line_animation_state`` + 同一口径的行样式/显示窗口）；native 侧在
    行级 OpacityLayer 内绘制信号并对 dx/dy 加 ``animation``，两端语义一致。
    ``entry_only=True`` 只取入场分量：auto 档指示灯入场同步、退场不跟随。
    """
    animations: dict[int, tuple[float, float, float]] = {}
    for display_line in signal_lines:
        line = display_line.line
        line_plan = line_plans.get(id(line)) if line_plans is not None else None
        line_style = (
            line_plan.animation_style
            if line_plan is not None
            else _style_for_line_display_window(
                style,
                line,
                display_line.display_start_ms,
                display_line.display_end_ms,
            )
        )
        animation = line_animation_state(
            line_style,
            t_ms=t_ms,
            display_start_ms=display_line.display_start_ms
            if display_line.display_start_ms is not None
            else _line_start_ms(line),
            display_end_ms=display_line.display_end_ms
            if display_line.display_end_ms is not None
            else _line_end_ms(line),
            lane=display_line.lane if line_style.dual_line_layout else None,
            entry_only=entry_only,
        )
        animations[id(line)] = (animation.dx, animation.dy, animation.opacity)
    return animations


def _paint_signal_lits(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    display_lines: list[DisplayLine],
    baselines: dict[int, int],
    t_ms: int,
    style: Style,
    *,
    line_layouts: dict[int, _SayatooLineLayout] | None = None,
    line_offsets: dict[int, tuple[float, float]] | None = None,
    line_animations: dict[int, tuple[float, float, float]] | None = None,
    line_entry_animations: dict[int, tuple[float, float, float]] | None = None,
) -> None:
    _paint_signal_lits_with_ports(
        painter,
        img_w,
        img_h,
        track,
        display_lines,
        baselines,
        t_ms,
        style,
        compositor=_TEXT_RUN_COMPOSITOR,
        measure_line=_measure_signal_line,
        line_layouts=line_layouts,
        line_offsets=line_offsets,
        line_animations=line_animations,
        line_entry_animations=line_entry_animations,
    )


def _signal_lit_groups(
    track: TimingTrack,
    display_lines: list[DisplayLine],
    baselines: dict[int, int],
    img_w: int,
    img_h: int,
    t_ms: int,
    style: Style,
    count: int,
    size: int,
    item_width: int,
    tracking: int,
    stroke_extent: float = 0.0,
    *,
    line_layouts: dict[int, _SayatooLineLayout] | None = None,
    line_offsets: dict[int, tuple[float, float]] | None = None,
) -> list[_SignalLitGroup]:
    return _resolve_signal_lit_groups(
        track,
        display_lines,
        baselines,
        img_w,
        img_h,
        t_ms,
        style,
        count,
        size,
        item_width,
        tracking,
        stroke_extent,
        measure_line=_measure_signal_line,
        line_layouts=line_layouts,
        line_offsets=line_offsets,
    )


def _active_lit_indices(
    track: TimingTrack,
    display_lines: list[DisplayLine],
    t_ms: int,
    style: Style,
    count: int,
) -> set[int]:
    return _resolve_active_lit_indices(
        track,
        display_lines,
        t_ms,
        style,
        count,
        measure_line=_measure_signal_line,
    )


_MISSING_GEOMETRY = object()
_MISSING_IDENTITY = object()


class CollisionGeometryCache:
    """一次显示窗解析内共享的静态墨迹几何。

    几何（主字形 + 生成的下层注音墨迹矩形 / 锚点 / 行距）只依赖画布、字体、
    行内容与 lane，**与显示时间无关且平移不变**——这正是守卫 ``retime``
    复用矩形的前提。键 = (track 行索引, lane)；水平布局另存基线快照与
    排版身份做防御校验，基线或布局身份变化即整体失效重测。下层注音墨迹
    还会随 ``lower_ruby_enabled`` / 间隙 / 独立样式 / 罗马音选项变化，这些
    字段都在排版身份（``layout_cache_signature``：轨道签名 + 布局样式签名）
    里，因此旧缓存不会跨样式复用。生命周期 = 一次
    ``resolve_display_lines_for_style``（在其 ``build`` 闭包内创建），
    跨解析不共享；同步 / 填充 / 三次发现 / 守卫与 retime 回落因此共享
    **一趟**几何测量，逐行样式解析与墨迹构建也只发生一次。
    """

    def __init__(self) -> None:
        self._entries: dict[
            tuple[int, int], CollisionLineGeometry | None
        ] = {}
        self._baselines: dict[int, int] | None = None
        self._identity: object = _MISSING_IDENTITY

    def baselines_match(self, baselines: dict[int, int]) -> bool:
        if self._baselines is None:
            self._baselines = dict(baselines)
            return True
        return self._baselines == baselines

    def identity_match(self, identity: Hashable) -> bool:
        """Invalidate when layout inputs (track/lower style) changed."""

        if self._identity is _MISSING_IDENTITY:
            self._identity = identity
            return True
        if self._identity == identity:
            return True
        self._entries.clear()
        self._identity = identity
        return True

    def reset(self) -> None:
        self._entries.clear()

    def get(self, key: tuple[int, int]):
        return self._entries.get(key, _MISSING_GEOMETRY)

    def put(
        self,
        key: tuple[int, int],
        geometry: CollisionLineGeometry | None,
    ) -> None:
        self._entries[key] = geometry


def _collision_geometry_identity(
    track: TimingTrack,
    style: Style,
    layout_cache_sig: tuple | None,
) -> Hashable:
    """Identity guarding collision rectangles across measurement rounds.

    ``layout_cache_sig`` already covers the track content (including Ruby
    sources and page plan) and every layout-relevant style field
    (``lower_ruby_*``, Ruby font/interval, ``_lower_romaji_options``).  Only
    vertical text / disabled layout caching lack it, where the same signature
    is rebuilt directly.
    """

    if layout_cache_sig is not None:
        return layout_cache_sig
    return (
        _track_layout_signature(track),
        _lyric_layout_style_signature(style, include_paint_fields=True),
    )


def measure_collision_bands(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    display_lines: list[DisplayLine],
    *,
    time_window: str | None = None,
    geometry_cache: CollisionGeometryCache | None = None,
) -> list[tuple[int, tuple[int, int], LineVisualBand, float]]:
    """Measure ink bands without changing display-time behaviour.

    ``geometry_cache`` 提供时，静态墨迹几何按 (track 行索引, lane) 复用，
    只重算各阶段自己的时间窗；缺省 ``None`` 保持全量现算（独立调用 /
    测试路径行为不变）。
    """

    if not display_lines:
        return []
    baselines: dict[int, int] = {}
    line_layouts: dict[int, _SayatooLineLayout] = {}
    layout_cache_sig = None
    layouts_ready = False

    def ensure_layouts() -> None:
        nonlocal layouts_ready, layout_cache_sig
        if layouts_ready:
            return
        if not style.vertical:
            baselines.update(
                _resolve_display_baselines(
                    logical_h, track, display_lines, style
                )
            )
            line_layouts.update(
                _resolve_sayatoo_line_layouts(
                    logical_w,
                    logical_h,
                    track,
                    display_lines,
                    baselines,
                    0,
                    style,
                )
            )
            layout_cache_sig = _layout_cache_sig(track, style)
        layouts_ready = True

    # 基线防御校验：每次带缓存的水平测量都先快照/比对基线（首次调用
    # 本就全 miss、必然计算布局，无额外开销）。基线变化即整体失效重测，
    # 杜绝跨轮陈旧几何。排版身份校验再兜住「基线没变、下层注音样式/内容
    # 变了」的情形（如 top 锚定下改 lower_ruby_gap_px / 切换 lower_ruby_enabled），
    # 否则按 (行, lane) 缓存会继续返回旧包络。
    if geometry_cache is not None:
        if not style.vertical:
            ensure_layouts()
            if not geometry_cache.baselines_match(baselines):
                geometry_cache.reset()
        geometry_cache.identity_match(
            _collision_geometry_identity(track, style, layout_cache_sig)
        )
    track_index_of = {
        id(line): index for index, line in enumerate(track.lines)
    }

    geometries: list[CollisionLineGeometry | None] = []
    measure_total = len(display_lines)
    for measure_index, display_line in enumerate(display_lines):
        # 逐行墨迹实测是 display 阶段的主要耗时：按当前槽位逐行上报，
        # 让百分比连续爬升而非每趟一跳（无 reporter 时为 no-op）。
        report_display_measure_progress(measure_index, measure_total)
        cache_key: tuple[int, int] | None = None
        if geometry_cache is not None:
            cache_key = (
                track_index_of.get(id(display_line.line), -1),
                int(display_line.lane),
            )
            cached = geometry_cache.get(cache_key)
            if cached is not _MISSING_GEOMETRY:
                geometries.append(cached)
                continue
        line_style = _style_for_line(style, display_line.line)
        if style.vertical:
            ink_rect = _display_line_vertical_ink_rect(
                logical_w,
                logical_h,
                track,
                display_line,
                line_style,
            )
            axis_bounds = (
                None if ink_rect is None else (ink_rect[0], ink_rect[2])
            )
            cross_bounds = (
                None if ink_rect is None else (ink_rect[1], ink_rect[3])
            )
            axis_anchor = _resolve_vertical_columns(
                logical_w, track, [display_line], line_style
            ).get(display_line.lane)
        else:
            ensure_layouts()
            ink_rect = _display_line_horizontal_ink_rect(
                logical_w,
                logical_h,
                track,
                display_line,
                style,
                baselines,
                line_layouts,
                layout_cache_sig=layout_cache_sig,
            )
            axis_bounds = (
                None if ink_rect is None else (ink_rect[1], ink_rect[3])
            )
            cross_bounds = (
                None if ink_rect is None else (ink_rect[0], ink_rect[2])
            )
            line_layout = line_layouts.get(id(display_line.line))
            axis_anchor = (
                line_layout.baseline_y
                if line_layout is not None
                else baselines.get(display_line.lane)
            )
        if axis_bounds is None:
            if cache_key is not None:
                geometry_cache.put(cache_key, None)
            geometries.append(None)
            continue
        assert cross_bounds is not None
        geometry = CollisionLineGeometry(
            axis_min=float(axis_bounds[0]),
            axis_max=float(axis_bounds[1]),
            cross_min=float(cross_bounds[0]),
            cross_max=float(cross_bounds[1]),
            axis_anchor=(None if axis_anchor is None else float(axis_anchor)),
            gap_px=float(line_style.line_gap_px),
        )
        if cache_key is not None:
            geometry_cache.put(cache_key, geometry)
        geometries.append(geometry)
    report_display_measure_progress(measure_total, measure_total)
    return _build_measured_collision_bands(
        display_lines,
        style,
        geometries,
        time_window=time_window,
    )


def pixel_collision_squeeze_pairs(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    display_lines: list[DisplayLine],
    *,
    geometry_cache: CollisionGeometryCache | None = None,
) -> tuple[tuple[int, int], ...]:
    """Return pairs conflicting in the configured time window and pixel axis."""

    return _collision_squeeze_pairs(
        measure_collision_bands(
            logical_w,
            logical_h,
            track,
            style,
            display_lines,
            geometry_cache=geometry_cache,
        )
    )


def _secondary_displacement_squeeze_pairs(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    display_lines: list[DisplayLine],
    *,
    geometry_cache: CollisionGeometryCache | None = None,
) -> tuple[tuple[int, int], ...]:
    """Return cascade dependencies created by rigid inter-page displacement.

    This is deliberately a discovery-only pass.  It never edits display
    windows or offsets; callers may feed the returned pairs through the
    existing measured-pair squeeze path, which preserves wipe bounds, manual
    overrides, animation reserves and page entry order.
    """

    measured = measure_collision_bands(
        logical_w,
        logical_h,
        track,
        style,
        display_lines,
        geometry_cache=geometry_cache,
    )
    return _resolve_secondary_displacement_pairs(
        measured,
        display_lines,
        style,
        viewport_max=float(logical_w if style.vertical else logical_h),
    )


def _apply_measured_section_time_fill(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    display_lines: list[DisplayLine],
    *,
    geometry_cache: CollisionGeometryCache | None = None,
) -> list[DisplayLine]:
    """Bind Painter geometry to the layout-owned section-fill policy."""

    if not style.auto_fill_section_time or not display_lines:
        return display_lines
    time_window = (
        "stable" if style.allow_entry_exit_animation_overlap else "display"
    )
    measured = measure_collision_bands(
        logical_w,
        logical_h,
        track,
        style,
        display_lines,
        time_window=time_window,
        geometry_cache=geometry_cache,
    )
    return _fill_section_time_from_measurements(
        display_lines,
        style,
        measured,
        time_window=time_window,
    )


def _clamp_page_exit_order(
    style: Style,
    display_lines: list[DisplayLine],
) -> list[DisplayLine]:
    """Bind the layout-owned page exit-order clamp to this style."""

    if not display_lines:
        return display_lines
    return _enforce_page_exit_order(
        display_lines,
        style,
        time_window=(
            "stable" if style.allow_entry_exit_animation_overlap else "display"
        ),
    )


def animation_guard_ports_for_style(
    logical_w: int,
    logical_h: int,
    track: TimingTrack,
    style: Style,
    *,
    geometry_cache: CollisionGeometryCache | None = None,
) -> AnimationGuardPorts:
    """Expose Painter collision measurements through the layout guard ports."""

    return AnimationGuardPorts(
        entry_animation_ms=lambda line: _entry_animation_ms(style, line),
        exit_animation_ms=lambda line: _exit_animation_ms(style, line),
        measure=lambda items, time_window: measure_collision_bands(
            logical_w,
            logical_h,
            track,
            style,
            items,
            time_window=time_window,
            geometry_cache=geometry_cache,
        ),
        retime=lambda measured, items, indices, time_window: (
            _retime_measured_collision_bands(
                measured,
                items,
                style,
                indices,
                time_window=time_window,
            )
        ),
    )



def display_lines_for_style(
    track: TimingTrack,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> list[DisplayLine]:
    """Resolve display windows, squeezing only measured per-line collisions.

    Both modes run one timing pipeline.  ``allow_inter_page_line_overlap``
    decides only whether cross-page *avoidance* runs -- the measured squeeze and
    the inter-page animation gap.  Lead-in, tail, lane gap and page sync are user
    settings computed by the identical passes either way, so the two modes can
    only differ on windows that avoidance would actually have consumed.

    入口按轴解析（幂等兜底）：主轨/跟随副轨拿到原全局 style；非跟随副轨
    叠加该轴 overrides。轨道视图、诊断等外部调用方因此自动获得按轴窗口，
    绘制路径（已在 ``_resolve_visible_content_with_plan`` 解析过）再次进入
    时结果不变。
    """

    style = style_for_track(style, track)

    def _build_display_ports(width: int, height: int, base_kwargs) -> DisplayResolutionPorts:
        # 一次解析一趟几何测量：同步 / 填充 / 三次发现 / 守卫 / retime
        # 回落全部复用这份静态墨迹几何（与显示时间无关、平移不变）。
        geometry_cache = CollisionGeometryCache()
        guard_ports = animation_guard_ports_for_style(
            width, height, track, style, geometry_cache=geometry_cache
        )
        return DisplayResolutionPorts(
            compute=lambda **overrides: compute_display_lines(
                track,
                **base_kwargs,
                **overrides,
            ),
            resolve_timing=lambda items, enforce_gap: resolve_display_timing(
                style,
                items,
                guard_ports,
                enforce_inter_page_gap=enforce_gap,
            ),
            collision_pairs=lambda items: pixel_collision_squeeze_pairs(
                width, height, track, style, items,
                geometry_cache=geometry_cache,
            ),
            secondary_collision_pairs=lambda items: (
                _secondary_displacement_squeeze_pairs(
                    width, height, track, style, items,
                    geometry_cache=geometry_cache,
                )
            ),
            fill_section_time=lambda items: _apply_measured_section_time_fill(
                width, height, track, style, items,
                geometry_cache=geometry_cache,
            ),
            apply_animation_guard=lambda items, enforce_gap: (
                apply_animation_time_guard(
                    style,
                    items,
                    guard_ports,
                    enforce_inter_page_gap=enforce_gap,
                )
            ),
            clamp_page_exit_order=lambda items: _clamp_page_exit_order(
                style, items
            ),
        )

    return resolve_display_lines_for_style(
        track,
        style,
        display_line_compute_kwargs(style),
        StyleDisplayResolutionPorts(build=_build_display_ports),
        logical_w=logical_w,
        logical_h=logical_h,
    )


def _visible_lines_for_style(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> list[DisplayLine]:
    return resolve_visible_display_lines(
        track,
        t_ms,
        style,
        DisplayScheduleResolvers(display_lines=display_lines_for_style),
        logical_w=logical_w,
        logical_h=logical_h,
    )


def display_windows_for_style(
    track: TimingTrack,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> dict[int, tuple[int, int]]:
    """全部可渲染行的显示窗口：``track.lines`` 索引 → (上屏, 消失) 毫秒。

    与预览/导出使用同一套布局参数（含逐行手动覆盖），供字幕轨道 UI
    展示与编辑句子的显示/隐藏时间。
    """
    return resolve_display_windows(
        track,
        style,
        DisplayScheduleResolvers(display_lines=display_lines_for_style),
        logical_w=logical_w,
        logical_h=logical_h,
    )


def display_schedule_for_style(
    track: TimingTrack,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> dict[int, tuple[int, int, int]]:
    """Return ``line index -> (lane, display start, display end)``.

    Native/GPU backends consume this resolved schedule so pagination, manual
    display overrides and lane protection remain owned by the Painter oracle.
    """
    return resolve_display_schedule(
        track,
        style,
        DisplayScheduleResolvers(display_lines=display_lines_for_style),
        logical_w=logical_w,
        logical_h=logical_h,
    )


def build_track_layout_plan(
    track: TimingTrack,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> TrackLayoutPlan:
    """Resolve one plan through Painter's remaining geometry adapters."""
    return _build_semantic_layout_plan(
        track,
        style,
        LayoutPlanResolvers(
            display_lines=display_lines_for_style,
            page_offset_windows=resolved_page_offset_windows_for_style,
            char_intervals=resolved_char_intervals_for_line,
        ),
        logical_w=logical_w,
        logical_h=logical_h,
    )



def _signal_display_lines_for_style(
    track: TimingTrack,
    t_ms: int,
    style: Style,
    *,
    logical_w: int | None = None,
    logical_h: int | None = None,
) -> list[DisplayLine]:
    return _resolve_signal_display_lines(
        track,
        t_ms,
        style,
        _visible_lines_for_style,
        logical_w=logical_w,
        logical_h=logical_h,
    )


# ---------------------------------------------------------------------------
# 竖排（縦書き）
# ---------------------------------------------------------------------------

def _paint_line_vertical(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    line: TimingLine,
    t_ms: int,
    style: Style,
    *,
    column_x: int | None,
    lane: int | None = None,
    line_plan: LineLayoutPlan | None = None,
    squash: float = 0.0,
) -> None:
    """竖排单列渲染：字符上→下堆叠、卡拉ok 扫光上→下。

    默认走 :func:`_paint_line_vertical_layers`（整条路径迁入 LayerCompositor + bake 缓存，
    与横排一致）；``KROK_SUBTITLE_VERTICAL_LAYER=0`` 回退到 :func:`_paint_line_vertical_direct`
    逐帧直绘（亦作像素一致性 oracle）。两条路径像素一致。
    """
    source_line = line
    line = line_plan.render_line if line_plan is not None else _line_with_guide_symbol(line)
    layout = _layout_vertical_line(
        track, line, style, img_w, img_h,
        column_x=column_x, source_line=source_line,
        resolved_intervals=(
            line_plan.resolved_intervals if line_plan is not None else None
        ),
    )
    if layout is None:
        return
    if squash:
        scale_pudding(painter, layout.text_path.boundingRect(), style.font_size_px, squash)
    render = _paint_line_vertical_layers if _vertical_layer_enabled() else _paint_line_vertical_direct
    if style.scanline_shape == "energy_pulse" and effective_karaoke_scanline(style) and any(
        start <= t_ms < end for start, end in layout.intervals
    ):
        band = _vertical_fill_band(layout.cells, layout.intervals, t_ms, line=line,
                                   active_rubies=layout.active_rubies, ruby_main_progress_mode=style.ruby_main_progress_mode,
                                   reverse=line.wipe_reverse, karaoke_effect=effective_karaoke_animation(style))
        if band is not None:
            paint_energy_pulse(painter, lambda target: render(target, layout, line, t_ms, style),
                               layout.text_path.boundingRect(), band[0 if line.wipe_reverse else 1],
                               style.scanline_width_px, vertical=True)
        else:
            render(painter, layout, line, t_ms, style)
    else:
        render(painter, layout, line, t_ms, style)
    if style.sing_fx == "paw_stamp":
        # 足印绘在正文与脉冲外侧，竖排注音占右侧，足印取左侧。
        _paint_line_fx_particles(
            painter, layout, line, style, t_ms, _track_line_index(track, source_line),
            line_plan.display_start_ms if line_plan else None,
            line_plan.display_end_ms if line_plan else None, front=True,
        )


def _paint_line_vertical_direct(
    painter: QPainter,
    layout: _VerticalLineLayout,
    line: TimingLine,
    t_ms: int,
    style: Style,
) -> None:
    """Bind the legacy direct path to the vertical render owner."""

    _paint_line_vertical_direct_with_ports(
        painter,
        layout,
        line,
        t_ms,
        style,
        ports=_VERTICAL_LAYER_PORTS,
    )


def _vertical_after_clip_pad(style: Style) -> int:
    return _vertical_after_clip_pad_with_ports(
        style,
        ports=_VERTICAL_LAYER_PORTS,
    )


def _vertical_before_clip_pad(
    stroke_width: int,
    stroke2_width: int,
    before_glow_radius: int,
    shadow_dx: int,
    shadow_dy: int,
) -> int:
    return _vertical_before_clip_pad_with_ports(
        stroke_width,
        stroke2_width,
        before_glow_radius,
        shadow_dx,
        shadow_dy,
        raster=_VERTICAL_RASTER_PORTS,
    )


def _paint_line_vertical_layers(
    painter: QPainter,
    layout: _VerticalLineLayout,
    line: TimingLine,
    t_ms: int,
    style: Style,
) -> None:
    _paint_line_vertical_layers_with_ports(
        painter,
        layout,
        line,
        t_ms,
        style,
        compositor=_TEXT_RUN_COMPOSITOR,
        ports=_VERTICAL_LAYER_PORTS,
    )


def _paint_rubies_vertical(
    painter: QPainter,
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    line: TimingLine,
    intervals: list[tuple[int, int]],
    cells: list[tuple[int, int]],
    base_column_x: int,
    cell_w: int,
    t_ms: int,
    rubies: list[RubyAnnotation],
    style: Style,
) -> None:
    _paint_rubies_vertical_with_ports(
        painter,
        ruby_font,
        ruby_metrics,
        line,
        intervals,
        cells,
        base_column_x,
        cell_w,
        t_ms,
        rubies,
        style,
        ports=_VERTICAL_RUBY_PORTS,
    )


def _vertical_fill_band(
    cells: list[tuple[int, int]],
    intervals: list[tuple[int, int]],
    t_ms: int,
    *,
    line: TimingLine | None = None,
    active_rubies: list[RubyAnnotation] | None = None,
    ruby_main_progress_mode: str = "checkpoint_segments",
    reverse: bool = False,
    karaoke_effect: str = "none",
) -> tuple[int, int] | None:
    return _vertical_fill_band_with_ports(
        cells,
        intervals,
        t_ms,
        ports=_VERTICAL_PROGRESS_PORTS,
        line=line,
        active_rubies=active_rubies,
        ruby_main_progress_mode=ruby_main_progress_mode,
        reverse=reverse,
        karaoke_effect=karaoke_effect,
    )


def _paint_line(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    line: TimingLine,
    t_ms: int,
    style: Style,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    display_start_ms: int | None = None,
    display_end_ms: int | None = None,
    layout_cache_sig: tuple | None = None,
    resolved_style: Style | None = None,
    line_plan: LineLayoutPlan | None = None,
) -> None:
    style = resolved_style or _style_for_line_display_window(
        style, line, display_start_ms, display_end_ms
    )
    animation = line_animation_state(
        style,
        t_ms=t_ms,
        display_start_ms=display_start_ms if display_start_ms is not None else _line_start_ms(line),
        display_end_ms=display_end_ms if display_end_ms is not None else _line_end_ms(line),
        lane=lane,
    )
    if animation.opacity <= 0.0:
        return

    def draw_content(target: QPainter) -> None:
        target.save()
        try:
            if animation.dx or animation.dy:
                target.translate(animation.dx, animation.dy)
            _paint_line_static(
                target,
                img_w,
                img_h,
                track,
                line,
                t_ms,
                style,
                baseline_y=baseline_y,
                line_x=line_x,
                lane=lane,
                display_start_ms=display_start_ms,
                display_end_ms=display_end_ms,
                layout_cache_sig=layout_cache_sig,
                line_plan=line_plan,
                squash=animation.squash,
            )
        finally:
            target.restore()

    level = noise_level(
        style.entry_anim, style.exit_anim, style.entry_lead_ms, style.exit_fade_ms,
        display_start_ms if display_start_ms is not None else _line_start_ms(line),
        display_end_ms if display_end_ms is not None else _line_end_ms(line),
        _line_end_ms(line), t_ms,
    )

    def draw(target: QPainter) -> None:
        # 两端独立选效果，入场仅倒放字面处理的相位，歌词扫色与注音仍读取真实时钟。
        kind = style.entry_anim
        progress = 0.0
        if kind in VISUAL_EXIT_LABELS:
            start = display_start_ms if display_start_ms is not None else _line_start_ms(line)
            progress = entry_reverse_phase(t_ms, start, _line_start_ms(line), style.entry_lead_ms)
        is_entry = progress > 0
        if not is_entry and style.exit_anim in VISUAL_EXIT_LABELS:
            kind = style.exit_anim
            end = display_end_ms if display_end_ms is not None else _line_end_ms(line)
            progress = exit_progress(t_ms, _line_end_ms(line), end, style.exit_fade_ms)
        if progress > 0:
            field = visual_direction_field(kind, is_entry)
            direction = getattr(style, field) if field else None
            paint_visual_exit_layer(
                target, draw_content, kind, progress, style.font_size_px,
                style.vertical, direction, is_entry=is_entry,
            )
            return
        paint_noise_layer(target, draw_content, level, style.font_size_px, img_h)

    if animation.opacity < 1.0:
        _paint_through_opacity_layer(painter, animation.opacity, draw)
        return
    draw(painter)


def _paint_through_opacity_layer(
    painter: QPainter,
    opacity: float,
    draw,
) -> None:
    """Compose ``draw`` at full opacity, then blend the result once.

    Mirrors N3's ``LineFade`` → ``PushOpacityLayer`` (Direct2D
    ``PushLayer(LayerParameters{Opacity})``).  Setting the opacity on the painter
    instead applies it to every single draw call, so a glyph body stops covering
    its own edge, glow and shadow: those lower layers show through the
    semi-transparent body and the line appears to change colour mid-animation.

    The scratch buffer matches the target's device resolution and carries the
    same world transform, so the rasterization is identical to drawing straight
    onto the target -- only the final alpha blend differs.
    """

    device = painter.device()
    physical_w = max(int(device.width()), 1)
    physical_h = max(int(device.height()), 1)
    buffer = _opacity_layer_buffer(physical_w, physical_h)
    if buffer is None:
        # Nothing sane to compose into; keep drawing rather than dropping the
        # line, accepting the legacy per-call blending for this frame.
        painter.save()
        try:
            painter.setOpacity(painter.opacity() * opacity)
            draw(painter)
        finally:
            painter.restore()
        return
    buffer.setDevicePixelRatio(_device_pixel_ratio(device))
    buffer.fill(0)
    inner = QPainter(buffer)
    try:
        inner.setRenderHints(painter.renderHints())
        inner.setTransform(painter.transform())
        draw(inner)
    finally:
        inner.end()
    painter.save()
    try:
        painter.setOpacity(painter.opacity() * opacity)
        painter.resetTransform()
        painter.drawImage(QPointF(0.0, 0.0), buffer)
    finally:
        painter.restore()


def _device_pixel_ratio(device) -> float:
    getter = getattr(device, "devicePixelRatioF", None)
    if getter is None:
        getter = getattr(device, "devicePixelRatio", None)
    try:
        return max(float(getter()), 0.01) if getter is not None else 1.0
    except (TypeError, ValueError):
        return 1.0


def _opacity_layer_buffer(physical_w: int, physical_h: int) -> QImage | None:
    """Return a reusable scratch image, avoiding a per-frame allocation.

    Entry/exit animations run for a few hundred milliseconds at a time, so one
    cached buffer per size per thread keeps the steady state allocation-free.
    """

    cache = getattr(_OPACITY_LAYER_LOCAL, "buffers", None)
    if cache is None:
        cache = {}
        _OPACITY_LAYER_LOCAL.buffers = cache
    key = (physical_w, physical_h)
    buffer = cache.get(key)
    if buffer is None:
        buffer = QImage(
            physical_w, physical_h, QImage.Format.Format_ARGB32_Premultiplied
        )
        if buffer.isNull():
            return None
        if len(cache) >= 4:
            cache.clear()
        cache[key] = buffer
    return buffer


def _scanline_context(
    style: Style,
    fill_segments: list[_FillSegment] | None,
    t_ms: int,
    rtl: bool,
) -> tuple[_ScanlineParams, float] | None:
    """解析当前帧的扫字线上下文：``None`` 表示本帧不画（未开/未在走字/已完成）。"""

    if fill_segments is None or not effective_karaoke_scanline(style):
        return None
    front = _main_scanline_front(fill_segments, t_ms, rtl)
    if front is None:
        return None
    growth = 1.0
    for segment in fill_segments:
        start = int(segment.start_ms)
        end = int(segment.end_ms)
        if start <= t_ms <= end:
            duration = max(end - start, 1)
            grow_ms = min(180.0, max(float(duration) * 0.6, 40.0))
            raw = min(max((t_ms - start) / grow_ms, 0.0), 1.0)
            growth = raw * raw * (3.0 - 2.0 * raw)
            break
    return (
        replace(
            _scanline_params_for_style(style),
            time_ms=int(t_ms),
            column_growth=growth,
        ),
        front,
    )


def _paint_main_scanline_static(
    painter: QPainter,
    layout: _LineLayout,
    t_ms: int,
    style: Style,
    *,
    shape_fade: float = 1.0,
) -> None:
    """静态（非逐字过渡）路径的主文字扫字线：走字锋面处叠加高亮发光带。"""

    context = _scanline_context(style, layout.fill_segments, t_ms, layout.rtl)
    if context is None:
        return
    params, front = context
    for run in _text_glyph_runs(layout.text_layout, layout.has_inline_styles):
        path = _glyph_run_path(run, layout.baseline_y)
        rect = _glyph_run_rect(run, layout.baseline_y)
        _paint_scanline_strip(
            painter,
            path,
            rect,
            front=front,
            params=params,
            style=run[0].style,
            rtl=layout.rtl,
            colors=_effective_karaoke_colors(run[0].style),
            opacity=shape_fade,
        )


SCANLINE_SHAPE_FADE_IN_MS = 160
SCANLINE_SHAPE_FADE_OUT_MS = 220


def _scanline_shape_fade(
    t_ms: int,
    *,
    start_ms: int | None,
    end_ms: int | None,
    hold_until_ms: int | None = None,
) -> float:
    """柱体出现/消失的透明度包络：开场淡入、最后一个字唱完后再淡出。"""

    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return 1.0

    def smoothstep(value: float) -> float:
        progress = min(max(value, 0.0), 1.0)
        return progress * progress * (3.0 - 2.0 * progress)

    fade_in = smoothstep((float(t_ms) - start_ms) / SCANLINE_SHAPE_FADE_IN_MS)
    fade_out_start = max(
        int(hold_until_ms) if hold_until_ms is not None else start_ms,
        end_ms - SCANLINE_SHAPE_FADE_OUT_MS,
    )
    if t_ms <= fade_out_start or end_ms <= fade_out_start:
        return min(fade_in, 1.0)
    fade_out = smoothstep(
        (end_ms - float(t_ms)) / float(max(end_ms - fade_out_start, 1))
    )
    return min(fade_in, fade_out)


def _scanline_shape_source(
    layout: _LineLayout,
    t_ms: int,
    front: float,
    fallback_style: Style,
):
    """取锋面所在字符自己的角色配色与样式，供柱体/图片形态取色。

    普通高亮带逐 glyph run 取 ``effective_karaoke_colors(run[0].style)``；
    柱体/图片是行级 overlay，不能直接用 ``layout.colors``（行样式），
    否则多角色行会一直取到行级/第一个角色的配色。返回
    ``(KaraokeColors, Style)``：后者是几何参数（描边/装饰）的来源样式，
    解析不到具体字符时回落行样式。
    """

    render_line = layout.render_line
    line_colors = layout.colors
    if render_line is None or not layout.char_x_ranges:
        return line_colors, fallback_style
    index: int | None = None
    for position, (start, end) in enumerate(layout.intervals):
        if end > start and start <= t_ms <= end:
            index = position
            break
    if index is None:
        for position, (start, end) in enumerate(layout.intervals):
            if end > start and start <= t_ms:
                index = position
        if index is None and layout.intervals:
            index = 0
    if index is not None:
        glyphs = _role_glyphs_by_index(render_line, layout.text_layout)
        if 0 <= index < len(glyphs):
            glyph = glyphs[index]
            if glyph is not None:
                return (
                    _effective_karaoke_colors(glyph.style),
                    glyph.style,
                )
    # text layout 缺失（注音/缓存层路径）时按锋面找最近的字符。
    for position, (left, right) in enumerate(layout.char_x_ranges):
        if left <= front <= right:
            glyphs = _role_glyphs_by_index(render_line, layout.text_layout)
            if position < len(glyphs) and glyphs[position] is not None:
                return (
                    _effective_karaoke_colors(glyphs[position].style),
                    glyphs[position].style,
                )
    return line_colors, fallback_style


def _paint_scanline_shape_overlay(
    painter: QPainter,
    layout: _LineLayout,
    t_ms: int,
    style: Style,
    *,
    display_start_ms: int | None = None,
    display_end_ms: int | None = None,
    canvas_scale: float = 1.0,
) -> None:
    """把烈焰棒/水泡/自定义图片统一画在文字与注音之后（行级 overlay）。

    柱体不是字形内部的高亮带，而是覆盖在文字层/文字动画层/注音层之上的
    独立物体；必须在 ruby 画完后再落笔。这里用整行 rect 而不是逐 glyph
    run，避免注音行/text layer 路径拿不到主文字 runs 时柱体丢失。
    """

    shape = str(getattr(style, "scanline_shape", "band") or "band")
    if shape not in {"flame", "bubble", "image"}:
        return
    if not effective_karaoke_scanline(style):
        return
    if getattr(layout, "vertical", False):
        return
    context = _scanline_context(style, layout.fill_segments, t_ms, layout.rtl)
    if context is not None:
        params, front = context
    else:
        # 注音行/文本层路径的 fill_segments 可能是 ruby 专用的零时长段，
        # 主扫字线上下文会返回 None；改用字符实际区间推锋面，保证柱体仍画。
        params = replace(
            _scanline_params_for_style(style),
            time_ms=int(t_ms),
            column_growth=1.0,
        )
        front = None
        for index, (start, end) in enumerate(layout.intervals):
            if end <= start or not (start <= t_ms <= end):
                continue
            if index >= len(layout.char_x_ranges):
                break
            left, right = layout.char_x_ranges[index]
            ratio = (t_ms - start) / (end - start)
            if layout.rtl:
                ratio = 1.0 - ratio
            front = float(left) + (float(right) - float(left)) * ratio
            break
        if front is None:
            # 字符间空隙/行尾保持柱体可见：用上一字结束边或下一字起始边，
            # 避免柱体在字与字之间突然消失再出现；整行进出仍由 fade 包络控制。
            previous_edge: float | None = None
            next_edge: float | None = None
            for index, (start, end) in enumerate(layout.intervals):
                if end <= start or index >= len(layout.char_x_ranges):
                    continue
                left, right = layout.char_x_ranges[index]
                if end <= t_ms:
                    previous_edge = float(left if layout.rtl else right)
                elif start >= t_ms and next_edge is None:
                    next_edge = float(right if layout.rtl else left)
            front = previous_edge if previous_edge is not None else next_edge
        if front is None:
            return
    rect = layout.line_rect
    if rect is None or rect.height() <= 0.0 or rect.width() <= 0.0:
        return
    if display_start_ms is None and layout.intervals:
        display_start_ms = int(layout.intervals[0][0])
    if display_end_ms is None and layout.intervals:
        display_end_ms = int(layout.intervals[-1][1])
    fade = _scanline_shape_fade(
        int(t_ms),
        start_ms=display_start_ms,
        end_ms=display_end_ms,
        hold_until_ms=(
            int(layout.intervals[-1][1]) if layout.intervals else None
        ),
    )
    if fade <= 0.0:
        return
    target_top: float | None = None
    if layout.ruby_layouts:
        for ruby_layout in layout.ruby_layouts:
            ruby_metrics = ruby_layout.metrics or layout.ruby_metrics
            if ruby_metrics is None:
                continue
            ruby_top = float(ruby_layout.baseline_y - ruby_metrics.ascent())
            target_top = (
                ruby_top
                if target_top is None
                else min(target_top, ruby_top)
            )
        if target_top is not None:
            target_top -= float(style.font_size_px or rect.height()) * 0.20
    shape_colors, shape_style = _scanline_shape_source(
        layout, t_ms, front, style
    )
    if params.mode in {"follow_before", "follow_after", "brighten"}:
        state = (
            shape_colors.before
            if params.mode == "follow_before"
            else shape_colors.after
        )
        params = replace(params, shape_fill=state.text)
    gradient_line = QRectF(rect)
    if layout.signal_band_left is not None:
        gradient_line = QRectF(
            float(layout.signal_band_left),
            rect.top(),
            max(rect.right() - float(layout.signal_band_left), 1.0),
            rect.height(),
        )
    if shape == "image":
        # 自定义图片：锚点 = 走字锋面 x + 主文字垂直中心（line_rect 不含
        # 注音）；用户偏移在 paint_scanline_image 内部叠加。图片层不参与
        # utopia/整字放大变换（这里在逐字变换之外直接落笔）。
        _paint_scanline_image(
            painter,
            params=params,
            style=style,
            shape_colors=shape_colors,
            shape_style=shape_style,
            anchor_x=front,
            anchor_y=rect.center().y(),
            gradient_line=gradient_line,
            opacity=fade,
            canvas_scale=canvas_scale,
        )
        return
    _paint_scanline_column(
        painter,
        rect,
        front=front,
        params=params,
        colors=shape_colors,
        opacity=fade,
        font_px=float(style.font_size_px or rect.height()),
        target_top=target_top,
        gradient_line=gradient_line,
    )


STROKE_FLASH_MS = 240
STROKE_FLASH_ALPHA = 0.85
STROKE_FLASH_WIDTH_BOOST = 0.6
STROKE_FLASH_MIN_WIDTH_EM = 0.03


def _paint_stroke_flash_overlay(
    painter: QPainter,
    text_layout: _TextLayout,
    render_line: TimingLine,
    intervals: list[tuple[int, int]],
    baseline_y: int,
    t_ms: int,
    style: Style,
) -> None:
    """唱字描边闪光：每个字唱到后的 ``STROKE_FLASH_MS`` 内，沿字形轮廓闪白描边。

    与唱字动画档位正交（任意 karaoke_anim 可叠加），逐字独立触发；时间锚
    为字符唱字起点（与 C++ ch.startMs 同口径）。注音使用独立的音节时间。
    """
    if not style.karaoke_stroke_flash:
        return
    glyphs_by_index = _role_glyphs_by_index(render_line, text_layout)
    for index, glyph in enumerate(glyphs_by_index):
        if glyph is None or index >= len(intervals):
            continue
        char_text = render_line.chars[index].text if index < len(render_line.chars) else ""
        if not char_text or char_text.isspace():
            continue
        char_start = intervals[index][0]
        elapsed = t_ms - char_start
        if not (0 <= elapsed < STROKE_FLASH_MS):
            continue
        _paint_flash_contour(painter, _glyph_path(glyph, baseline_y), elapsed,
                             glyph.style.font_size_px, glyph.style.stroke_width_px,
                             style.stroke_flash_strength_pct)


def _paint_flash_contour(painter, path, elapsed, font_size, outline_width, strength_pct):
    """正文与注音共用 240ms 衰减曲线，强度仅控制描边不透明度。"""
    if strength_pct <= 0 or not 0 <= elapsed < STROKE_FLASH_MS:
        return
    flash = 1.0 - elapsed / STROKE_FLASH_MS
    width = max(outline_width, font_size * STROKE_FLASH_MIN_WIDTH_EM)
    alpha = int(STROKE_FLASH_ALPHA * 255 * flash * strength_pct / 100)
    pen = QPen(QColor(255, 255, 255, alpha), width * (1.0 + STROKE_FLASH_WIDTH_BOOST * flash))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.save()
    try:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPath(_stroke_outline_path(path, painter.worldTransform()))
    finally:
        painter.restore()


def _paint_ruby_flash(painter, layout, style, t_ms):
    """按已排版的注音位置和各音节独立的起唱时间绘制。"""
    for group in layout.ruby_layouts:
        timed = _ruby_visual_units_and_intervals(group.ruby)
        if not any(0 <= t_ms - start < STROKE_FLASH_MS for _, (start, _) in timed):
            continue
        if layout.rtl:
            timed = list(reversed(timed))
        units = _ruby_layout_units([unit for unit, _ in timed], group.metrics or layout.ruby_metrics,
                                   group.x, group.target_width, style=group.style, base_text=group.ruby.kanji)
        for (unit, x, _), (_, (start, _)) in zip(units, timed):
            if not 0 <= t_ms - start < STROKE_FLASH_MS:
                continue
            font = _build_ruby_font_for_text(group.style, unit)
            path, _ = _ruby_text_path_and_rect(unit, font, QFontMetrics(font), x, group.baseline_y, None)
            _paint_flash_contour(painter, path, t_ms - start, font.pixelSize(),
                                 _ruby_stroke_width(group.style), style.stroke_flash_strength_pct)


_FX_SPRITE_PATH_CACHE: dict[str, QPainterPath] = {}



def _fx_sprite_path(name: str) -> QPainterPath:
    """按名称构建（并缓存）中心原点、±500 em 空间的粒子 sprite 轮廓。"""
    cached = _FX_SPRITE_PATH_CACHE.get(name)
    if cached is not None:
        return cached
    from krok_helper.subtitle_render.engine.render.effects.particles import FX_SPRITES

    commands = FX_SPRITES[name]["path_commands"]
    path = QPainterPath()
    current = QPointF(0.0, 0.0)
    for command in commands:
        kind = command[0]
        if kind == "M":
            current = QPointF(float(command[1]), float(command[2]))
            path.moveTo(current)
        elif kind == "L":
            current = QPointF(float(command[1]), float(command[2]))
            path.lineTo(current)
        elif kind == "C":
            current = QPointF(float(command[5]), float(command[6]))
            path.cubicTo(
                QPointF(float(command[1]), float(command[2])),
                QPointF(float(command[3]), float(command[4])),
                current,
            )
        elif kind == "Q":
            current = QPointF(float(command[3]), float(command[4]))
            path.quadTo(
                QPointF(float(command[1]), float(command[2])),
                current,
            )
        elif kind == "Z":
            path.closeSubpath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    _FX_SPRITE_PATH_CACHE[name] = path
    return path


def _fx_fill_color_at(fill, position: float) -> QColor:
    """按位置采样一份 PaintFill（0..1）：渐变线性插值、拼色分段常数。

    与 D2D 侧 ``colorAt(paint, p)`` 镜像（8bit 通道线性插值，两端同式）。
    """

    stops = (
        fill.split_stops
        if fill.mode == "split_vertical"
        else fill.gradient_stops
    ) or [(0, fill.start_color), (100, fill.end_color)]
    points = sorted(
        (float(pos) / 100.0, _valid_color(str(color), "#FFFFFF")) for pos, color in stops
    )
    if not points:
        return QColor("#FFFFFF")
    if fill.mode == "split_vertical":
        # 拼色带语义（与 createPaintBrush 的重复停止点硬边一致）：每个
        # 停止点标记**该色起点**，取最后一个起点 ≤ position 的颜色。
        active = points[0][1]
        for pos, color in points:
            if position >= pos:
                active = color
            else:
                break
        return active
    if position <= points[0][0]:
        return points[0][1]
    for index in range(len(points) - 1):
        p0, c0 = points[index]
        p1, c1 = points[index + 1]
        if position <= p1:
            span = p1 - p0
            t = (position - p0) / span if span > 0.0 else 0.0
            r0, g0, b0, a0 = c0.red(), c0.green(), c0.blue(), c0.alpha()
            r1, g1, b1, a1 = c1.red(), c1.green(), c1.blue(), c1.alpha()
            return QColor(
                int(round(r0 + (r1 - r0) * t)),
                int(round(g0 + (g1 - g0) * t)),
                int(round(b0 + (b1 - b0) * t)),
                int(round(a0 + (a1 - a0) * t)),
            )
    return points[-1][1]


# 粒子装饰笔刷缓存：em 框恒为 ±500，同一填充签名全帧
# 全粒子复用一把笔刷——线性渐变是逐停止点构造，逐 burst 逐
# 帧重建曾是 CPU 粒子路径的性能大头（2026-10 用户口径：用过的粒子+角色
# 组合只烘焙一次）。拼色笔刷在 fills 侧已按 (高=1000, 停止点) 缓存，纯色
# 构造极廉价，均不入本缓存；图片笔刷自管失效，同样直通。
_FX_BRUSH_CACHE_MAX = 32
_FX_BRUSH_CACHE: "OrderedDict[tuple, QBrush]" = OrderedDict()
_FX_BRUSH_CACHE_LOCK = Lock()


def _fx_particle_brush(fill) -> QBrush:
    """精灵烘焙用的层笔刷：线性渐变按签名缓存；solid/split/image 直通
    （split 在 fills 侧已缓存、image 自管失效、solid 构造极廉价）。"""

    from krok_helper.subtitle_render.engine.render.effects.fills import (
        linear_gradient_brush,
    )

    em_rect = QRectF(-500.0, -500.0, 1000.0, 1000.0)
    if fill.mode not in {"gradient_horizontal", "gradient_vertical"}:
        return _brush_for_fill(fill, em_rect)
    key = ("linear", _fill_signature(fill))
    with _FX_BRUSH_CACHE_LOCK:
        cached = _FX_BRUSH_CACHE.get(key)
        if cached is not None:
            _FX_BRUSH_CACHE.move_to_end(key)
            return cached
    brush = linear_gradient_brush(
        fill,
        em_rect,
        0 if fill.mode == "gradient_horizontal" else 90,
    )
    with _FX_BRUSH_CACHE_LOCK:
        if len(_FX_BRUSH_CACHE) >= _FX_BRUSH_CACHE_MAX:
            _FX_BRUSH_CACHE.popitem(last=False)
        _FX_BRUSH_CACHE[key] = brush
    return brush


# 整粒子精灵烘焙缓存（2026-10 用户口径：一只粒子只烘焙一次，之后全部
# 是针对该精灵的变换动画）：键 = sprite 形状 × 填充 × 描边/二重描边（含
# 宽度），值 = (包络半宽 em, 512px ARGB 精灵图)。
_FX_SPRITE_IMAGE_CACHE_MAX = 24
_FX_SPRITE_IMAGE_CACHE: "OrderedDict[tuple, tuple[float, QImage]]" = OrderedDict()


def _fx_baked_sprite_image(
    sprite_name: str,
    fill,
    stroke_fill,
    stroke2_fill,
    stroke_em: float,
    stroke2_em: float,
) -> tuple[float, QImage]:
    """返回 (包络半宽 em, 精灵图)；键含全部绘制输入，全粒子复用。

    涟漪的非横向渐变不走精灵（每环颜色随扩散进度变化，无法烘成单张）
    ——由 ``_paint_line_fx_particles`` 按径向采样逐环实心绘制。
    """

    key = (
        sprite_name,
        _fill_signature(fill),
        _fill_signature(stroke_fill) if stroke_fill is not None else None,
        _fill_signature(stroke2_fill) if stroke2_fill is not None else None,
        round(stroke_em, 2),
        round(stroke2_em, 2),
    )
    with _FX_BRUSH_CACHE_LOCK:
        cached = _FX_SPRITE_IMAGE_CACHE.get(key)
        if cached is not None:
            _FX_SPRITE_IMAGE_CACHE.move_to_end(key)
            return cached
    # 包络：sprite ±500 em + 描边笔宽的一半（±2em 余量）。
    extent = min(500.0 + (stroke_em + stroke2_em) * 0.5 + 2.0, 1024.0)
    size = 512
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    bake = QPainter(image)
    try:
        bake.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bake.scale(size / (extent * 2.0), size / (extent * 2.0))
        bake.translate(extent, extent)
        path = _fx_sprite_path(sprite_name)
        if stroke2_em >= 1.0:
            pen2 = QPen(
                _fx_particle_brush(stroke2_fill), stroke_em + stroke2_em
            )
            pen2.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
            bake.setPen(pen2)
            bake.drawPath(path)
        if stroke_em >= 1.0:
            pen = QPen(_fx_particle_brush(stroke_fill), stroke_em)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            bake.setPen(pen)
            bake.drawPath(path)
        bake.setPen(Qt.PenStyle.NoPen)
        bake.setBrush(_fx_particle_brush(fill))
        bake.drawPath(path)
    finally:
        bake.end()
    entry = (extent, image)
    with _FX_BRUSH_CACHE_LOCK:
        if len(_FX_SPRITE_IMAGE_CACHE) >= _FX_SPRITE_IMAGE_CACHE_MAX:
            _FX_SPRITE_IMAGE_CACHE.popitem(last=False)
        _FX_SPRITE_IMAGE_CACHE[key] = entry
    return entry


def _line_particle_tail_end_ms(item, style: Style) -> int | None:
    """行 `LineLayoutPlan` 的粒子终点（按传入样式对象身份缓存）。

    ``plan_line_bursts`` 对整行规划一次即可得到与渲染完全一致的 burst 时间
    窗；plan 重绑（样式变化）会产出新的 item / 样式对象，缓存自然失效。
    同一 plan 内每行只会真正规划一次，随后每帧的尾奏判定是 O(1)。

    入参必须与 ``_paint_line_fx_particles`` 同口径（``item.render_line``、
    ``item.resolved_intervals``、空格可见掩码）：星光/扫字线的逐字错峰按
    可见槽位分配，掩码不同会让淘汰界小于真实绘制终点，CPU 提前裁掉粒子。
    """

    from krok_helper.subtitle_render.engine.render.effects.particles import (
        line_particle_tail_end_ms,
    )

    cached = getattr(item, "_particle_tail_cache", None)
    if cached is not None and cached[0] is style:
        return cached[1]
    render_line = item.render_line or item.line
    char_visible = [
        not str(getattr(char, "text", "") or "").isspace()
        for char in render_line.chars
    ]
    tail_end = line_particle_tail_end_ms(
        style,
        int(item.track_index),
        item.display_start_ms,
        item.display_end_ms,
        _line_end_ms(render_line),
        item.resolved_intervals,
        char_visible=char_visible,
    )
    object.__setattr__(item, "_particle_tail_cache", (style, tail_end))
    return tail_end


def _exit_particle_tail_items(
    style: Style,
    layout_plan,
    display_lines: list[DisplayLine],
    t_ms: int,
) -> list:
    """t 时刻仍需续播粒子的行（显示窗已结束、粒子未到自然终点）。

    2026-10 分离口径：粒子发射恒按标准速率且完整播放，行消失后由
    退场尾奏通道续播；本函数同时服务 paint_frame 的空内容早退判定
    （没有可见行但仍有尾奏粒子时不能提前返回）。

    淘汰界直接取本行**全部** burst 的自然终点（``line_particle_tail_end_ms``，
    与 GPU 侧扫描行 bursts 的判定同源）——「粒子速度调整」减速后入场/唱字/
    扫字线粒子也可能越过显示窗终点，原先按退场档位常量推算的解析式跟不上。
    退场动画必须属于粒子档（GPU ``particleExitTail`` 的同一条件），否则
    行文本消失后 GPU 也不会再画粒子。
    """

    from krok_helper.subtitle_render.domain.timing import EXIT_PARTICLE_ANIMS

    if style.vertical or layout_plan is None:
        return []
    visible_ids = {id(display_line.line) for display_line in display_lines}
    items = []
    for item in layout_plan.lines:
        line = item.line
        if (
            id(line) in visible_ids
            or item.display_start_ms is None
            or item.display_end_ms is None
            or not (item.display_end_ms <= t_ms)
        ):
            continue
        line_style = item.animation_style or style
        exit_anim = str(getattr(line_style, "exit_anim", "none") or "none")
        if exit_anim not in EXIT_PARTICLE_ANIMS:
            continue
        tail_end = _line_particle_tail_end_ms(item, line_style)
        if tail_end is None or t_ms >= tail_end:
            continue
        items.append(item)
    return items


def _entry_particle_prelude_items(
    style: Style,
    layout_plan,
    display_lines: list[DisplayLine],
    t_ms: int,
) -> list:
    """t 时刻即将出现（显示窗尚未开始）且入场粒子已提前发射的行。

    2026-10-22 用户口径：文字逐字渐显窗口不变，下落风格入场粒子整体
    前移 20% 寿命发射——这段提前量由本通道在显示窗前播放粒子。与退场
    尾奏对称；竖排无粒子，直接跳过。
    """
    from krok_helper.subtitle_render.engine.render.effects.particles import (
        CHAR_TIME_OFFSETS_MS,
        fall_entry_lead_ms,
    )

    if style.vertical or layout_plan is None:
        return []
    visible_ids = {id(display_line.line) for display_line in display_lines}
    items = []
    for item in layout_plan.lines:
        line = item.line
        if (
            id(line) in visible_ids
            or item.display_start_ms is None
            or item.display_end_ms is None
        ):
            continue
        line_style = item.animation_style or style
        entry_anim = str(getattr(line_style, "entry_anim", "none") or "none")
        lead = fall_entry_lead_ms(entry_anim)
        if lead <= 0 or int(getattr(line_style, "entry_lead_ms", 0) or 0) <= 0:
            continue
        start_ms = int(item.display_start_ms) - lead
        # 行级相位 + 逐字抖动只会让 burst 更早或更晚，窗口取最早可能起点。
        earliest_ms = start_ms + min(CHAR_TIME_OFFSETS_MS)
        if not (earliest_ms <= int(t_ms) < int(item.display_start_ms)):
            continue
        items.append(item)
    return items


def _paint_particle_only_items(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    style: Style,
    t_ms: int,
    items,
    *,
    baselines: dict[int, int],
    layout_cache_sig: tuple | None,
) -> None:
    """行显示窗之外**仅续播粒子**（文字/注音/发光全部不画）。

    入退场分离口径的两个通道共用：入场预演（显示窗开始前）与退场尾奏
    （显示窗结束后）。GPU 侧 d2d_backend_render 的 particleEntryPrelude /
    particleExitTail 分支同口径；竖排无粒子，直接跳过。
    """
    for item in items:
        line = item.line
        line_style = item.animation_style or style
        lane = item.lane if style.dual_line_layout else None
        if lane is not None and lane in baselines:
            baseline_y = baselines[lane]
        else:
            alone = _resolve_display_baselines(
                img_h,
                track,
                [DisplayLine(
                    line=line,
                    lane=item.lane,
                    display_start_ms=item.display_start_ms,
                    display_end_ms=item.display_end_ms,
                )],
                style,
            )
            baseline_y = alone.get(item.lane, img_h // 2)
        layout = _layout_line(
            track, line, line_style, img_w, img_h,
            baseline_y=baseline_y, line_x=None, lane=lane,
            cache_sig=layout_cache_sig,
            line_plan=item,
        )
        if layout is None:
            continue
        render_line = layout.render_line or line
        line_index = _track_line_index(track, line)
        painter.save()
        try:
            _paint_line_fx_particles(
                painter,
                layout,
                render_line,
                line_style,
                t_ms,
                line_index,
                item.display_start_ms,
                item.display_end_ms,
                front=False,
            )
            _paint_line_fx_particles(
                painter,
                layout,
                render_line,
                line_style,
                t_ms,
                line_index,
                item.display_start_ms,
                item.display_end_ms,
                front=True,
            )
        finally:
            painter.restore()


def _paint_line_fx_particles(
    painter: QPainter,
    layout: _LineLayout | _VerticalLineLayout,
    render_line: TimingLine,
    style: Style,
    t_ms: int,
    line_index: int,
    display_start_ms: int | None,
    display_end_ms: int | None,
    *,
    front: bool,
) -> None:
    """行级装饰粒子（星光闪烁/涟漪光环/唱字闪烁·音符）。

    burst 规划与渲染 IR 同源（plan_line_bursts），锚点用 painter 自身布局
    解析；轨迹见 particles.burst_particles_at（与 C++ 镜像）。竖排支持猫爪点拍。
    颜色模式非单色时 burst 带 ``paint`` 装饰规格：sprite 按完整 PaintFill
    绘制（渐变/拼色直接复用、描边/二重描边同比缩放），涟漪的非横向渐变
    做径向映射（每环按扩散进度在渐变轴上采样实心色）——与 D2D 侧同口径。
    """
    if style.vertical and (not front or style.sing_fx != "paw_stamp"):
        return
    # 早退护栏与退场尾奏淘汰界共用 particles.line_has_fx_particles：sparkle/
    # ripple/note 既是入退场动画也携带粒子，assemble/dissolve 同理，扫字线
    # 特效也走粒子通道。名单只在 particles.py 维护一份。
    from krok_helper.subtitle_render.engine.render.effects.particles import (
        burst_particles_at,
        line_has_fx_particles,
        plan_line_bursts,
        sprite_for_kind,
    )
    if not line_has_fx_particles(style):
        return

    display_start = (
        int(display_start_ms) if display_start_ms is not None else _line_start_ms(render_line)
    )
    display_end = (
        int(display_end_ms) if display_end_ms is not None else _line_end_ms(render_line)
    )
    # 布局级缓存：char_styles 解析（replace 整份 Style）与 burst 规划
    #（含装饰规格构建）都与 t 无关、只随样式/显示窗变化——逐帧重算曾是
    # CPU 粒子路径的大头。键对象被条目强引用，防 id() 复用串缓存。
    plan_cache = getattr(layout, "_fx_plan_cache", None)
    if (
        plan_cache is None
        or plan_cache[0] is not style
        or plan_cache[1] is not render_line
        or plan_cache[2] != display_start
        or plan_cache[3] != display_end
        or plan_cache[4] != line_index
    ):
        # 「跟随字体」逐字取角色配色：与 GPU protocol 同一解析式（歌手
        # 方案已并入行样式，字符 role_label 再叠加）。行内英数描宽的
        # 拉丁变体不参与（两条后端统一用角色轨口径，避免逐字拉丁差异
        # 造成两端正宗分歧）。
        char_styles = [
            _style_for_role(style, getattr(ch, "role_label", None))
            for ch in render_line.chars
        ]
        bursts = plan_line_bursts(
            style,
            line_index,
            display_start,
            display_end,
            _line_end_ms(render_line),
            layout.intervals,
            char_visible=[
                not str(getattr(ch, "text", "") or "").isspace()
                for ch in render_line.chars
            ],
            char_styles=char_styles,
            reverse=not style.vertical and bool(layout.rtl),
        )
        # LineLayout 是 frozen dataclass：绕过 __setattr__ 挂缓存。
        object.__setattr__(
            layout,
            "_fx_plan_cache",
            (
                style,
                render_line,
                display_start,
                display_end,
                line_index,
                char_styles,
                bursts,
            ),
        )
    else:
        bursts = plan_cache[6]
    if not bursts:
        return
    char_x_ranges = () if style.vertical else layout.char_x_ranges
    metrics = layout.metrics
    bounds = layout.line_rect if style.vertical else layout.content_bounds
    line_left, line_right = bounds.left(), bounds.right()
    line_center_x = (line_left + line_right) / 2.0
    line_center_y = bounds.center().y() if style.vertical else (
        layout.baseline_y - metrics.ascent() + metrics.height() / 2.0
    )
    line_box_w = float(line_right - line_left)
    line_box_h = float(metrics.height())
    # 颜色按 burst 下发（plan_line_bursts 已按颜色模式解析；入退场动画
    # 粒子默认固定白档）——与 D2D 侧 burst.color 同口径。非单色模式另带
    # ``paint`` 完整装饰规格：填充/描边按 PaintFill 绘制（sprite 为 ±500
    # em 空间，笔刷逻辑坐标同样用 em 框，随粒子的平移/旋转/缩放变换，
    # 并按填充签名缓存复用）。
    brushes: dict[str, QBrush] = {}
    radial_brushes: dict[float, QBrush] = {}
    for burst in bursts:
        if bool(burst["front"]) != front or not (burst["start_ms"] <= t_ms <= burst["end_ms"]):
            continue
        if style.vertical and burst["kind"] != "paw_stamp":
            continue
        spec = burst.get("paint")
        burst_size = float(burst["size_px"])
        kind = str(burst["kind"])
        # 火形/雷形/音符族造型可随 burst 下发（规划器按固定伪随机表轮换）；
        # 未指定时回落到 kind 的默认 sprite。烘焙精灵也必须按 sprite 名缓存
        # ——按 kind 缓存会让同一 kind 的不同造型复用第一张烘焙图。
        sprite_name = str(burst.get("sprite") or sprite_for_kind(kind))
        # 行锚点星光的逐字颜色表（跟随模式 + 联动入退场）：动画不动，
        # 每颗粒子按落点所在字符取该字角色的颜色。
        char_colors = burst.get("char_colors")
        if char_colors and burst["anchor"] != "line":
            char_colors = None
        if spec is not None:
            fill = _paint_fill_from_dict(spec["fill"])
            stroke_fill = _paint_fill_from_dict(spec["stroke"])
            stroke2_fill = _paint_fill_from_dict(spec["stroke2"])
            stroke_em = (
                float(spec["stroke_width_px"]) / max(burst_size, 1.0) * 1000.0
            )
            stroke2_em = (
                float(spec["stroke2_width_px"]) / max(burst_size, 1.0) * 1000.0
            )
            # 装饰层（取色层级 +装饰/全有）：kind=shadow/glow 由来源角色
            # 方案的 decoration_kind 选定（规划期解析、随 burst 下发；
            # 2026-10 用户口径：装饰不固定阴影）。
            decor_spec = spec.get("decor")
            if isinstance(decor_spec, dict) and str(
                decor_spec.get("kind", "") or ""
            ) in {"shadow", "glow"}:
                decor_kind = str(decor_spec["kind"])
                decor_fill = _paint_fill_from_dict(decor_spec["fill"])
                decor_dx = float(decor_spec.get("offset_x_px", 0.0) or 0.0)
                decor_dy = float(decor_spec.get("offset_y_px", 0.0) or 0.0)
                decor_radius = float(decor_spec.get("radius_px", 0.0) or 0.0)
                decor_concentration = int(
                    decor_spec.get("concentration_level", 0) or 0
                )
            else:
                decor_kind = ""
                decor_fill = None
                decor_dx = 0.0
                decor_dy = 0.0
                decor_radius = 0.0
                decor_concentration = 0
            # 涟漪 + 非横向渐变（纵向渐变/拼色）→ 径向映射：渐变轴映射到
            # 半径方向，每颗环按自己的扩散进度在渐变轴上采样一个实心色
            #（内圈新环=起点色，外圈老环=终点色；环是发丝线，跨环带的
            # 渐变本就不可见）。每环颜色随生命期变化，不能烘成单张精灵。
            radial_ring = kind == "ripple" and fill.mode in {
                "gradient_vertical",
                "split_vertical",
            }
            # 横向渐变（任意层）→ 行级映射：文字的横向渐变以整条显示行为
            # 跨度（fill_brush_rect 的 horizontal_bounds / GPU fillBounds），
            # 粒子若在自身小框里重走整段渐变就与行配色口径不一致
            #（2026-10 用户实测发现）。改为每颗粒子按其在行内的横向位置
            # 采样实心色——粒子群整体还原行级色带。逐粒子换色，不能烘精
            # 灵；其余层（非横向渐变描边等）走矢量绘制。
            horizontal_mapped = (
                fill.mode == "gradient_horizontal"
                or (stroke_em >= 1.0 and stroke_fill.mode == "gradient_horizontal")
                or (
                    stroke2_em >= 1.0
                    and stroke2_fill.mode == "gradient_horizontal"
                )
            )
            if radial_ring or horizontal_mapped:
                sprite_image = None
                sprite_extent = 512.0
                hgrad_box = None
                if horizontal_mapped:
                    box = getattr(layout, "horizontal_gradient_rect", None)
                    if box is None or box.width() <= 0.0:
                        box = QRectF(line_left, 0.0, max(line_right - line_left, 1.0), 1.0)
                    hgrad_box = box
            else:
                # 其余配方：整粒子精灵（含描边）只烘焙一次，逐粒子是一次
                # 平移/旋转/缩放的平滑贴图。
                sprite_extent, sprite_image = _fx_baked_sprite_image(
                    sprite_name,
                    fill,
                    stroke_fill if stroke_em >= 1.0 else None,
                    stroke2_fill if stroke2_em >= 1.0 else None,
                    stroke_em,
                    stroke2_em,
                )
        else:
            fill = None
            radial_ring = False
            horizontal_mapped = False
            hgrad_box = None
            sprite_image = None
            sprite_extent = 512.0
            decor_kind = ""
            decor_fill = None
            decor_dx = 0.0
            decor_dy = 0.0
            decor_radius = 0.0
            decor_concentration = 0
            color_key = str(burst["color"])
            fill_brush = brushes.get(color_key)
            if fill_brush is None:
                fill_brush = QBrush(_valid_color(color_key, "#FFFFFF"))
                brushes[color_key] = fill_brush
        if decor_kind == "glow":
            from krok_helper.subtitle_render.engine.render.elements.horizontal.transitions import (
                GLOW_HALO_STROKES as glow_halo_strokes,
            )
        else:
            glow_halo_strokes = ()
        if style.vertical:
            char_index = int(burst["char_index"])
            top, bottom = layout.cells[char_index]
            box_w, box_h = float(layout.cell_w), float(bottom - top)
            origin_x = layout.column_x - box_w * .5 - burst_size * .63
            origin_y = (top + bottom) * .5
        elif burst["anchor"] == "char":
            char_index = int(burst["char_index"])
            if char_index >= len(char_x_ranges):
                continue
            char_left, char_right = char_x_ranges[char_index]
            origin_x = (char_left + char_right) / 2.0
            # 字符垂直中心（与 C++ pivotY 同口径；求值器再按需上移）。
            origin_y = (
                layout.baseline_y - metrics.ascent() + metrics.height() / 2.0
            )
            box_w = float(char_right - char_left)
            box_h = float(metrics.height())
            if kind == "paw_stamp":
                # 下置注音也属于歌词占用的空间，足印应落在对应读音的下方。
                edge = origin_y + box_h * .5
                for reading in layout.ruby_layouts:
                    if char_index in reading.indices:
                        edge = max(edge, reading.gradient_rect.bottom())
                origin_y = edge + burst_size * .63
        else:
            origin_x = line_center_x
            origin_y = line_center_y
            # sparkle 需要整行盒：粒子铺满整句并按横向位置扫过。
            box_w = line_box_w
            box_h = line_box_h
        # 火形/雷形预设可随 burst 下发（规划器按固定伪随机表轮换）；
        # 未指定时回落到 kind 的默认 sprite。
        sprite = _fx_sprite_path(sprite_name)
        for state in burst_particles_at(burst, t_ms, origin_x, origin_y, box_w, box_h):
            if state.alpha <= 0.0 or state.size_px <= 0.0:
                continue
            painter.save()
            try:
                particle_opacity = painter.opacity() * state.alpha
                painter.setOpacity(particle_opacity)
                if decor_fill is not None and decor_kind == "shadow":
                    # 装饰层·阴影（取色层级 +装饰/全有，来源方案
                    # decoration_kind=shadow）：整剪影（外层轮廓笔宽 =
                    # 描边+二重描边，与文字 paint_shadow_silhouette 同口径）
                    # 以装饰色画在行空间常量偏移处——先于旋转/缩放平移到
                    # (x+dx, y+dy)，保证偏移方向不随粒子自转。
                    painter.save()
                    try:
                        painter.translate(
                            state.x + decor_dx, state.y + decor_dy
                        )
                        painter.rotate(state.rotation_deg)
                        scale_x = state.size_px / 1000.0 * state.stretch_x
                        scale_y = state.size_px / 1000.0 * state.stretch_y
                        painter.scale(scale_x, scale_y)
                        painter.setRenderHint(
                            QPainter.RenderHint.Antialiasing, True
                        )
                        decor_brush = _fx_particle_brush(decor_fill)
                        outer_em = stroke_em + stroke2_em
                        if outer_em >= 1.0:
                            pen_shadow = QPen(decor_brush, outer_em)
                            pen_shadow.setJoinStyle(
                                Qt.PenJoinStyle.RoundJoin
                            )
                            pen_shadow.setCapStyle(
                                Qt.PenCapStyle.RoundCap
                            )
                            painter.setPen(pen_shadow)
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            painter.drawPath(sprite)
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(decor_brush)
                        painter.drawPath(sprite)
                    finally:
                        painter.restore()
                elif decor_fill is not None and decor_kind == "glow":
                    # 装饰层·发光（decoration_kind=glow）：多级描边近似高斯
                    # 弥散晕（与 glow 转场既有配方 GLOW_HALO_STROKES 同源）；
                    # 浓度档决定叠加趟数（blur 半径递减，与文字
                    # glow_blur_radii 的 passes 口径一致）。偏移为零（不做
                    # 位移），半径按粒子尺寸基准折算 em。
                    pass_count = max(1, decor_concentration + 1)
                    if decor_radius > 0.0:
                        painter.save()
                        try:
                            painter.translate(state.x, state.y)
                            painter.rotate(state.rotation_deg)
                            scale_x = state.size_px / 1000.0 * state.stretch_x
                            scale_y = state.size_px / 1000.0 * state.stretch_y
                            painter.scale(scale_x, scale_y)
                            painter.setRenderHint(
                                QPainter.RenderHint.Antialiasing, True
                            )
                            decor_brush = _fx_particle_brush(decor_fill)
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            # QPen(QBrush) 重载要求宽度——占位 1.0，
                            # 逐级 setWidthF。
                            pen_glow = QPen(decor_brush, 1.0)
                            pen_glow.setJoinStyle(
                                Qt.PenJoinStyle.RoundJoin
                            )
                            pen_glow.setCapStyle(
                                Qt.PenCapStyle.RoundCap
                            )
                            burst_size_px = max(float(burst_size), 1.0)
                            for pass_index in range(pass_count):
                                pass_radius = (
                                    decor_radius
                                    * (pass_count - pass_index)
                                    / pass_count
                                )
                                if pass_radius <= 0.0:
                                    continue
                                spread_em = (
                                    pass_radius / burst_size_px * 1000.0
                                )
                                for width_factor, strength in glow_halo_strokes:
                                    width_em = spread_em * width_factor
                                    if width_em < 0.5:
                                        continue
                                    pen_glow.setWidthF(width_em)
                                    painter.setPen(pen_glow)
                                    painter.setOpacity(
                                        particle_opacity * strength
                                    )
                                    painter.drawPath(sprite)
                        finally:
                            painter.setOpacity(particle_opacity)
                            painter.restore()
                if decor_fill is None and kind in ("flame", "flame_alt"):
                    # 火舌边缘柔化：同剪影放大 1.55× 的低透明度副本叠在
                    # 主剪影之下，近似 Aeg 模板的 \blur（矢量路径没有模糊
                    # 渲染，双层半影把硬边防读成“树叶”的问题压下去）。
                    painter.save()
                    try:
                        painter.translate(state.x, state.y)
                        painter.rotate(state.rotation_deg)
                        halo = state.size_px * (
                            1.70 if kind == "flame" else 1.50
                        ) / 1000.0
                        painter.scale(
                            halo * state.stretch_x,
                            halo * state.stretch_y,
                        )
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(fill_brush)
                        painter.setOpacity(
                            particle_opacity
                            * (0.24 if kind == "flame" else 0.18)
                        )
                        painter.drawPath(sprite)
                    finally:
                        painter.restore()
                painter.translate(state.x, state.y)
                painter.rotate(state.rotation_deg)
                scale_x = state.size_px / 1000.0 * state.stretch_x
                scale_y = state.size_px / 1000.0 * state.stretch_y
                painter.scale(scale_x, scale_y)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                if char_colors:
                    # 落点 → 字符：线性找包含 state.x 的字符区间（越界钳到
                    # 首末字符——间隙/行边距归就近字符）。
                    index = 0
                    for probe in range(len(char_x_ranges)):
                        left, right = char_x_ranges[probe]
                        if state.x < (left + right) * 0.5:
                            break
                        index = probe
                    color_key = str(char_colors[min(index, len(char_colors) - 1)])
                    brush = brushes.get(color_key)
                    if brush is None:
                        brush = QBrush(_valid_color(color_key, "#FFFFFF"))
                        brushes[color_key] = brush
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(brush)
                    painter.drawPath(sprite)
                    continue
                if horizontal_mapped:
                    # 行内横向位置采样（量化 1/32，与 GPU 同口径）：横向渐
                    # 变层取该位置的实心色，其余层（纵向渐变/纯色描边）用
                    # 配方缓存笔刷照常矢量绘制。
                    fraction = (
                        (state.x - hgrad_box.left()) / max(hgrad_box.width(), 1.0)
                    )
                    fraction = min(max(fraction, 0.0), 1.0)
                    fraction = min(round(fraction * 32.0), 32) / 32.0

                    def _mapped_brush(layer_fill):
                        if layer_fill.mode != "gradient_horizontal":
                            return None  # 调用方回退配方笔刷
                        key = ("h", _fill_signature(layer_fill), fraction)
                        with _FX_BRUSH_CACHE_LOCK:
                            cached = _FX_BRUSH_CACHE.get(key)
                            if cached is not None:
                                _FX_BRUSH_CACHE.move_to_end(key)
                                return cached
                        brush = QBrush(
                            _fx_fill_color_at(layer_fill, fraction)
                        )
                        with _FX_BRUSH_CACHE_LOCK:
                            if len(_FX_BRUSH_CACHE) >= _FX_BRUSH_CACHE_MAX:
                                _FX_BRUSH_CACHE.popitem(last=False)
                            _FX_BRUSH_CACHE[key] = brush
                        return brush

                    if stroke2_em >= 1.0:
                        pen2 = QPen(
                            _mapped_brush(stroke2_fill)
                            or _fx_particle_brush(stroke2_fill),
                            stroke_em + stroke2_em,
                        )
                        pen2.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                        pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
                        painter.setPen(pen2)
                        painter.drawPath(sprite)
                    if stroke_em >= 1.0:
                        pen = QPen(
                            _mapped_brush(stroke_fill)
                            or _fx_particle_brush(stroke_fill),
                            stroke_em,
                        )
                        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                        painter.setPen(pen)
                        painter.drawPath(sprite)
                    painter.setPen(Qt.PenStyle.NoPen)
                    if fill.mode == "gradient_horizontal":
                        painter.setBrush(_mapped_brush(fill))
                    else:
                        painter.setBrush(_fx_particle_brush(fill))
                    painter.drawPath(sprite)
                    continue
                if radial_ring:
                    # 径向采样色：环半径由 0.25×size 扩散到 1.10×size，
                    # 归一化进度 = (size/size_burst - 0.25)/0.85，正好是
                    # 求值器的 eased——量化到 1/32 档与 GPU 侧同口径。
                    eased = (state.size_px / max(burst_size, 1.0) - 0.25) / 0.85
                    eased = min(max(eased, 0.0), 1.0)
                    eased = min(round(eased * 32.0), 32) / 32.0
                    radial_brush = radial_brushes.get(eased)
                    if radial_brush is None:
                        radial_brush = QBrush(
                            _fx_fill_color_at(fill, eased)
                        )
                        radial_brushes[eased] = radial_brush
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(radial_brush)
                    painter.drawPath(sprite)
                    continue
                if sprite_image is not None:
                    # 烘焙精灵：一次平滑缩放贴图（平移/旋转/缩放/透明度
                    # 都在变换里），无逐像素渐变光栅。
                    painter.setRenderHint(
                        QPainter.RenderHint.SmoothPixmapTransform, True
                    )
                    painter.drawImage(
                        QRectF(
                            -sprite_extent,
                            -sprite_extent,
                            sprite_extent * 2.0,
                            sprite_extent * 2.0,
                        ),
                        sprite_image,
                    )
                    continue
                if fill is None:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(fill_brush)
                    painter.drawPath(sprite)
                    continue
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill_brush)
                painter.drawPath(sprite)
            finally:
                painter.restore()


def _band_rect_overlap_ratio(first: QRectF, second: QRectF) -> float:
    """两矩形交集面积 / 较小矩形面积（判断"几乎重合"）。"""
    inter = first.intersected(second)
    if inter.width() <= 0 or inter.height() <= 0:
        return 0.0
    smaller = min(
        max(first.width() * first.height(), 1.0),
        max(second.width() * second.height(), 1.0),
    )
    return (inter.width() * inter.height()) / smaller


def _band_anchor_rect(
    track: TimingTrack,
    line,
    layout: _LineLayout,
    style: Style,
) -> QRectF:
    """行背景带的四边锚点：可见文字盒（主字形墨迹 + 描边），空/扁平墨迹回退字体盒。

    与碰撞避让使用同一份 ``GlyphLayout.ink_box`` 墨迹合成结果，只额外加入
    当前行实际生效的描边/二重描边外扩量，避免第一句那种「字体 ascent/descent
    与可见字形差很大」时顶部/底部留白明显偏离设定值。整行墨迹过扁（全是
    「ー」/标点）时仍用字体盒，防止带子被压成一条细线。
    """

    content = QRectF(layout.content_bounds)
    # 音量柱参与行内容盒：保留原有「带子包住柱体」行为，不按文字墨迹收窄。
    if _inline_volume_geometry(track, line, style) is not None:
        return content
    # 与碰撞避让同一份「主文字墨迹」实测（不含 bitmap 导唱符占位图）。
    ink = _line_main_text_ink_rect(layout)
    if ink is None:
        return content
    ink_left, ink_top, ink_right, ink_bottom = ink
    visual_pad = 0.0
    for glyph in layout.text_layout.glyphs:
        glyph_style = getattr(glyph, "style", None)
        if glyph_style is None:
            continue
        stroke = max(int(getattr(glyph_style, "stroke_width_px", 0) or 0), 0)
        stroke2 = max(int(getattr(glyph_style, "stroke2_width_px", 0) or 0), 0)
        if not bool(getattr(glyph_style, "stroke2_enabled", False)):
            stroke2 = 0
        visual_pad = max(visual_pad, math.ceil((stroke + stroke2) / 2.0))
    rect = QRectF(
        float(ink_left) - visual_pad,
        float(ink_top) - visual_pad,
        max(float(ink_right - ink_left) + visual_pad * 2.0, 1.0),
        max(float(ink_bottom - ink_top) + visual_pad * 2.0, 1.0),
    )
    if content.height() > 0.0 and rect.height() < content.height() * 0.5:
        return content
    return rect


def _band_ruby_top(layout: _LineLayout) -> float | None:
    """注音墨迹顶（绝对坐标）；该行没有注音时返回 ``None``。"""
    tops: list[float] = []
    for ruby_layout in getattr(layout, "ruby_layouts", ()) or ():
        metrics = getattr(ruby_layout, "metrics", None)
        ascent = metrics.ascent() if metrics is not None else 0
        tops.append(float(ruby_layout.baseline_y) - float(ascent))
    return min(tops) if tops else None


def _paint_line_bands(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    display_lines: list,
    t_ms: int,
    style: Style,
    *,
    line_plans: dict,
    line_layouts: dict,
    baselines: dict,
    per_line_axes: dict,
    line_offsets: dict,
    layout_cache_sig: tuple | None,
) -> None:
    """行背景带预扫：所有带子先于所有文字画完。

    带子的上下边距可能远大于行距，若随字逐行绘制，下一行的带子会盖住上一
    行的文字。这里统一先铺一遍，再走原来的行循环画字；入场位移与淡出从
    ``line_animation_state`` 取同一份，保证带子和它那一句同步动。
    """
    if style.vertical:
        return
    spec = _band_spec(style)
    if spec is None or not display_lines:
        return
    dual = bool(style.dual_line_layout)
    # 双行布局下同一句会拆成两条 display_line（两个 lane）：带子按两排并集
    # 只画一条，否则同一句会出现上下两条独立的带子。
    groups: dict[int, list] = {}
    for display_line in display_lines:
        groups.setdefault(id(display_line.line), []).append(display_line)
    drawn_bands: list[tuple[QRectF, float]] = []
    for entries in groups.values():
        head = entries[0]
        line = head.line
        line_plan = line_plans.get(id(line))
        line_layout = line_layouts.get(id(line))
        effective_style = (
            line_plan.animation_style
            if line_plan is not None
            else _style_for_line_display_window(
                style,
                line,
                head.display_start_ms,
                head.display_end_ms,
            )
        )
        start_ms = (
            head.display_start_ms
            if head.display_start_ms is not None
            else _line_start_ms(line)
        )
        end_ms = (
            head.display_end_ms
            if head.display_end_ms is not None
            else _line_end_ms(line)
        )
        animation = line_animation_state(
            effective_style,
            t_ms=t_ms,
            display_start_ms=start_ms,
            display_end_ms=end_ms,
            lane=None,
        )
        # 带子的可见窗与正文一致：退场尾奏 / 入场预演只有粒子，带子必须跟
        # 着正文一起消失/出现。
        if end_ms > start_ms and not (start_ms <= t_ms <= end_ms):
            continue
        opacity = max(0.0, min(1.0, animation.opacity))
        if opacity <= 0.0:
            continue
        # 逐字/几何特效（雪、花瓣、粒子等）没有行级透明度曲线，正文靠逐字
        # 过渡出现/消失；带子按同一过渡窗口整体淡入淡出——不加额外粒子，
        # 只跟同一风格（mirror native band pre-pass）。
        def eased(progress: float) -> float:
            p = max(0.0, min(1.0, progress))
            return p * p * (3.0 - 2.0 * p)
        if (
            effective_style.entry_anim not in {"none", "fade", "slide_in", "rise", "pudding_bounce"}
            and end_ms > start_ms
        ):
            entry_ms = max(int(effective_style.entry_lead_ms), 0) or 600
            opacity *= eased((t_ms - start_ms) / entry_ms)
        if (
            effective_style.exit_anim not in {"none", "fade", "slide_out", "rise", "pudding_bounce"}
            and end_ms > start_ms
        ):
            exit_ms = max(int(effective_style.exit_fade_ms), 0) or 600
            opacity *= eased((end_ms - t_ms) / exit_ms)
        if opacity <= 0.0:
            continue
        rect = None
        for entry in entries:
            layout = _layout_line(
                track,
                line,
                style,
                img_w,
                img_h,
                baseline_y=(
                    line_layout.baseline_y
                    if line_layout is not None
                    else baselines.get(
                        entry.lane,
                        next(iter(baselines.values()), img_h // 2),
                    )
                ),
                line_x=line_layout.text_x if line_layout is not None else None,
                lane=entry.lane if dual else None,
                cache_sig=layout_cache_sig,
                line_plan=line_plan,
            )
            if layout is None:
                continue
            entry_rect = _band_rect(
                _band_anchor_rect(track, line, layout, style),
                style,
                _band_ruby_top(layout),
            )
            rect = entry_rect if rect is None else rect.united(entry_rect)
        if rect is None:
            continue
        offset_x, offset_y = line_offsets.get(id(line), (0.0, 0.0))
        # 防双绘：同一块区域只允许一条带子。页面切换/布局异常时可能出现两
        # 条几乎重合的带子（用户实测「左侧谱号出现两遍」——两条带子横向错开
        # 十几 px，横线重合看不出来，谱号和音符却各画一次）。这里保留不透明
        # 度更高的那条，其余跳过。
        if any(
            _band_rect_overlap_ratio(rect, drawn_rect) > 0.55
            and opacity <= drawn_opacity + 0.02
            for drawn_rect, drawn_opacity in drawn_bands
        ):
            if _env_enabled("KROK_SUBTITLE_NATIVE_DEBUG_FAILURES", "0"):
                _preview_diagnostic(
                    "line band skipped (overlaps an already drawn band): "
                    f"{rect.x():.1f},{rect.y():.1f},{rect.width():.1f}x"
                    f"{rect.height():.1f}"
                )
            continue
        drawn_bands.append((rect, opacity))
        painter.save()
        try:
            if opacity < 1.0:
                painter.setOpacity(painter.opacity() * opacity)
            if offset_x or offset_y:
                painter.translate(offset_x, offset_y)
            if animation.dx or animation.dy:
                painter.translate(animation.dx, animation.dy)
            _paint_band(painter, rect, spec, t_ms)
        finally:
            painter.restore()


def _paint_line_static(
    painter: QPainter,
    img_w: int,
    img_h: int,
    track: TimingTrack,
    line: TimingLine,
    t_ms: int,
    style: Style,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    display_start_ms: int | None = None,
    display_end_ms: int | None = None,
    layout_cache_sig: tuple | None = None,
    line_plan: LineLayoutPlan | None = None,
    squash: float = 0.0,
) -> None:
    if style.vertical:
        _paint_line_vertical(
            painter,
            img_w,
            img_h,
            track,
            line,
            t_ms,
            style,
            column_x=baseline_y,
            lane=lane,
            line_plan=line_plan,
            squash=squash,
        )
        return
    # layout 段（纯几何，不依赖 t_ms）：算字符几何 / 基线 / fill_segments。
    layout = _layout_line(
        track, line, style, img_w, img_h,
        baseline_y=baseline_y, line_x=line_x, lane=lane,
        cache_sig=layout_cache_sig,
        line_plan=line_plan,
    )
    if layout is None:
        return
    if squash:
        scale_pudding(painter, layout.line_rect, style.font_size_px, squash)
    render_line = layout.render_line or line
    if style.scanline_shape == "energy_pulse" and effective_karaoke_scanline(style):
        # 采用同一次排版和同一条走字线的进度，正文、描边与扫色共同经过波峰。
        active = next((i for i, (start, end) in enumerate(layout.intervals) if start <= t_ms < end), None)
        if active is not None and active < len(layout.char_x_ranges):
            front = _main_scanline_front(layout.fill_segments or [], t_ms, layout.rtl)
            if front is None:
                start, end = layout.intervals[active]
                left, right = layout.char_x_ranges[active]
                phase = (t_ms - start) / (end - start)
                front = left + (right - left) * (1 - phase if layout.rtl else phase)
            def draw(target):
                _paint_horizontal_line_contents(target, layout, track, line, render_line, t_ms, style,
                                                img_h, display_start_ms, display_end_ms)

            paint_energy_pulse(painter, draw, layout.line_rect, front, style.scanline_width_px)
            return
    _paint_horizontal_line_contents(painter, layout, track, line, render_line, t_ms, style,
                                    img_h, display_start_ms, display_end_ms)


def _paint_horizontal_line_contents(painter, layout, track, line, render_line, t_ms, style,
                                    img_h, display_start_ms, display_end_ms):
    """使用已解析的行布局绘制正文、唱字和注音，普通与脉冲图层共用。"""
    # animation 段（依赖 t_ms）：逐字入退场上下文。
    transition = _line_char_transition_context(
        style, render_line, t_ms, display_start_ms, display_end_ms, len(render_line.chars),
        intervals=layout.intervals,
    )
    # 动图导唱符的循环锚点 = 行的出现时刻（与入退场动画同一时间基准）。
    # 该值同时写入渲染 IR（bitmap_guide.anim_anchor_ms），GPU 侧照用，保证
    # 两条后端逐帧选到同一帧。schedule 缺窗口时回落到行起点，与 transitions
    # 的 display_start 回退口径一致。
    guide_anim_anchor_ms = (
        int(display_start_ms)
        if display_start_ms is not None
        else _line_start_ms(render_line)
    )
    def paint_ruby_glow_under_main() -> None:
        if (
            transition is not None
            or not layout.ruby_layouts
            or layout.ruby_metrics is None
        ):
            return
        _paint_ruby_glow_layers(
            painter,
            list(layout.ruby_layouts),
            layout.ruby_font,
            layout.ruby_metrics,
            t_ms,
            style,
            layout.rtl,
        )

    def paint_rubies_on_top() -> None:
        if not layout.ruby_layouts or layout.ruby_metrics is None:
            return
        # N3 renders main text decoration first, then ruby on top.  Painting
        # ruby before the main glyphs lets a large main glow bleed over the
        # reading stroke/fill, which makes ruby look submerged.
        _paint_rubies(
            painter, layout.ruby_font, layout.ruby_metrics, render_line,
            layout.intervals, layout.char_x_ranges, layout.baseline_y,
            t_ms, layout.active_rubies, style, transition,
            main_ascent_px=layout.text_layout.ascent if layout.has_inline_styles else None,
            text_layout=layout.text_layout,
            draw_glow=transition is not None,
            precomputed_layouts=layout.ruby_layouts,
        )

        if style.karaoke_stroke_flash and style.stroke_flash_strength_pct:
            _paint_ruby_flash(painter, layout, style, t_ms)

    def paint_stroke_flash() -> None:
        # 唱字描边闪光：与静态/过渡路径正交的行内 overlay（扫字线同款挂法）。
        _paint_stroke_flash_overlay(
            painter,
            layout.text_layout,
            render_line,
            layout.intervals,
            layout.baseline_y,
            t_ms,
            style,
        )

    def paint_fx_particles(front: bool) -> None:
        # 装饰粒子：ripple 在主文字后面，sparkle/twinkle/note 在主文字前面。
        _paint_line_fx_particles(
            painter,
            layout,
            render_line,
            style,
            t_ms,
            _track_line_index(track, line),
            display_start_ms,
            display_end_ms,
            front=front,
        )

    # 背层装饰粒子（涟漪光环）先画，垫在主文字后面。
    paint_fx_particles(front=False)
    if transition is not None:
        if transition.effect in ("char_fade", "char_drip", "spin_flip"):
            # A1/A2（§9.7）：逐字入退场 → 走 LayerCompositor 烘焙缓存，不再每帧
            # _paint_char_karaoke_stack 重栅（含 glow 复用）。普通行/分色行同路。
            # char_fade 仅 opacity（无损）；char_drip / spin_flip 加 N3 对应的
            # skew（spin_flip 还带 scale）残差（D2 软化可接受）。
            _TEXT_RUN_COMPOSITOR.paint_ordered(
                painter,
                LayerContext(t_ms=t_ms, logical_w=0, logical_h=0),
                _char_transition_layer_stack(
                    layout, t_ms, transition, max(len(render_line.chars), 1),
                    guide_anim_anchor_ms=guide_anim_anchor_ms,
                ),
            )
            paint_stroke_flash()
            # 前层粒子画在注音之后（2026-10-18 用户口径：本体在主文字
            # 前、生长时不应被注音压住；front 统一盖过正文与注音）。
            paint_rubies_on_top()
            _paint_scanline_shape_overlay(
                painter,
                layout,
                t_ms,
                style,
                display_start_ms=display_start_ms,
                display_end_ms=display_end_ms,
                canvas_scale=(img_h / 1080.0 if img_h else 1.0),
            )
            paint_fx_particles(front=True)
            return
        if layout.has_inline_styles:
            _paint_role_line_with_character_transition(
                painter, render_line, layout.text_layout, layout.char_x_ranges, layout.intervals,
                layout.active_rubies, layout.baseline_y, t_ms, transition, style,
                rtl=layout.rtl, ink_x_ranges=layout.ink_x_ranges,
                fill_segments=layout.fill_segments,
                guide_anim_anchor_ms=guide_anim_anchor_ms,
                signal_band_left=layout.signal_band_left,
                content_center_x=layout.content_bounds.center().x(),
            )
        else:
            transition_fill_rect = _n3_main_fill_rect(
                layout.text_layout, layout.baseline_y
            )
            if layout.signal_band_left is not None:
                # 「真一组」渐变带：逐字转场路径的画刷跨度同样把左缘拓宽
                # 到柱组左缘（与静态路径的 role 跨度拓宽同口径）。
                transition_fill_rect = QRectF(transition_fill_rect)
                transition_fill_rect.setLeft(
                    min(
                        float(transition_fill_rect.left()),
                        float(layout.signal_band_left),
                    )
                )
            _paint_line_with_character_transition(
                painter, render_line, layout.char_widths, layout.char_x_ranges, layout.intervals,
                layout.active_rubies, layout.font, layout.baseline_y, layout.metrics,
                style, layout.colors, layout.line_rect, t_ms, transition,
                rtl=layout.rtl, font_for=layout.font_for, ink_x_ranges=layout.ink_x_ranges,
                glyphs_by_index=_role_glyphs_by_index(render_line, layout.text_layout),
                fill_rect=transition_fill_rect,
                fill_segments=layout.fill_segments,
                guide_anim_anchor_ms=guide_anim_anchor_ms,
                content_center_x=layout.content_bounds.center().x(),
            )
        paint_stroke_flash()
        # 前层粒子画在注音之后（同上：front 层盖过正文与注音）。
        paint_rubies_on_top()
        _paint_scanline_shape_overlay(
            painter,
            layout,
            t_ms,
            style,
            display_start_ms=display_start_ms,
            display_end_ms=display_end_ms,
            canvas_scale=(img_h / 1080.0 if img_h else 1.0),
        )
        paint_fx_particles(front=True)
        return

    # paint 段：消费 layout。默认 blit 未唱层 + 已唱层；测试/调试可回退同 layout 直绘。
    paint_ruby_glow_under_main()
    if _horizontal_layer_enabled():
        _paint_line_layers(painter, layout, t_ms, guide_anim_anchor_ms)
    else:
        _paint_line_direct(painter, layout, t_ms, guide_anim_anchor_ms)
    _paint_main_scanline_static(
        painter,
        layout,
        t_ms,
        style,
        shape_fade=(
            _scanline_shape_fade(
                int(t_ms),
                start_ms=display_start_ms,
                end_ms=display_end_ms,
                hold_until_ms=(
                    int(layout.intervals[-1][1]) if layout.intervals else None
                ),
            )
            if style.scanline_shape in {"flame", "bubble", "image"}
            else 1.0
        ),
    )
    paint_stroke_flash()
    # 前层粒子画在注音之后（同上：front 层盖过正文与注音）。
    paint_rubies_on_top()
    _paint_scanline_shape_overlay(
        painter,
        layout,
        t_ms,
        style,
        display_start_ms=display_start_ms,
        display_end_ms=display_end_ms,
        canvas_scale=(img_h / 1080.0 if img_h else 1.0),
    )
    paint_fx_particles(front=True)


def _track_line_index(track: TimingTrack, line: TimingLine) -> int:
    """行在轨道中的下标；找不到返回 ``-1``。

    每次行布局查缓存都要它，而线性扫描是 O(行数)——在长曲目上又是一处
    O(行数²)。排版区间内行表不会变，整轨建一次索引即可。
    """
    cache = getattr(_LAYOUT_PASS, "line_indices", None)
    if cache is None:
        for index, item in enumerate(track.lines):
            if item is line:
                return index
        return -1
    index_map = cache.get(id(track))
    if index_map is None:
        index_map = {id(item): index for index, item in enumerate(track.lines)}
        cache[id(track)] = index_map
        # 键里有 id()：存住 track，避免回收后地址被复用。
        _LAYOUT_PASS.tracks.append(track)
    return index_map.get(id(line), -1)


def _layout_line(
    track: TimingTrack,
    line: TimingLine,
    style: Style,
    img_w: int,
    img_h: int,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    cache_sig: tuple | None = None,
    line_plan: LineLayoutPlan | None = None,
) -> _LineLayout | None:
    if cache_sig is None:
        return _layout_line_uncached(
            track, line, style, img_w, img_h,
            baseline_y=baseline_y, line_x=line_x, lane=lane,
            line_plan=line_plan,
        )
    line_index = _track_line_index(track, line)
    if line_index < 0:
        return _layout_line_uncached(
            track, line, style, img_w, img_h,
            baseline_y=baseline_y, line_x=line_x, lane=lane,
            line_plan=line_plan,
        )
    key = (
        cache_sig,
        line_index,
        _line_layout_signature(line),
        img_w,
        img_h,
        baseline_y,
        line_x,
        lane,
    )
    return _LINE_LAYOUT_CACHE.get_or_build(
        key,
        lambda: _layout_line_uncached(
            track, line, style, img_w, img_h,
            baseline_y=baseline_y, line_x=line_x, lane=lane,
            line_plan=line_plan,
        ),
    )


def _layout_line_uncached(
    track: TimingTrack,
    line: TimingLine,
    style: Style,
    img_w: int,
    img_h: int,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    line_plan: LineLayoutPlan | None = None,
) -> _LineLayout | None:
    return _build_horizontal_line_uncached(
        track,
        line,
        style,
        img_w,
        img_h,
        _HORIZONTAL_LAYOUT_PORTS,
        baseline_y=baseline_y,
        line_x=line_x,
        lane=lane,
        line_plan=line_plan,
    )


def _layout_plain_line(
    track: TimingTrack,
    line: TimingLine,
    style: Style,
    img_w: int,
    img_h: int,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    source_line: TimingLine | None = None,
    resolved_intervals: tuple[tuple[int, int], ...] | None = None,
    center_override: bool | None = None,
) -> _LineLayout:
    return _build_horizontal_plain_line(
        track,
        line,
        style,
        img_w,
        img_h,
        _HORIZONTAL_LAYOUT_PORTS,
        baseline_y=baseline_y,
        line_x=line_x,
        lane=lane,
        source_line=source_line,
        resolved_intervals=resolved_intervals,
        center_override=center_override,
    )


def _layout_role_line(
    track: TimingTrack,
    line: TimingLine,
    style: Style,
    img_w: int,
    img_h: int,
    *,
    baseline_y: int | None = None,
    line_x: int | None = None,
    lane: int | None = None,
    source_line: TimingLine | None = None,
    resolved_intervals: tuple[tuple[int, int], ...] | None = None,
    center_override: bool | None = None,
) -> _LineLayout | None:
    return _build_horizontal_role_line(
        track,
        line,
        style,
        img_w,
        img_h,
        _HORIZONTAL_LAYOUT_PORTS,
        baseline_y=baseline_y,
        line_x=line_x,
        lane=lane,
        source_line=source_line,
        resolved_intervals=resolved_intervals,
        center_override=center_override,
    )


def _paint_line_layers(
    painter: QPainter,
    layout: _LineLayout,
    t_ms: int,
    guide_anim_anchor_ms: int = 0,
) -> None:
    """paint 段：消费 :class:`_LineLayout`，逐 run blit 未唱层 + 已唱层。"""
    _TEXT_RUN_COMPOSITOR.paint_ordered(
        painter,
        LayerContext(t_ms=t_ms, logical_w=0, logical_h=0),
        _line_layer_stack(layout, t_ms, guide_anim_anchor_ms),
    )


def _paint_line_direct(
    painter: QPainter,
    layout: _LineLayout,
    t_ms: int,
    guide_anim_anchor_ms: int = 0,
) -> None:
    """Bind the vector oracle to the horizontal layer owner."""

    _paint_horizontal_line_direct(
        painter,
        layout,
        t_ms,
        glyph_ports=_GLYPH_LAYER_PORTS,
        bitmap_ports=_BITMAP_GUIDE_PORTS,
        anim_ms=t_ms - guide_anim_anchor_ms,
    )


def _line_layer_stack(
    layout: _LineLayout,
    t_ms: int,
    guide_anim_anchor_ms: int = 0,
) -> list:
    return _build_horizontal_line_layer_stack(
        layout,
        t_ms,
        _HORIZONTAL_LAYER_STACK_PORTS,
        guide_anim_anchor_ms=guide_anim_anchor_ms,
    )


def _bitmap_guide_target_rect(
    glyph: _GlyphLayout,
    baseline_y: int,
) -> QRectF | None:
    return _horizontal_bitmap_guide_target_rect(glyph, baseline_y)


def _paint_bitmap_guide_glyph(
    painter: QPainter,
    glyph: _GlyphLayout,
    baseline_y: int,
    *,
    after: bool,
    band: tuple[int, int] | None,
    rtl: bool,
) -> None:
    _paint_horizontal_bitmap_guide_glyph(
        painter,
        glyph,
        baseline_y,
        after=after,
        band=band,
        rtl=rtl,
    )


def _bitmap_guide_band_for_segments(
    fill_segments: list[_FillSegment],
    glyph: _GlyphLayout,
    t_ms: int,
    rtl: bool,
) -> tuple[int, int] | None:
    return _horizontal_bitmap_guide_band_for_segments(
        fill_segments,
        glyph,
        t_ms,
        rtl,
        _BITMAP_GUIDE_PORTS,
    )


def _bitmap_guide_band_for_glyph(
    layout: _LineLayout,
    glyph: _GlyphLayout,
    t_ms: int,
) -> tuple[int, int] | None:
    return _horizontal_bitmap_guide_band_for_glyph(
        layout,
        glyph,
        t_ms,
        _BITMAP_GUIDE_PORTS,
    )


def _paint_bitmap_guide_glyphs(
    painter: QPainter,
    layout: _LineLayout,
    t_ms: int,
    *,
    after: bool,
    anim_ms: int | None = None,
) -> None:
    _paint_horizontal_bitmap_guide_glyphs(
        painter,
        layout,
        t_ms,
        _BITMAP_GUIDE_PORTS,
        after=after,
        anim_ms=anim_ms,
    )


def _paint_bitmap_guide_transition_glyph(
    painter: QPainter,
    glyph: _GlyphLayout,
    fill_segments: list[_FillSegment],
    baseline_y: int,
    line: TimingLine,
    intervals: list[tuple[int, int]],
    index: int,
    t_ms: int,
    transition: _LineCharTransition,
    style: Style,
    *,
    rtl: bool,
    anim_ms: int | None = None,
) -> None:
    _paint_horizontal_bitmap_guide_transition_glyph(
        painter,
        glyph,
        fill_segments,
        baseline_y,
        line,
        intervals,
        index,
        t_ms,
        transition,
        style,
        _BITMAP_GUIDE_PORTS,
        rtl=rtl,
        anim_ms=anim_ms,
    )


def _BitmapGuideLayer(
    glyph: _GlyphLayout,
    baseline_y: int,
    fill_segments: list,
    t_ms: int,
    rtl: bool,
    after: bool,
    z_index: int = 0,
    scope: str = SCOPE_LINE,
    guide_anim_anchor_ms: int = 0,
    gradient_rect: QRectF | None = None,
    fade_opacity: float = 1.0,
) -> _HorizontalBitmapGuideLayer:
    return _HorizontalBitmapGuideLayer(
        glyph=glyph,
        baseline_y=baseline_y,
        fill_segments=fill_segments,
        t_ms=t_ms,
        rtl=rtl,
        after=after,
        ports=_BITMAP_GUIDE_PORTS,
        z_index=z_index,
        scope=scope,
        anim_anchor_ms=guide_anim_anchor_ms,
        gradient_rect=gradient_rect,
        fade_opacity=fade_opacity,
    )




def _char_transition_layer_stack(
    layout: _LineLayout,
    t_ms: int,
    transition: _LineCharTransition,
    char_count: int,
    *,
    guide_anim_anchor_ms: int = 0,
) -> list:
    return _build_char_transition_layer_stack(
        layout,
        t_ms,
        transition,
        char_count,
        _CHAR_TRANSITION_LAYER_STACK_PORTS,
        guide_anim_anchor_ms=guide_anim_anchor_ms,
    )


class _GlyphRunLayer(_HorizontalGlyphRunLayer):
    """Compatibility adapter that injects Painter raster ports."""

    def __init__(
        self,
        glyphs: list[_GlyphLayout],
        baseline_y: int,
        fill_segments: list[_FillSegment],
        t_ms: int,
        rtl: bool,
        after: bool,
        clip_band: tuple[int, int] | None = None,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        fade_opacity: float = 1.0,
        transform: QTransform | None = None,
        fill_rect: QRectF | None = None,
        carries_shared_glow: bool = False,
    ) -> None:
        super().__init__(
            glyphs=glyphs,
            baseline_y=baseline_y,
            fill_segments=fill_segments,
            t_ms=t_ms,
            rtl=rtl,
            after=after,
            ports=_GLYPH_LAYER_PORTS,
            clip_band=clip_band,
            z_index=z_index,
            scope=scope,
            fade_opacity=fade_opacity,
            transform=transform,
            fill_rect=fill_rect,
            carries_shared_glow=carries_shared_glow,
        )


class _GlyphRunBeforeGlowLayer(_HorizontalGlyphRunBeforeGlowLayer):
    """Compatibility adapter that injects Painter raster ports."""

    def __init__(
        self,
        glyphs: list[_GlyphLayout],
        baseline_y: int,
        fill_segments: list[_FillSegment],
        t_ms: int,
        rtl: bool,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        fade_opacity: float = 1.0,
        transform: QTransform | None = None,
        fill_rect: QRectF | None = None,
        shared: bool = False,
    ) -> None:
        super().__init__(
            glyphs=glyphs,
            baseline_y=baseline_y,
            fill_segments=fill_segments,
            t_ms=t_ms,
            rtl=rtl,
            ports=_GLYPH_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
            fade_opacity=fade_opacity,
            transform=transform,
            fill_rect=fill_rect,
            shared=shared,
        )

class _GlyphRunSplitGlowLayer(_HorizontalGlyphRunSplitGlowLayer):
    """Compatibility adapter that injects Painter raster ports."""

    def __init__(
        self,
        glyphs: list[_GlyphLayout],
        baseline_y: int,
        fill_segments: list[_FillSegment],
        t_ms: int,
        rtl: bool,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        fill_rect: QRectF | None = None,
    ) -> None:
        super().__init__(
            glyphs=glyphs,
            baseline_y=baseline_y,
            fill_segments=fill_segments,
            t_ms=t_ms,
            rtl=rtl,
            ports=_GLYPH_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
            fill_rect=fill_rect,
        )


class _GlyphRunAfterGlowLayer(_HorizontalGlyphRunAfterGlowLayer):
    """Compatibility adapter that injects Painter raster ports."""

    def __init__(
        self,
        glyphs: list[_GlyphLayout],
        baseline_y: int,
        fill_segments: list[_FillSegment],
        t_ms: int,
        rtl: bool,
        clip_band: tuple[int, int] | None = None,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        fade_opacity: float = 1.0,
        transform: QTransform | None = None,
        fill_rect: QRectF | None = None,
    ) -> None:
        super().__init__(
            glyphs=glyphs,
            baseline_y=baseline_y,
            fill_segments=fill_segments,
            t_ms=t_ms,
            rtl=rtl,
            ports=_GLYPH_LAYER_PORTS,
            clip_band=clip_band,
            z_index=z_index,
            scope=scope,
            fade_opacity=fade_opacity,
            transform=transform,
            fill_rect=fill_rect,
        )


class _GlyphRunGroupedGlowLayer(_HorizontalGlyphRunGroupedGlowLayer):
    """Compatibility adapter that injects Painter raster ports."""

    def __init__(
        self,
        glyphs: list[_GlyphLayout],
        baseline_y: int,
        fill_segments: list[_FillSegment],
        t_ms: int,
        rtl: bool,
        glyph_opacities: tuple[float, ...],
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        fill_rect: QRectF | None = None,
    ) -> None:
        super().__init__(
            glyphs=glyphs,
            baseline_y=baseline_y,
            fill_segments=fill_segments,
            t_ms=t_ms,
            rtl=rtl,
            glyph_opacities=glyph_opacities,
            ports=_GLYPH_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
            fill_rect=fill_rect,
        )


def _utopia_transition_scope_layers(
    layout: _LineLayout,
    line: TimingLine,
    style: Style,
    t_ms: int,
    transition: _LineCharTransition,
    frame_height: int,
) -> list[_ScopeBoundsLayer]:
    """Return conservative group-scope bounds for the existing utopia dynamic path."""
    if transition.effect != "utopia":
        return []
    layers = _utopia_main_scope_layers(layout, line, style, t_ms, transition, frame_height)
    if layout.ruby_layouts and layout.ruby_metrics is not None:
        layers.extend(
            _utopia_ruby_scope_layers(layout, line, style, t_ms, transition, frame_height)
        )
    return layers






@dataclass
class _RoleCharTransitionPaintState:
    """分色行逐字转场两遍绘制的单 run 渲染状态（收集遍产物）。

    与 :class:`_CharTransitionPaintState` 同语义，但单位是「字 × 内联
    run」——每个 run 携带自己的角色样式/配色/度量。"""

    opacity: float
    paint_path: QPainterPath
    paint_rect: QRectF
    paint_left: float
    paint_width: float
    ratio: float
    role_style: Style
    colors: "KaraokeColors"
    run_metrics: QFontMetrics
    apply_transform: QTransform | None = None
    geometry_transform: QTransform | None = None
    glow_run: list | None = None
    glow_transform: QTransform | None = None
    glow_state: tuple | None = None
    clip_rect: QRectF | None = None
    guide: tuple[int, object] | None = None


def _paint_role_line_with_character_transition(
    painter: QPainter,
    line: TimingLine,
    layout: _TextLayout,
    char_x_ranges: list[tuple[int, int]],
    intervals: list[tuple[int, int]],
    active_rubies: list[RubyAnnotation],
    baseline_y: int,
    t_ms: int,
    transition: _LineCharTransition,
    style: Style,
    *,
    rtl: bool = False,
    ink_x_ranges: list[tuple[int, int]] | None = None,
    fill_segments: list[_FillSegment] | None = None,
    guide_anim_anchor_ms: int = 0,
    signal_band_left: float | None = None,
    content_center_x: float | None = None,
) -> None:
    # 走字 ratio 按墨水边界算（与静态路径一致）；缺省回退 advance 框。
    fill_ranges = ink_x_ranges if ink_x_ranges is not None else char_x_ranges
    fill_rect = _n3_main_fill_rect(layout, baseline_y)
    if signal_band_left is not None:
        # 「真一组」渐变带：逐字转场路径的画刷跨度左缘拓宽到柱组左缘
        # （与静态路径的 role 跨度拓宽同口径，见 apply_signal_band_left）。
        fill_rect = QRectF(fill_rect)
        fill_rect.setLeft(min(float(fill_rect.left()), float(signal_band_left)))
    glyphs_by_index = _role_glyphs_by_index(line, layout)
    count = max(len(line.chars), 1)
    ruby_groups = _resolve_char_ruby_groups(active_rubies, line, intervals)
    scanline_context = _scanline_context(style, fill_segments, t_ms, rtl)
    # 两遍绘制（与 _paint_line_with_character_transition 同口径）：glow 遍
    # 画全部装饰、body 遍画全部主体与扫字线，后字光晕不再盖住前字主体。
    paint_states: list[_RoleCharTransitionPaintState] = []
    for index in range(len(line.chars)):
        if index >= len(intervals) or index >= len(char_x_ranges):
            continue
        layout_glyph = glyphs_by_index[index]
        if layout_glyph is None:
            continue
        if _glyph_is_bitmap_guide(layout_glyph):
            paint_states.append(
                _RoleCharTransitionPaintState(
                    opacity=1.0,
                    paint_path=QPainterPath(),
                    paint_rect=QRectF(),
                    paint_left=float(char_x_ranges[index][0]),
                    paint_width=float(max(char_x_ranges[index][1] - char_x_ranges[index][0], 1)),
                    ratio=0.0,
                    role_style=style,
                    colors=_effective_karaoke_colors(style),
                    run_metrics=layout_glyph.metrics,
                    guide=(index, layout_glyph),
                )
            )
            continue

        group = _utopia_main_group_for_index(active_rubies, line, intervals, index, groups=ruby_groups) if transition.effect == "utopia" else None
        group_done_ms: int | None = None
        if group is not None:
            group_indices, _group_ruby = group
            group_done_ms = _utopia_following_done_time(line, intervals, group_indices[-1], style)
        indices = [index]
        group_ruby = None

        if not indices:
            continue
        left = min(char_x_ranges[i][0] for i in indices)
        right = max(char_x_ranges[i][1] for i in indices)
        width = max(right - left, 1)
        first_index = indices[0]
        last_index = indices[-1]
        char_start, char_end = _utopia_wipe_window_for_index(
            line,
            intervals,
            fill_ranges,
            ruby_groups,
            index,
            style,
            fallback_start=intervals[first_index][0],
            fallback_end=intervals[last_index][1],
        )
        following_done_ms = (
            group_done_ms
            if group_done_ms is not None
            else _utopia_following_done_time(line, intervals, last_index, style)
            if transition.effect == "utopia"
            else None
        )
        opacity, dx, dy, rotation, scale_x, scale_y, skew_y = _transition_char_state(
            style,
            transition,
            first_index,
            count,
            char_start_ms=char_start,
            char_end_ms=char_end,
            t_ms=t_ms,
            frame_height=painter.device().height(),
            following_done_ms=following_done_ms,
            char_center_x=left + width / 2,
            line_center_x=(content_center_x if content_center_x is not None else _line_ranges_center_x(char_x_ranges)),
        )
        if opacity <= 0.0:
            continue

        glow_state = _transition_char_glow(
            transition, first_index, count, t_ms=t_ms,
            configured_ms=(
                style.exit_fade_ms
                if transition.phase == "exit"
                else style.entry_lead_ms
            ),
        )
        group_glyphs = [glyphs_by_index[i] for i in indices if glyphs_by_index[i] is not None]
        group_rect = _glyph_run_rect(group_glyphs, baseline_y)
        group_center_x = left + width / 2
        group_center_y = group_rect.top() + group_rect.height() / 2
        group_transform = QTransform()
        group_clip_rect: QRectF | None = None
        paint_left = left
        paint_width = width
        apply_transform: QTransform | None = None
        if transition.effect == "utopia":
            scale_origin_x, scale_origin_y = _character_scale_origin(
                style, left, baseline_y
            )
            group_transform = _character_transform(
                center_x=group_center_x,
                center_y=group_center_y,
                dx=dx,
                dy=dy,
                rotation=rotation,
                scale_x=scale_x,
                scale_y=scale_y,
                skew_y=skew_y,
                scale_origin_x=scale_origin_x,
                scale_origin_y=scale_origin_y,
            )
            group_path = _glyph_run_path(group_glyphs, baseline_y)
            transformed_group_path = group_transform.map(group_path)
            group_clip_rect = transformed_group_path.boundingRect()
            paint_left, paint_width = _n3_transformed_wipe_span(
                transformed_group_path,
                group_glyphs[0].style.stroke_width_px,
            )
        else:
            apply_transform = _character_transform(
                center_x=group_center_x,
                center_y=group_center_y,
                dx=dx,
                dy=dy,
                rotation=rotation,
                scale_x=scale_x,
                scale_y=scale_y,
                skew_y=skew_y,
            )

        # utopia 退场阶段整词早已唱完：强制 ratio=1.0，避免对已旋转/翻转的字形再按设备空间
        # 水平带裁切已唱层而把部分着色裁掉（详见 _paint_line_with_character_transition 同处注释）。
        # scatter_out / converge_out 等几何退场同理。
        in_utopia_exit = (
            transition.effect == "utopia"
            and style.exit_anim == "utopia"
            and following_done_ms is not None
            and t_ms > following_done_ms
        ) or (
            transition.phase == "exit"
            and (
                transition.effect in _EXIT_GEO_ANIMS
                or transition.effect in ("stretch_out", "glow_out")
            )
        )
        if in_utopia_exit:
            ratio = 1.0
        elif group_ruby is not None:
            ratio = _main_text_ruby_progress_ratio(
                group_ruby, t_ms, mode=style.ruby_main_progress_mode
            )
        else:
            ratio = _character_fill_ratio(
                line,
                intervals,
                fill_ranges,
                active_rubies,
                index,
                t_ms,
                groups=ruby_groups,
                ruby_main_progress_mode=style.ruby_main_progress_mode,
            )
        for run in _glyph_runs_for_indices(glyphs_by_index, indices):
            role_style = run[0].style
            colors = _effective_karaoke_colors(role_style)
            run_path = _glyph_run_path(run, baseline_y)
            run_rect = _glyph_run_rect(run, baseline_y)
            run_metrics = max(run, key=lambda glyph: glyph.metrics.ascent() + glyph.metrics.descent()).metrics
            paint_path = run_path
            paint_rect = run_rect
            clip_rect = group_clip_rect
            if transition.effect == "utopia":
                paint_path = group_transform.map(run_path)
                paint_rect = paint_path.boundingRect()
            else:
                clip_rect = None
            use_glow_cache = transition.effect == "utopia" and _glow_cache_enabled()
            paint_states.append(
                _RoleCharTransitionPaintState(
                    opacity=opacity,
                    paint_path=paint_path,
                    paint_rect=paint_rect,
                    paint_left=float(paint_left),
                    paint_width=float(paint_width),
                    ratio=ratio,
                    role_style=role_style,
                    colors=colors,
                    run_metrics=run_metrics,
                    apply_transform=apply_transform,
                    geometry_transform=(
                        group_transform if transition.effect == "utopia" else None
                    ),
                    glow_run=run if use_glow_cache else None,
                    glow_transform=group_transform if use_glow_cache else None,
                    glow_state=glow_state,
                    clip_rect=clip_rect,
                )
            )

    def _enter_state_painter(state: _RoleCharTransitionPaintState) -> None:
        painter.save()
        painter.setOpacity(painter.opacity() * state.opacity)
        if (
            state.apply_transform is not None
            and not state.apply_transform.isIdentity()
        ):
            painter.setTransform(state.apply_transform, combine=True)

    # glow 遍：全部装饰（弥散辉光 + 光晕）垫在所有主体之下。
    for state in paint_states:
        if state.guide is not None:
            continue
        _enter_state_painter(state)
        try:
            if state.glow_state is not None:
                _paint_transition_glow_halo(
                    painter,
                    state.paint_path,
                    float(state.role_style.font_size_px),
                    state.glow_state[0],
                    state.glow_state[1],
                    bright=state.glow_state[2],
                )
            _paint_char_karaoke_stack(
                painter,
                state.paint_path,
                state.paint_rect,
                char_x=state.paint_left,
                char_width=state.paint_width,
                baseline_y=baseline_y,
                metrics=state.run_metrics,
                colors=state.colors,
                style=state.role_style,
                ratio=state.ratio,
                rtl=rtl,
                clip_rect=state.clip_rect,
                glow_run=state.glow_run,
                glow_transform=state.glow_transform,
                geometry_transform=state.geometry_transform,
                fill_rect=fill_rect,
                phase="glow",
            )
        finally:
            painter.restore()

    # body 遍：全部主体（描边/填充）+ 导唱符 + 扫字线。
    for state in paint_states:
        _enter_state_painter(state)
        try:
            if state.guide is not None:
                guide_index, guide_glyph = state.guide
                _paint_bitmap_guide_transition_glyph(
                    painter,
                    guide_glyph,
                    fill_segments or [],
                    baseline_y,
                    line,
                    intervals,
                    guide_index,
                    t_ms,
                    transition,
                    style,
                    rtl=rtl,
                    anim_ms=t_ms - guide_anim_anchor_ms,
                )
                continue
            _paint_char_karaoke_stack(
                painter,
                state.paint_path,
                state.paint_rect,
                char_x=state.paint_left,
                char_width=state.paint_width,
                baseline_y=baseline_y,
                metrics=state.run_metrics,
                colors=state.colors,
                style=state.role_style,
                ratio=state.ratio,
                rtl=rtl,
                clip_rect=state.clip_rect,
                glow_run=state.glow_run,
                glow_transform=state.glow_transform,
                geometry_transform=state.geometry_transform,
                fill_rect=fill_rect,
                phase="body",
            )
            if scanline_context is not None:
                params, scanline_front = scanline_context
                front = scanline_front
                if (
                    transition.effect == "utopia"
                    and state.geometry_transform is not None
                ):
                    front = _map_scanline_front(
                        front, float(baseline_y), state.geometry_transform
                    )
                _paint_scanline_strip(
                    painter,
                    state.paint_path,
                    state.paint_rect,
                    front=front,
                    params=params,
                    style=state.role_style,
                    rtl=rtl,
                    colors=state.colors,
                    opacity=state.opacity,
                )
        finally:
            painter.restore()


def _line_text_path(
    line: TimingLine,
    char_widths: list[int],
    font: QFont,
    x: int,
    y: int,
    char_lefts: list[int] | None = None,
    font_for=None,
    char_path_offsets: list[float] | None = None,
) -> QPainterPath:
    path = QPainterPath()
    # 组合字形路径必须 NonZero 填充：addPath 不传播子路径的填充规则，
    # 目标默认 OddEven 会让 VF 插值实例的交叉轮廓镂空（Adobe Type/
    # CFF/OpenType 轮廓标准均为 nonzero winding）。
    path.setFillRule(Qt.FillRule.WindingFill)
    if char_lefts is None:
        char_lefts = _char_left_positions(char_widths, x, False)
    if char_path_offsets is None:
        char_path_offsets = [0.0 for _ in char_lefts]
    for ch, left, path_offset_x in zip(line.chars, char_lefts, char_path_offsets):
        glyph_font = font_for(ch.text) if font_for is not None else font
        glyph_path = QPainterPath()
        glyph_path.addText(float(left + path_offset_x), float(y), glyph_font, ch.text)
        path.addPath(_embolden_glyph_path(glyph_path, glyph_font))
    return path


@dataclass
class _CharTransitionPaintState:
    """逐字转场两遍绘制的单字渲染状态（收集遍产物）。

    GPU inlineGlowLayers 在主文字之前合成；CPU 侧镜像为「先全部装饰、
    再全部主体」两遍（glow 遍 / body 遍），本结构承载两遍共用的每字
    几何、透明度与扫光状态。"""

    index: int
    opacity: float
    paint_path: QPainterPath
    paint_rect: QRectF
    paint_left: float
    paint_width: float
    fill_ratio: float
    apply_transform: QTransform | None = None
    geometry_transform: QTransform | None = None
    glow_run: list | None = None
    glow_transform: QTransform | None = None
    glow_state: tuple | None = None
    paint_clip_rect: QRectF | None = None
    guide_glyph: object | None = None


def _paint_line_with_character_transition(
    painter: QPainter,
    line: TimingLine,
    char_widths: list[int],
    char_x_ranges: list[tuple[int, int]],
    intervals: list[tuple[int, int]],
    active_rubies: list[RubyAnnotation],
    font: QFont,
    baseline_y: int,
    metrics: QFontMetrics,
    style: Style,
    colors: KaraokeColors,
    line_rect: QRectF,
    t_ms: int,
    transition: _LineCharTransition,
    rtl: bool = False,
    font_for=None,
    ink_x_ranges: list[tuple[int, int]] | None = None,
    glyphs_by_index: list[_GlyphLayout | None] | None = None,
    fill_rect: QRectF | None = None,
    fill_segments: list[_FillSegment] | None = None,
    guide_anim_anchor_ms: int = 0,
    content_center_x: float | None = None,
) -> None:
    # 走字 ratio 按墨水边界算（与静态路径一致）；缺省回退 advance 框。
    fill_ranges = ink_x_ranges if ink_x_ranges is not None else char_x_ranges
    count = max(len(line.chars), 1)
    ruby_groups = _resolve_char_ruby_groups(active_rubies, line, intervals)
    scanline_context = _scanline_context(style, fill_segments, t_ms, rtl)
    if glyphs_by_index is None:
        glyphs_by_index = [None for _ in line.chars]
    # 两遍绘制（GPU inlineGlowLayers 先于主文字合成的镜像）：收集遍记录
    # 每字渲染状态，glow 遍画全部装饰（光晕/弥散辉光），body 遍画全部
    # 主体与扫字线——后字光晕不再盖住前字主体（大光晕下逐字遮盖的根因）。
    char_states: list[_CharTransitionPaintState] = []
    for index, (ch, width) in enumerate(zip(line.chars, char_widths)):
        if index >= len(intervals) or index >= len(char_x_ranges):
            continue
        layout_glyph = (
            glyphs_by_index[index] if index < len(glyphs_by_index) else None
        )
        if layout_glyph is not None and _glyph_is_bitmap_guide(layout_glyph):
            char_states.append(
                _CharTransitionPaintState(
                    index=index,
                    opacity=1.0,
                    paint_path=QPainterPath(),
                    paint_rect=line_rect,
                    paint_left=float(char_x_ranges[index][0]),
                    paint_width=float(width),
                    fill_ratio=0.0,
                    guide_glyph=layout_glyph,
                )
            )
            continue
        group = _utopia_main_group_for_index(active_rubies, line, intervals, index, groups=ruby_groups) if transition.effect == "utopia" else None
        group_done_ms: int | None = None
        if group is not None:
            group_indices, _group_ruby = group
            group_done_ms = _utopia_following_done_time(line, intervals, group_indices[-1], style)
        indices = [index]
        group_ruby = None

        left = min(char_x_ranges[i][0] for i in indices)
        right = max(char_x_ranges[i][1] for i in indices)
        width = max(right - left, 1)
        first_index = indices[0]
        last_index = indices[-1]
        char_start, char_end = _utopia_wipe_window_for_index(
            line,
            intervals,
            fill_ranges,
            ruby_groups,
            index,
            style,
            fallback_start=intervals[first_index][0],
            fallback_end=intervals[last_index][1],
        )
        following_done_ms = (
            group_done_ms
            if group_done_ms is not None
            else _utopia_following_done_time(line, intervals, last_index, style)
            if transition.effect == "utopia"
            else None
        )
        opacity, dx, dy, rotation, scale_x, scale_y, skew_y = _transition_char_state(
            style,
            transition,
            first_index,
            count,
            char_start_ms=char_start,
            char_end_ms=char_end,
            t_ms=t_ms,
            frame_height=painter.device().height(),
            following_done_ms=following_done_ms,
            char_center_x=left + width / 2,
            line_center_x=(content_center_x if content_center_x is not None else line_rect.center().x()),
        )
        if opacity <= 0.0:
            continue

        glow_state = _transition_char_glow(
            transition, first_index, count, t_ms=t_ms,
            configured_ms=(
                style.exit_fade_ms
                if transition.phase == "exit"
                else style.entry_lead_ms
            ),
        )

        # utopia 退场阶段整词早已唱完：强制 fill_ratio=1.0。否则 _paint_char_karaoke_stack 会按
        # 设备空间的水平带裁切「已唱(after)层」，而退场时字形已被旋转/翻转（rotation 最大 -180°、
        # x_flip），水平带与字形朝向脱钩，会把部分笔画的着色裁掉（着色被褪掉一部分的 bug）。
        # 退场时卡拉ok扫光本无意义，整词应作为「已唱」整体淡出/旋出。
        # scatter_out / converge_out 等几何退场同理：位移/旋转后的字形与水平
        # 走字带脱钩，整词按已唱状态淡出。
        in_utopia_exit = (
            transition.effect == "utopia"
            and style.exit_anim == "utopia"
            and following_done_ms is not None
            and t_ms > following_done_ms
        ) or (
            transition.phase == "exit"
            and (
                transition.effect in _EXIT_GEO_ANIMS
                or transition.effect in ("stretch_out", "glow_out")
            )
        )
        if in_utopia_exit:
            fill_ratio = 1.0
        elif group_ruby is not None:
            fill_ratio = _main_text_ruby_progress_ratio(
                group_ruby, t_ms, mode=style.ruby_main_progress_mode
            )
        else:
            fill_ratio = _character_fill_ratio(
                line,
                intervals,
                fill_ranges,
                active_rubies,
                index,
                t_ms,
                groups=ruby_groups,
                ruby_main_progress_mode=style.ruby_main_progress_mode,
            )

        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        for char_index in indices:
            layout_glyph = glyphs_by_index[char_index] if char_index < len(glyphs_by_index) else None
            glyph = line.chars[char_index]
            if layout_glyph is not None:
                path.addPath(_glyph_path(layout_glyph, baseline_y))
                continue
            glyph_font = layout_glyph.font if layout_glyph is not None else (font_for(glyph.text) if font_for is not None else font)
            glyph_left = layout_glyph.left if layout_glyph is not None else char_x_ranges[char_index][0]
            path_offset_x = layout_glyph.path_offset_x if layout_glyph is not None else 0.0
            if glyph.vector_glyph is not None:
                path.addPath(
                    scaled_guide_symbol_path(
                        glyph.vector_glyph,
                        pixel_size=max(int(glyph_font.pixelSize()), 1),
                        left=float(glyph_left),
                        baseline_y=float(baseline_y),
                    )
                )
            else:
                path.addPath(_positioned_glyph_path(
                    glyph.text, glyph_font, float(glyph_left + path_offset_x), float(baseline_y), style,
                ))
        paint_path = path
        paint_rect = line_rect
        paint_left = float(left)
        paint_width = float(width)
        paint_clip_rect: QRectF | None = None
        glow_run: list[_GlyphLayout] | None = None
        glow_transform: QTransform | None = None
        geometry_transform: QTransform | None = None
        apply_transform: QTransform | None = None
        if transition.effect == "utopia":
            scale_origin_x, scale_origin_y = _character_scale_origin(
                style, left, baseline_y
            )
            transform = _character_transform(
                center_x=left + width / 2,
                center_y=baseline_y - metrics.ascent() + metrics.height() / 2,
                dx=dx,
                dy=dy,
                rotation=rotation,
                scale_x=scale_x,
                scale_y=scale_y,
                skew_y=skew_y,
                scale_origin_x=scale_origin_x,
                scale_origin_y=scale_origin_y,
            )
            paint_path = transform.map(path)
            paint_rect = paint_path.boundingRect()
            paint_left, paint_width = _n3_transformed_wipe_span(
                paint_path, style.stroke_width_px
            )
            paint_clip_rect = paint_rect
            geometry_transform = transform
            # 上正 glyph 列表：bake 路径与 A3 glow 缓存共用。
            group_glyphs = []
            for ci in indices:
                layout_glyph = glyphs_by_index[ci] if ci < len(glyphs_by_index) else None
                if layout_glyph is not None:
                    group_glyphs.append(layout_glyph)
                    continue
                group_glyphs.append(
                    _GlyphLayout(
                        index=ci,
                        text=line.chars[ci].text,
                        role_label=None,
                        style=style,
                        font=(font_for(line.chars[ci].text) if font_for is not None else font),
                        metrics=metrics,
                        left=char_x_ranges[ci][0],
                        width=char_x_ranges[ci][1] - char_x_ranges[ci][0],
                        vector_glyph=line.chars[ci].vector_glyph,
                    )
                )
            if _glow_cache_enabled():
                glow_run = group_glyphs
                glow_transform = transform
        else:
            apply_transform = _character_transform(
                center_x=left + width / 2,
                center_y=baseline_y - metrics.ascent() + metrics.height() / 2,
                dx=dx,
                dy=dy,
                rotation=rotation,
                scale_x=scale_x,
                scale_y=scale_y,
                skew_y=skew_y,
            )
        char_states.append(
            _CharTransitionPaintState(
                index=index,
                opacity=opacity,
                paint_path=paint_path,
                paint_rect=paint_rect,
                paint_left=float(paint_left),
                paint_width=float(paint_width),
                fill_ratio=fill_ratio,
                apply_transform=apply_transform,
                geometry_transform=geometry_transform,
                glow_run=glow_run,
                glow_transform=glow_transform,
                glow_state=glow_state,
                paint_clip_rect=paint_clip_rect,
            )
        )

    def _enter_state_painter(state: _CharTransitionPaintState) -> None:
        painter.save()
        painter.setOpacity(painter.opacity() * state.opacity)
        if (
            state.apply_transform is not None
            and not state.apply_transform.isIdentity()
        ):
            painter.setTransform(state.apply_transform, combine=True)

    # glow 遍：全部装饰（弥散辉光 + 光晕）垫在所有主体之下。
    for state in char_states:
        if state.guide_glyph is not None:
            continue
        _enter_state_painter(state)
        try:
            if state.glow_state is not None:
                _paint_transition_glow_halo(
                    painter,
                    state.paint_path,
                    float(style.font_size_px),
                    state.glow_state[0],
                    state.glow_state[1],
                    bright=state.glow_state[2],
                )
            _paint_char_karaoke_stack(
                painter,
                state.paint_path,
                state.paint_rect,
                char_x=state.paint_left,
                char_width=state.paint_width,
                baseline_y=baseline_y,
                metrics=metrics,
                colors=colors,
                style=style,
                ratio=state.fill_ratio,
                rtl=rtl,
                clip_rect=state.paint_clip_rect,
                glow_run=state.glow_run,
                glow_transform=state.glow_transform,
                geometry_transform=state.geometry_transform,
                fill_rect=fill_rect,
                phase="glow",
            )
        finally:
            painter.restore()

    # body 遍：全部主体（描边/填充）+ 导唱符 + 扫字线。
    for state in char_states:
        _enter_state_painter(state)
        try:
            if state.guide_glyph is not None:
                _paint_bitmap_guide_transition_glyph(
                    painter,
                    state.guide_glyph,
                    fill_segments or [],
                    baseline_y,
                    line,
                    intervals,
                    state.index,
                    t_ms,
                    transition,
                    style,
                    rtl=rtl,
                    anim_ms=t_ms - guide_anim_anchor_ms,
                )
                continue
            _paint_char_karaoke_stack(
                painter,
                state.paint_path,
                state.paint_rect,
                char_x=state.paint_left,
                char_width=state.paint_width,
                baseline_y=baseline_y,
                metrics=metrics,
                colors=colors,
                style=style,
                ratio=state.fill_ratio,
                rtl=rtl,
                clip_rect=state.paint_clip_rect,
                glow_run=state.glow_run,
                glow_transform=state.glow_transform,
                geometry_transform=state.geometry_transform,
                fill_rect=fill_rect,
                phase="body",
            )
            if scanline_context is not None:
                params, scanline_front = scanline_context
                front = scanline_front
                if transition.effect == "utopia" and state.geometry_transform is not None:
                    front = _map_scanline_front(
                        front, float(baseline_y), state.geometry_transform
                    )
                _paint_scanline_strip(
                    painter,
                    state.paint_path,
                    state.paint_rect,
                    front=front,
                    params=params,
                    style=style,
                    rtl=rtl,
                    colors=_effective_karaoke_colors(style),
                    opacity=state.opacity,
                )
        finally:
            painter.restore()


def _line_ranges_center_x(char_x_ranges: list[tuple[int, int]]) -> float:
    """converge_out 收拢目标：整行字符框的水平中心（与 C++ 行布局界合同口径）。"""
    if not char_x_ranges:
        return 0.0
    left = min(ranges[0] for ranges in char_x_ranges)
    right = max(ranges[1] for ranges in char_x_ranges)
    return (left + right) / 2.0


def _apply_character_transform(
    painter: QPainter,
    *,
    center_x: float,
    center_y: float,
    dx: float,
    dy: float,
    rotation: float,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    skew_y: float = 0.0,
    scale_origin_x: float | None = None,
    scale_origin_y: float | None = None,
) -> None:
    transform = _character_transform(
        center_x=center_x,
        center_y=center_y,
        dx=dx,
        dy=dy,
        rotation=rotation,
        scale_x=scale_x,
        scale_y=scale_y,
        skew_y=skew_y,
        scale_origin_x=scale_origin_x,
        scale_origin_y=scale_origin_y,
    )
    if transform.isIdentity():
        return
    painter.setTransform(transform, combine=True)




def _paint_after_fill_path(
    painter: QPainter,
    path: QPainterPath,
    fill: PaintFill,
    rect: QRectF,
    fill_segments: list[_FillSegment],
    y: int,
    metrics: QFontMetrics,
    t_ms: int,
    rtl: bool = False,
) -> None:
    _paint_after_path(
        painter, path, fill, rect, None, fill_segments, y, metrics, t_ms, rtl
    )


def _paint_after_stroke_path(
    painter: QPainter,
    path: QPainterPath,
    fill: PaintFill,
    rect: QRectF,
    width: int,
    fill_segments: list[_FillSegment],
    y: int,
    metrics: QFontMetrics,
    t_ms: int,
    rtl: bool = False,
) -> None:
    _paint_after_path(
        painter, path, fill, rect, width, fill_segments, y, metrics, t_ms, rtl
    )


def _paint_after_path(
    painter: QPainter,
    path: QPainterPath,
    fill: PaintFill,
    rect: QRectF,
    stroke_width: int | None,
    fill_segments: list[_FillSegment],
    y: int,
    metrics: QFontMetrics,
    t_ms: int,
    rtl: bool = False,
) -> None:
    # 卡拉ok填色是连续扫光，已唱字符总是连续从一侧开始；把 N 个相邻 char
    # clip 合并成单 clip rect → 整 line path 只画一次，不再 N 次重复绘制。
    band = _fill_clip_band(fill_segments, t_ms, rtl)
    if band is None:
        return
    clip = _horizontal_after_path_clip_rect(
        fill_segments, y, metrics, t_ms, rtl, stroke_width
    )
    if clip is None:
        return
    painter.save()
    try:
        painter.setClipRect(clip)
        if stroke_width is None:
            _paint_fill_path(painter, path, fill, rect)
        else:
            _paint_stroke_path(painter, path, fill, rect, stroke_width)
    finally:
        painter.restore()


def _horizontal_after_path_clip_rect(
    fill_segments: list[_FillSegment],
    y: int,
    metrics: QFontMetrics,
    t_ms: int,
    rtl: bool,
    stroke_width: int | None,
) -> QRectF | None:
    band = _fill_clip_band(fill_segments, t_ms, rtl)
    if band is None:
        return None
    fill_start, fill_end = band
    stroke_pad = 0 if stroke_width is None else math.ceil(stroke_width / 2)
    return QRectF(
        float(fill_start - stroke_pad),
        float(y - metrics.ascent() - stroke_pad),
        float((fill_end - fill_start) + stroke_pad),
        float(metrics.height() + stroke_pad * 2),
    )


def _legacy_fill_extent_end(
    char_widths: list[int],
    intervals: list[tuple[int, int]],
    x0: int,
    t_ms: int,
) -> int:
    """Return rightmost x of the karaoke-filled extent at ``t_ms``.

    卡拉ok填色按字符顺序左→右推进，给定 ``t_ms`` 时一定形如
    "前 k 个字符全填 + 第 k+1 个字符部分填 + 之后全空"。本函数返回填色
    末端的 x 坐标；与 ``x0`` 相等表示当前没有字符被填到（直接早退）。
    """
    fill_end = x0
    cursor_x = x0
    for w, (cs, ce) in zip(char_widths, intervals):
        ratio = char_fill_ratio(cs, ce, t_ms)
        if ratio <= 0.0:
            break
        if ratio >= 1.0:
            cursor_x += w
            fill_end = cursor_x
            continue
        # 部分填色——也是最后一个被填到的字符
        fill_end = cursor_x + int(round(w * ratio))
        break
    return fill_end


def _char_ink_x_ranges(
    texts: list[str],
    fonts: list[QFont],
    char_lefts: list[int],
    char_path_offsets: list[float] | None = None,
) -> list[tuple[int, int]]:
    """每个字符的墨水水平边界（绝对坐标 ``(ink_left, ink_right)``）。

    走字（卡拉ok 扫光）严格按字形**墨水**推进，而非按 advance 框。advance 含字形
    左右两侧的 side bearing 与字间空隙，纯按 advance 走会让扫光锋面与字形墨水错位
    （字头偏慢——锋面停在左侧空白上墨水迟迟不染；字尾悬空——墨水早已染满而锋面还在
    右侧空白里推进）。这里用 ``QPainterPath.addText`` 的矢量包围盒取墨水边界：与实际
    ``fillPath`` 绘制同源、与 DPR/点阵 strike 无关。空白字符无墨水 → 零宽 ``(left, left)``。
    与 SUG ``karaoke_preview.py`` 的 ``_ink_bounds``（``tightBoundingRect``）同口径。
    """
    if char_path_offsets is None:
        char_path_offsets = [0.0 for _ in char_lefts]
    ranges: list[tuple[int, int]] = []
    for text, font, left, path_offset_x in zip(texts, fonts, char_lefts, char_path_offsets):
        if not text or text.isspace():
            ranges.append((left, left))
            continue
        path = QPainterPath()
        path.addText(float(left + path_offset_x), 0.0, font, text)
        path = _embolden_glyph_path(path, font)
        br = path.boundingRect()
        if br.isEmpty():
            ranges.append((left, left))
        else:
            ranges.append((int(math.floor(br.left())), int(math.ceil(br.right()))))
    return ranges


def _karaoke_fill_segments(
    char_widths: list[int],
    intervals: list[tuple[int, int]],
    ink_x_ranges: list[tuple[int, int]],
    active_rubies: list[RubyAnnotation],
    line: TimingLine,
    *,
    release_x_ranges: list[tuple[int, int]] | None = None,
    layout_x_ranges: list[tuple[int, int]] | None = None,
    ruby_main_progress_mode: str = "checkpoint_segments",
) -> list[_FillSegment]:
    return _build_horizontal_karaoke_fill_segments(
        char_widths,
        intervals,
        ink_x_ranges,
        active_rubies,
        line,
        release_x_ranges=release_x_ranges,
        layout_x_ranges=layout_x_ranges,
        ruby_main_progress_mode=ruby_main_progress_mode,
    )


_BITMAP_GUIDE_PORTS = BitmapGuidePorts(
    fill_clip_band=lambda *args, **kwargs: _fill_clip_band(*args, **kwargs),
    fill_clip_band_for_glyphs=lambda *args, **kwargs: (
        _fill_clip_band_for_glyphs(*args, **kwargs)
    ),
    n3_following_wipe_band=lambda *args, **kwargs: (
        _n3_following_wipe_band(*args, **kwargs)
    ),
)


_HORIZONTAL_LAYER_STACK_PORTS = LayerStackPorts(
    bitmap_guide_layer=lambda *args, **kwargs: _BitmapGuideLayer(*args, **kwargs),
    fill_clip_band_for_glyphs=lambda *args, **kwargs: (
        _fill_clip_band_for_glyphs(*args, **kwargs)
    ),
    glyph_run_after_glow_layer=lambda *args, **kwargs: (
        _GlyphRunAfterGlowLayer(*args, **kwargs)
    ),
    glyph_run_before_glow_layer=lambda *args, **kwargs: (
        _GlyphRunBeforeGlowLayer(*args, **kwargs)
    ),
    glyph_run_layer=lambda *args, **kwargs: _GlyphRunLayer(*args, **kwargs),
    glyph_run_split_glow_layer=lambda *args, **kwargs: (
        _GlyphRunSplitGlowLayer(*args, **kwargs)
    ),
)


_CHAR_TRANSITION_LAYER_STACK_PORTS = TransitionLayerStackPorts(
    bitmap_guide_layer=lambda *args, **kwargs: _BitmapGuideLayer(*args, **kwargs),
    fill_clip_band_for_glyphs=lambda *args, **kwargs: (
        _fill_clip_band_for_glyphs(*args, **kwargs)
    ),
    glyph_run_after_glow_layer=lambda *args, **kwargs: (
        _GlyphRunAfterGlowLayer(*args, **kwargs)
    ),
    glyph_run_before_glow_layer=lambda *args, **kwargs: (
        _GlyphRunBeforeGlowLayer(*args, **kwargs)
    ),
        glyph_run_grouped_glow_layer=lambda *args, **kwargs: (
            _GlyphRunGroupedGlowLayer(*args, **kwargs)
        ),
    glyph_run_layer=lambda *args, **kwargs: _GlyphRunLayer(*args, **kwargs),
)


_VERTICAL_PROGRESS_PORTS = VerticalProgressPorts(
    resolve_char_ruby_groups=_resolve_char_ruby_groups,
    character_fill_ratio=_character_fill_ratio,
)


# ---------------------------------------------------------------------------
# Before-layer 缓存：构建 / 查询
# ---------------------------------------------------------------------------


_TITLE_RENDER_PORTS = TitleRenderPorts(
    fill_signature=_fill_signature,
    make_raster_image=_make_raster_image,
    paint_text_stack=_paint_title_text_stack,
    raster_scale_key=_raster_scale_key,
    visual_padding=_title_visual_padding,
)


_VERTICAL_CACHE_PORTS = VerticalCachePorts(
    karaoke_state_signature=_karaoke_state_signature,
)


def _paint_rubies(
    painter: QPainter,
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    line: TimingLine,
    intervals: list[tuple[int, int]],
    char_x_ranges: list[tuple[int, int]],
    main_baseline_y: int,
    t_ms: int,
    rubies: list[RubyAnnotation],
    style: Style,
    transition: _LineCharTransition | None = None,
    main_ascent_px: int | None = None,
    text_layout: _TextLayout | None = None,
    draw_glow: bool = True,
    precomputed_layouts: tuple[_RubyLayout, ...] | None = None,
) -> None:
    # 理顺过的整行逆序行：注音分侧与主文字同向（从右往左），与 layout_rubies 同源。
    rtl = style.right_to_left != line.wipe_reverse
    painter.save()
    try:
        painter.setFont(ruby_font)
        layouts = list(precomputed_layouts) if precomputed_layouts is not None else _layout_rubies(
            ruby_metrics,
            line,
            intervals,
            char_x_ranges,
            main_baseline_y,
            rubies,
            style,
            main_ascent_px=main_ascent_px,
            text_layout=text_layout,
            ruby_font=ruby_font,
        )
        if transition is None:
            _paint_ruby_layers(
                painter,
                layouts,
                ruby_font,
                ruby_metrics,
                t_ms,
                style,
                rtl,
                draw_glow=draw_glow,
            )
            _paint_ruby_scanline_static(
                painter, layouts, ruby_font, ruby_metrics, t_ms, style, rtl
            )
            return
        for layout in layouts:
            ruby_style = layout.style
            target_ruby_font = layout.font or ruby_font
            target_ruby_metrics = layout.metrics or ruby_metrics
            indices = layout.indices
            paint_ruby = layout.ruby
            x = layout.x
            ruby_baseline_y = layout.baseline_y
            target_width = layout.target_width
            reading_w = layout.reading_width
            opacity, dx, dy, rotation, scale_x, scale_y, skew_y = 1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0
            if transition is not None:
                first_index = min(indices)
                last_index = max(indices)
                following_done_ms = (
                    _utopia_following_done_time(line, intervals, last_index, style)
                    if transition.effect == "utopia"
                    else None
                )
                opacity, dx, dy, rotation, scale_x, scale_y, skew_y = _transition_char_state(
                    style,
                    transition,
                    first_index,
                    max(len(line.chars), 1),
                    char_start_ms=intervals[first_index][0],
                    char_end_ms=intervals[last_index][1],
                    t_ms=t_ms,
                    frame_height=painter.device().height(),
                    following_done_ms=following_done_ms,
                )
            if opacity <= 0.0:
                continue
            painter.save()
            try:
                use_utopia_origin = transition is not None and transition.effect == "utopia"
                if use_utopia_origin:
                    _paint_ruby_text_units_with_transition(
                        painter,
                        paint_ruby,
                        target_ruby_font,
                        target_ruby_metrics,
                        x,
                        ruby_baseline_y,
                        t_ms,
                        ruby_style,
                        transition,
                        first_index,
                        max(len(line.chars), 1),
                        following_done_ms,
                        rtl,
                        target_width=target_width,
                        gradient_rect=layout.gradient_rect,
                        horizontal_gradient_rect=layout.horizontal_gradient_rect,
                    )
                else:
                    painter.setOpacity(painter.opacity() * opacity)
                    is_char_drip = transition.effect == "char_drip"
                    if is_char_drip:
                        center_x = x + reading_w
                        center_y = (
                            ruby_baseline_y
                            if transition.phase == "entry"
                            else ruby_baseline_y - target_ruby_metrics.height()
                        )
                    else:
                        center_x = x + reading_w / 2
                        center_y = (
                            ruby_baseline_y
                            - target_ruby_metrics.ascent()
                            + target_ruby_metrics.height() / 2
                        )
                    _apply_character_transform(
                        painter,
                        center_x=center_x,
                        center_y=center_y,
                        dx=dx,
                        dy=dy,
                        rotation=rotation,
                        scale_x=scale_x,
                        scale_y=scale_y,
                        skew_y=skew_y,
                    )
                    _paint_ruby_text(
                        painter,
                        paint_ruby,
                        target_ruby_font,
                        target_ruby_metrics,
                        x,
                        ruby_baseline_y,
                        t_ms,
                        ruby_style,
                        rtl,
                        target_width=target_width,
                        gradient_rect=layout.gradient_rect,
                        horizontal_gradient_rect=layout.horizontal_gradient_rect,
                        wipe_layout=layout,
                    )
            finally:
                painter.restore()
    finally:
        painter.restore()


_RUBY_LAYOUT_PORTS = RubyLayoutPorts(
    ruby_wipe_geometry=lambda *args, **kwargs: (
        _ruby_wipe_geometry(*args, **kwargs)
    ),
)


def _layout_rubies(
    ruby_metrics: QFontMetrics,
    line: TimingLine,
    intervals: list[tuple[int, int]],
    char_x_ranges: list[tuple[int, int]],
    main_baseline_y: int,
    rubies: list[RubyAnnotation],
    style: Style,
    *,
    main_ascent_px: int | None = None,
    text_layout: _TextLayout | None = None,
    ruby_font: QFont | None = None,
    signal_band_left: float | None = None,
) -> list[_RubyLayout]:
    return _build_horizontal_ruby_layouts(
        ruby_metrics,
        line,
        intervals,
        char_x_ranges,
        main_baseline_y,
        rubies,
        style,
        _RUBY_LAYOUT_PORTS,
        main_ascent_px=main_ascent_px,
        text_layout=text_layout,
        ruby_font=ruby_font,
        signal_band_left=signal_band_left,
    )


_HORIZONTAL_LAYOUT_PORTS = HorizontalLayoutPorts(
    char_layout_width=lambda *args, **kwargs: _char_layout_width(*args, **kwargs),
    layout_rubies=_layout_rubies,
    role_ruby_vertical_extra=_role_ruby_vertical_extra,
)


def _paint_ruby_layers(
    painter: QPainter,
    layouts: list[_RubyLayout],
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    t_ms: int,
    style: Style,
    rtl: bool,
    *,
    draw_glow: bool = True,
) -> None:
    _TEXT_RUN_COMPOSITOR.paint_ordered(
        painter,
        LayerContext(t_ms=t_ms, logical_w=0, logical_h=0),
        _ruby_text_layers(
            layouts, ruby_font, ruby_metrics, t_ms, style, rtl, draw_glow=draw_glow
        ),
    )


def _paint_ruby_glow_layers(
    painter: QPainter,
    layouts: list[_RubyLayout],
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    t_ms: int,
    style: Style,
    rtl: bool,
) -> None:
    _TEXT_RUN_COMPOSITOR.paint_ordered(
        painter,
        LayerContext(t_ms=t_ms, logical_w=0, logical_h=0),
        _ruby_glow_layers(layouts, ruby_font, ruby_metrics, t_ms, style, rtl),
    )


def _ruby_text_layers(
    layouts: list[_RubyLayout],
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    t_ms: int,
    style: Style,
    rtl: bool,
    *,
    draw_glow: bool = True,
) -> list:
    return _build_horizontal_ruby_text_layers(
        layouts,
        ruby_font,
        ruby_metrics,
        t_ms,
        style,
        rtl,
        _RUBY_STACK_PORTS,
        draw_glow=draw_glow,
    )


def _ruby_glow_layers(
    layouts: list[_RubyLayout],
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    t_ms: int,
    style: Style,
    rtl: bool,
) -> list:
    return _build_horizontal_ruby_glow_layers(
        layouts,
        ruby_font,
        ruby_metrics,
        t_ms,
        style,
        rtl,
        _RUBY_STACK_PORTS,
    )


def _ruby_layer_stack(
    layout: _LineLayout,
    line: TimingLine,
    t_ms: int,
    style: Style,
) -> list:
    return _build_horizontal_ruby_layer_stack(
        layout,
        line,
        t_ms,
        style,
        _RUBY_STACK_PORTS,
    )


class _RubySplitGlowLayer(_HorizontalRubySplitGlowLayer):
    """Compatibility adapter that injects Painter ruby raster ports."""

    def __init__(
        self,
        ruby_layout: _RubyLayout,
        ruby_font: QFont,
        ruby_metrics: QFontMetrics,
        t_ms: int,
        style: Style,
        rtl: bool,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
    ) -> None:
        super().__init__(
            ruby_layout=ruby_layout,
            ruby_font=ruby_font,
            ruby_metrics=ruby_metrics,
            t_ms=t_ms,
            style=style,
            rtl=rtl,
            ports=_RUBY_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
        )


class _RubyGlowLayer(_HorizontalRubyGlowLayer):
    """Compatibility adapter that injects Painter ruby raster ports."""

    def __init__(
        self,
        ruby_layout: _RubyLayout,
        ruby_font: QFont,
        ruby_metrics: QFontMetrics,
        t_ms: int,
        style: Style,
        rtl: bool,
        after: bool,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
    ) -> None:
        super().__init__(
            ruby_layout=ruby_layout,
            ruby_font=ruby_font,
            ruby_metrics=ruby_metrics,
            t_ms=t_ms,
            style=style,
            rtl=rtl,
            after=after,
            ports=_RUBY_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
        )


class _RubyTextLayer(_HorizontalRubyTextLayer):
    """Compatibility adapter that injects Painter ruby raster ports."""

    def __init__(
        self,
        ruby_layout: _RubyLayout,
        ruby_font: QFont,
        ruby_metrics: QFontMetrics,
        t_ms: int,
        style: Style,
        rtl: bool,
        after: bool,
        z_index: int = 0,
        scope: str = SCOPE_LINE,
        draw_glow: bool = True,
    ) -> None:
        super().__init__(
            ruby_layout=ruby_layout,
            ruby_font=ruby_font,
            ruby_metrics=ruby_metrics,
            t_ms=t_ms,
            style=style,
            rtl=rtl,
            after=after,
            ports=_RUBY_LAYER_PORTS,
            z_index=z_index,
            scope=scope,
            draw_glow=draw_glow,
        )




def _paint_ruby_text_units_with_transition(
    painter: QPainter,
    ruby: RubyAnnotation,
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    x: int,
    baseline_y: int,
    t_ms: int,
    style: Style,
    transition: _LineCharTransition,
    char_index: int,
    char_count: int,
    following_done_ms: int | None,
    rtl: bool = False,
    target_width: int | float | None = None,
    gradient_rect: QRectF | None = None,
    horizontal_gradient_rect: QRectF | None = None,
) -> None:
    visual_units = _ruby_visual_units_and_intervals(ruby)
    # RTL：按音节反转排布顺序，使首音节落在最右；各音节计时不变。
    if rtl:
        visual_units = list(reversed(visual_units))
    units = [unit for unit, _interval in visual_units]
    intervals = [interval for _unit, interval in visual_units]
    if not units or len(units) != len(intervals):
        _paint_ruby_text(
            painter,
            ruby,
            ruby_font,
            ruby_metrics,
            x,
            baseline_y,
            t_ms,
            style,
            rtl,
            target_width=target_width,
            gradient_rect=gradient_rect,
            horizontal_gradient_rect=horizontal_gradient_rect,
        )
        return

    layout_units = _ruby_layout_units(
        units, ruby_metrics, x, target_width, style=style, base_text=ruby.kanji
    )
    scanline_params = (
        _scanline_params_for_style(style)
        if effective_karaoke_scanline(style)
        else None
    )
    for (unit, unit_x, unit_width), (start_ms, end_ms) in zip(layout_units, intervals):
        # GPU 对齐：逐单元按脚本选字体（D2D measureFace == drawingFace），
        # 假名/英数混排读音里英数单元用拉丁字体绘制与测量。
        unit_font = _build_ruby_font_for_text(style, unit)
        unit_metrics = QFontMetrics(unit_font)
        opacity, dx, dy, rotation, scale_x, scale_y, skew_y = _transition_char_state(
            style,
            transition,
            char_index,
            char_count,
            char_start_ms=start_ms,
            char_end_ms=end_ms,
            t_ms=t_ms,
            frame_height=painter.device().height(),
            following_done_ms=following_done_ms,
        )
        if opacity > 0.0:
            painter.save()
            try:
                painter.setOpacity(painter.opacity() * opacity)
                scale_origin_x, scale_origin_y = _character_scale_origin(
                    style, unit_x, baseline_y
                )
                transform = _character_transform(
                    center_x=unit_x + unit_width / 2,
                    center_y=(
                        baseline_y
                        - unit_metrics.ascent()
                        + unit_metrics.height() / 2
                    ),
                    dx=dx,
                    dy=dy,
                    rotation=rotation,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    skew_y=skew_y,
                    scale_origin_x=scale_origin_x,
                    scale_origin_y=scale_origin_y,
                )
                _paint_ruby_text_fragment(
                    painter,
                    unit,
                    unit_font,
                    unit_metrics,
                    unit_x,
                    baseline_y,
                    char_fill_ratio(start_ms, end_ms, t_ms),
                    style,
                    rtl,
                    transform=transform,
                    gradient_rect=gradient_rect,
                    horizontal_gradient_rect=horizontal_gradient_rect,
                    scanline_params=scanline_params,
                )
            finally:
                painter.restore()


def _paint_ruby_text(
    painter: QPainter,
    ruby: RubyAnnotation,
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    x: int,
    baseline_y: int,
    t_ms: int,
    style: Style,
    rtl: bool = False,
    target_width: int | float | None = None,
    gradient_rect: QRectF | None = None,
    horizontal_gradient_rect: QRectF | None = None,
    wipe_layout: _RubyLayout | None = None,
) -> None:
    # RTL：按可见字形反转读音——小书き假名(ゃゅょ等)是独立字形，也要反过来；
    # 只有零宽浊点/半浊点(゙゚)留在基字后。直接 reading[::-1] 会让浊点
    # 漂移，所以用 _ruby_utopia_visual_units 切分后反转。
    reading = (
        "".join(reversed(_ruby_utopia_visual_units(ruby.reading))) if rtl else ruby.reading
    )
    path, rect = _ruby_text_path_and_rect(
        reading,
        ruby_font,
        ruby_metrics,
        x,
        baseline_y,
        target_width,
        style,
        base_text=ruby.kanji,
    )
    _paint_ruby_karaoke_path(
        painter,
        path,
        rect,
        ruby,
        t_ms,
        style,
        rtl,
        ruby_metrics,
        gradient_rect=gradient_rect,
        horizontal_gradient_rect=horizontal_gradient_rect,
        wipe_layout=wipe_layout,
    )


def _paint_ruby_scanline_static(
    painter: QPainter,
    layouts: list[_RubyLayout],
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    t_ms: int,
    style: Style,
    rtl: bool,
) -> None:
    """静态路径的注音扫字线：各注音自己的走字锋面处叠加高亮发光带。"""

    if not effective_karaoke_scanline(style):
        return
    params = _scanline_params_for_style(style)
    for layout in layouts:
        visible, complete, front = _ruby_wipe_state(layout, t_ms)
        if (
            not visible
            or complete
            # 间隔期锋面停驻时不画高亮带（相控口径，与主文字一致）。
            or not _ruby_front_is_moving(layout, t_ms)
        ):
            continue
        target_ruby_font = layout.font or ruby_font
        target_ruby_metrics = layout.metrics or ruby_metrics
        reading = (
            "".join(reversed(_ruby_utopia_visual_units(layout.ruby.reading)))
            if rtl
            else layout.ruby.reading
        )
        path, rect = _ruby_text_path_and_rect(
            reading,
            target_ruby_font,
            target_ruby_metrics,
            layout.x,
            layout.baseline_y,
            layout.target_width,
            style,
            base_text=layout.ruby.kanji,
        )
        _paint_scanline_strip(
            painter,
            path,
            rect,
            front=front,
            params=params,
            style=layout.style,
            rtl=rtl,
            colors=_effective_ruby_karaoke_colors(layout.style),
            allow_column=False,
        )


_RUBY_STACK_PORTS = RubyStackPorts(
    ruby_glow_layer=lambda *args, **kwargs: _RubyGlowLayer(*args, **kwargs),
    ruby_split_glow_layer=lambda *args, **kwargs: (
        _RubySplitGlowLayer(*args, **kwargs)
    ),
    ruby_text_layer=lambda *args, **kwargs: _RubyTextLayer(*args, **kwargs),
)


def _paint_ruby_text_fragment(
    painter: QPainter,
    text: str,
    ruby_font: QFont,
    ruby_metrics: QFontMetrics,
    x: int | float,
    baseline_y: int | float,
    ratio: float,
    style: Style,
    rtl: bool = False,
    transform: QTransform | None = None,
    gradient_rect: QRectF | None = None,
    horizontal_gradient_rect: QRectF | None = None,
    scanline_params: _ScanlineParams | None = None,
) -> None:
    path = _positioned_glyph_path(text, ruby_font, float(x), float(baseline_y), style)
    rect = QRectF(
        float(x),
        float(baseline_y - ruby_metrics.ascent()),
        float(ruby_metrics.horizontalAdvance(text)),
        float(ruby_metrics.height()),
    )
    transformed = transform is not None and not transform.isIdentity()
    if transformed:
        path = transform.map(path)
        rect = path.boundingRect()
    _paint_ruby_karaoke_fragment(
        painter,
        path,
        rect,
        ratio,
        style,
        rtl,
        fill_rect=gradient_rect,
        horizontal_fill_rect=horizontal_gradient_rect,
    )
    if scanline_params is not None and 0.0 < ratio < 1.0:
        front = float(x) + float(
            ruby_metrics.horizontalAdvance(text)
        ) * ((1.0 - ratio) if rtl else ratio)
        if transformed:
            front = _map_scanline_front(front, float(baseline_y), transform)
        _paint_scanline_strip(
            painter,
            path,
            rect,
            front=front,
            params=scanline_params,
            style=style,
            rtl=rtl,
            colors=_effective_ruby_karaoke_colors(style),
            allow_column=False,
        )


def _paint_ruby_karaoke_path(
    painter: QPainter,
    path: QPainterPath,
    rect: QRectF,
    ruby: RubyAnnotation,
    t_ms: int,
    style: Style,
    rtl: bool = False,
    ruby_metrics: QFontMetrics | None = None,
    gradient_rect: QRectF | None = None,
    horizontal_gradient_rect: QRectF | None = None,
    wipe_layout: _RubyLayout | None = None,
) -> None:
    after_clip_rect = None
    before_glow_clip_rect = None
    if wipe_layout is not None and ruby_metrics is not None:
        visible, complete, _front = _ruby_wipe_state(wipe_layout, t_ms)
        if not visible:
            ratio = 0.0
        elif complete:
            ratio = 1.0
        else:
            # 走字进行中：before / after 两层都要画（此前强制 ratio=1.0 会把
            # before 层整个跳过，未唱读音在过渡窗口内消失）。实际几何完全由
            # 段式 front 的两个 clip rect 决定，中间 ratio 只用于让 fragment
            # 同时走两层的分支。
            ratio = 0.5
            after_clip_rect = _ruby_after_clip_rect_at_time(
                wipe_layout, ruby_metrics, style, rtl, t_ms
            )
            if _ruby_glow_states_differ(style):
                before_glow_clip_rect = _ruby_before_clip_rect_at_time(
                    wipe_layout, ruby_metrics, style, rtl, t_ms
                )
    else:
        ratio = _ruby_progress_ratio(ruby, t_ms, ruby_metrics)
    _paint_ruby_karaoke_fragment(
        painter,
        path,
        rect,
        ratio,
        style,
        rtl,
        fill_rect=gradient_rect,
        horizontal_fill_rect=horizontal_gradient_rect,
        after_clip_rect=after_clip_rect,
        before_glow_clip_rect=before_glow_clip_rect,
    )


_VERTICAL_RASTER_PORTS = VerticalRasterPorts(
    paint_text_layer_stack=_paint_text_layer_stack,
    visual_stroke_extent=_visual_stroke_extent,
    glow_extent=_glow_extent,
)

_VERTICAL_RUBY_PORTS = VerticalRubyPorts(
    raster=_VERTICAL_RASTER_PORTS,
    cache=_VERTICAL_CACHE_PORTS,
    paint_style=_ruby_paint_style,
    shadow_dx=_ruby_shadow_dx,
    shadow_dy=_ruby_shadow_dy,
    glow_radius=_ruby_glow_radius,
    decoration_kind=_ruby_decoration_kind,
    effective_colors=_effective_ruby_karaoke_colors,
)

_VERTICAL_LAYER_PORTS = VerticalLayerPorts(
    progress=_VERTICAL_PROGRESS_PORTS,
    raster=_VERTICAL_RASTER_PORTS,
    cache=_VERTICAL_CACHE_PORTS,
    main_stroke2_width=_main_stroke2_width,
    glow_radius=_glow_radius,
    ruby=_VERTICAL_RUBY_PORTS,
)
