"""在真实 Skia 字幕帧上核对光学滤镜的方向、光源和透明边缘。"""
from dataclasses import replace

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.models import TimingChar, style_from_dict, style_to_dict
from krok_helper.subtitle_render.domain.paint import PaintFill
from test_subtitle_skia_line_fade import premultiplied
from test_subtitle_skia_print_filters import (
    binary,
    frames,
    source,
)
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures
from test_subtitle_skia_print_filters import print_font  # noqa: F401 - pytest fixtures
from post_filter_fixture import first_filter, with_post_filter


def optical_line(kind, *, bright=True, detail=75):
    """同一排矩形测试字带细笔画及粗描边，深色版本用于检查假光源。"""
    track, style = source(kind)
    glyphs = [TimingChar(c, 200 + i * 110) for i, c in enumerate('AWifiAWW')]
    track = replace(track, lines=[replace(track.lines[0], chars=glyphs, end_ms=1300)])
    fill = PaintFill(color='#FF202020')
    stroke = PaintFill(color='#FFFFFFFF' if bright else '#FF202020')
    colors = style.karaoke_colors
    colors = replace(colors, before=replace(colors.before, text=fill, stroke=stroke),
                     after=replace(colors.after, text=fill, stroke=stroke))
    return track, with_post_filter(style, karaoke_colors=colors, stroke_width_px=10, post_filter_param_pct=detail)


@pytest.mark.parametrize('kind', ['directional_blur', 'starburst', 'radial_blur', 'anamorphic_flare'])
def test_optical_project_and_trigger_round_trip(kind):
    """保存后的类型、强度、参数及作者指定的触发时机均须原样恢复。"""
    _, style = optical_line(kind)
    for trigger in ('always', 'singing', 'transition'):
        authored = with_post_filter(style, post_filter_strength_pct=79, post_filter_trigger=trigger)
        restored = style_from_dict(style_to_dict(authored))
        assert (restored.post_filter_enabled, first_filter(restored).kind, first_filter(restored).param_pct,
                first_filter(restored).strength_pct, first_filter(restored).trigger) == (True, kind, 75, 79, trigger)


def test_directional_default_on_selection_preserves_loaded_trigger(application):
    """手动选择方向性模糊时走入退场，回读或调整参数时保留作者的触发时机。"""
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
    panel = PropertyPanel()
    try:
        _, old = optical_line('bloom')
        panel.set_style(old)
        combo = panel._post_filter_kind_combo
        combo.setCurrentIndex(combo.findData('directional_blur'))
        assert first_filter(panel.subtitle_style).trigger == 'transition'
        panel._post_filter_param_control.setValue(25)
        assert '45°' in panel._post_filter_param_label.text()
        for trigger in ('always', 'singing'):
            panel.set_style(with_post_filter(old, post_filter_kind='directional_blur', post_filter_trigger=trigger))
            panel._post_filter_strength_control.setValue(49)
            assert panel._post_filter_trigger_pill.currentRouteKey() == trigger
            assert first_filter(panel.subtitle_style).trigger == trigger
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize('kind', ['directional_blur', 'starburst', 'radial_blur', 'anamorphic_flare'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_optical_gpu_raster_transition_replay_and_clear_frame(binary, kind, dpr):
    """入场出现效果，稳定演唱时收干净；回拖与隐藏行都不能残留上一帧。"""
    track, style = optical_line(kind)
    times = (50, 900, 50, 3100)
    outputs = {}
    for target in ('gpu', 'raster'):
        baseline = frames(binary, (track, replace(style, post_filter_enabled=False)), target, times[:2], dpr)
        active = frames(binary, (track, with_post_filter(style, post_filter_trigger='transition')), target, times, dpr)
        zero, = frames(binary, (track, with_post_filter(style, post_filter_strength_pct=0)), target, (times[0],), dpr)
        assert np.array_equal(baseline[0], zero)
        assert np.any(active[0][..., 3] != baseline[0][..., 3])
        assert np.array_equal(active[1], baseline[1])
        assert np.array_equal(active[0], active[2])
        assert not active[-1].any()
        assert not active[0][:30].any() and not active[0][-30:].any()
        outputs[target] = active[0]
    gpu, raster = outputs['gpu'], outputs['raster']
    covered = (gpu[..., 3] > 8) | (raster[..., 3] > 8)
    delta = np.abs(premultiplied(gpu) - premultiplied(raster))[covered]
    assert delta.mean() < 3 and np.percentile(delta, 95) < 10


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_directional_blur_spreads_monochrome_ink_along_selected_axis(binary, target):
    """水平、45 度、竖直分别只沿设置的轴扩散，同一暗字也须出现连续拖尾。"""
    track, style = optical_line('directional_blur', bright=False)
    # 测试字库的 A 是矩形。仅留一个居中字，直接测量四边与四角落在字外的像素。
    track = replace(track, lines=[replace(track.lines[0], chars=[TimingChar('A', 200)])])
    style = replace(style, stroke_width_px=0, line_y_position='center', line_horizontal_layout='center')
    baseline, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    y, x = np.nonzero(baseline[..., 3] > 3)
    top, bottom, left, right = y.min(), y.max(), x.min(), x.max()
    height, width = baseline.shape[:2]
    assert min(left, width - right - 1, top, height - bottom - 1) >= 10
    for detail in (0, 25, 50):
        result, = frames(binary, (track, with_post_filter(style, post_filter_param_pct=detail)), target)
        alpha = result[..., 3]
        y, x = np.nonzero(alpha > 3)
        outward_x = (left - x.min(), x.max() - right)
        outward_y = (top - y.min(), y.max() - bottom)
        if detail == 0:
            assert min(outward_x) >= 2 and max(map(abs, outward_y)) <= 1, (outward_x, outward_y)
        elif detail == 50:
            assert min(outward_y) >= 2 and max(map(abs, outward_x)) <= 1, (outward_x, outward_y)
        else:
            assert min(*outward_x, *outward_y) >= 1
            # 正 45° 只向左上及右下拖长。圆形模糊或负 45° 无法通过这组四角对照。
            along = min(alpha[:top, :left].max(), alpha[bottom + 1:, right + 1:].max())
            across = max(alpha[:top, right + 1:].max(), alpha[bottom + 1:, :left].max())
            assert int(along) > int(across) + 8, (along, across)
        # 单色输入不应被误画成 RGB 色散。
        core = result[..., 3] > 64
        assert np.ptp(result[..., :3][core], axis=1).max() <= 1


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_starburst_twinkles_on_still_text_and_replays(binary, target):
    track, style = optical_line('starburst', detail=100)
    times = (1500, 1900, 2300, 1500)
    still = frames(binary, (track, style), target, times)
    assert all(np.array_equal(frame, still[0]) for frame in still[1:])
    plain, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    moving = frames(binary, (track, with_post_filter(style, post_filter_starburst_mode='twinkle')), target, times)
    assert np.array_equal(moving[0], moving[-1])
    opaque = plain[..., 3] == 255
    assert opaque.any() and all(np.array_equal(frame[opaque], still[0][opaque]) for frame in moving)
    # Half a cycle later some rays brighten while others fade, even after the wipe ends.
    delta = moving[2][..., 3].astype(int) - moving[0][..., 3].astype(int)
    outside = plain[..., 3] == 0
    assert delta[outside].max() > 8 and delta[outside].min() < -8


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_starburst_draws_sparse_rays_outside_white_outline_only(binary, target):
    """白色边缘能向外出芒，暗边不发光，实心细笔画仍然可读。"""
    track, style = optical_line('starburst', detail=100)
    plain, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    stars, = frames(binary, (track, style), target)
    core = plain[..., 3] == 255
    assert core.any() and np.array_equal(stars[core], plain[core])
    ys, xs = np.nonzero(plain[..., 3])
    # 跳过紧贴字边的抗锯齿像素，再取上下外缘。整排白边发亮会铺满这些列。
    outer = (stars[..., 3] > 4)
    outer[max(ys.min() - 2, 0):ys.max() + 3] = False
    ray_columns = np.count_nonzero(outer.any(axis=0))
    assert 0 < ray_columns < (xs.max() - xs.min() + 1) * .45, ray_columns
    track, dark = optical_line('starburst', bright=False)
    plain_dark, = frames(binary, (track, replace(dark, post_filter_enabled=False)), target)
    dark_stars, = frames(binary, (track, dark), target)
    # Raster 的中间图层可能将抗锯齿 alpha 2 舍入成 1；全透明和实心区须严格不变。
    assert not dark_stars[plain_dark[..., 3] == 0].any()
    opaque = plain_dark[..., 3] == 255
    assert opaque.any() and np.array_equal(dark_stars[opaque], plain_dark[opaque])
    # 离屏图层与直接绘制的覆盖率最多差 1，重新预乘后边缘 RGB 会再经历一次舍入。
    alpha = np.abs(dark_stars[..., 3].astype(int) - plain_dark[..., 3])
    rounded = alpha <= 1
    if target == 'raster':
        # Raster 的 4×4 超采样对整数平移并非严格不变：曲线点加上图层原点后可能跨过 1/256 像素的
        # 舍入界，个别边缘像素差一个子采样。同一帧里相隔整数像素的两个相同字形也会如此，与滤镜无关。
        edge = (plain_dark[..., 3] > 0) & (plain_dark[..., 3] < 255)
        assert np.all(edge[~rounded]) and alpha.max() <= 16
        assert np.count_nonzero(~rounded) <= np.count_nonzero(edge) // 100
    else:
        assert rounded.all()
    assert np.max(np.abs(premultiplied(dark_stars) - premultiplied(plain_dark))[rounded]) <= 2


def stacked(style, *entries):
    return replace(style, post_filter_enabled=True, post_filters=tuple(entries))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_stacked_filters_apply_in_list_order(binary, target):
    """叠加的滤镜都要生效、顺序决定结果；停用的滤镜与移除它完全相同。"""
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry
    track, style = optical_line('bloom')
    wave, bloom = PostFilterEntry('wave', strength_pct=90), PostFilterEntry('bloom', strength_pct=90)
    looks = {
        'wave': stacked(style, wave),
        'bloom': stacked(style, bloom),
        'wave+bloom': stacked(style, wave, bloom),
        'bloom+wave': stacked(style, bloom, wave),
        'wave+off': stacked(style, wave, replace(bloom, enabled=False)),
    }
    out = {name: frames(binary, (track, look), target, (900,))[0] for name, look in looks.items()}
    assert not np.array_equal(out['wave+bloom'], out['wave'])
    assert not np.array_equal(out['wave+bloom'], out['bloom'])
    assert not np.array_equal(out['wave+bloom'], out['bloom+wave'])
    assert np.array_equal(out['wave+off'], out['wave'])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_full_filter_stack_renders_last_filter(binary, target):
    """全部类型同时启用时，最后一个滤镜仍参与处理。"""
    from krok_helper.subtitle_render.domain.timing import POST_FILTER_PIPELINE_ORDER, PostFilterEntry
    track, style = optical_line('bloom')
    chain = tuple(PostFilterEntry(kind) for kind in POST_FILTER_PIPELINE_ORDER)
    look = style_from_dict(style_to_dict(stacked(style, *chain)))
    assert look.post_filters == chain
    # CPU 上二十多个滤镜叠在一起，一帧就要四五秒。
    full, = frames(binary, (track, look), target, (900,), timeout_s=60)
    shorter, = frames(binary, (track, stacked(look, *chain[:-1])), target, (900,), timeout_s=60)
    assert full[..., 3].any() and not np.array_equal(full, shorter)


@pytest.mark.parametrize('dpr', [1, 1.5])
def test_stacked_filters_gpu_matches_raster(binary, dpr):
    """三个滤镜组成的链在 Skia GPU 与 Raster 上互对；含手绘跳线的独立描边遍。"""
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry
    track, style = optical_line('starburst')
    chains = {
        'optical': (PostFilterEntry('wave', strength_pct=70), PostFilterEntry('bloom', strength_pct=80),
                    PostFilterEntry('chromatic', strength_pct=60)),
        'boil': (PostFilterEntry('line_boil', strength_pct=85), PostFilterEntry('starburst', strength_pct=90)),
    }
    for name, chain in chains.items():
        look = stacked(style, *chain)
        gpu, = frames(binary, (track, look), 'gpu', (900,), dpr)
        raster, = frames(binary, (track, look), 'raster', (900,), dpr)
        covered = (gpu[..., 3] > 8) | (raster[..., 3] > 8)
        assert covered.any(), name
        delta = np.abs(premultiplied(gpu) - premultiplied(raster))[covered]
        assert delta.mean() < 3 and np.percentile(delta, 95) < 10, name


@pytest.mark.parametrize('kind', ['pixel_sort', 'fluted_glass', 'radial_blur', 'anamorphic_flare',
                                  'gradient_map', 'posterize', 'sand_diffusion', 'microlens',
                                  'grain_clumping', 'film_wear', 'photocopy_loss',
                                  'oil_paint', 'liquid_edge', 'afterimage'])
@pytest.mark.parametrize('dpr', [1, 1.5])
def test_image_filters_change_with_detail_and_replay(binary, kind, dpr):
    """检查真实画面变化、两端参数、透明区、随机回跳与 GPU/Raster 一致性。"""
    track, style = optical_line(kind) if kind == 'anamorphic_flare' else source(kind)
    outputs = {}
    for target in ('gpu', 'raster'):
        baseline, = frames(binary, (track, replace(style, post_filter_enabled=False)), target, (500,), dpr)
        low = with_post_filter(style, post_filter_param_pct=0)
        high = with_post_filter(style, post_filter_param_pct=100)
        a, = frames(binary, (track, low), target, (500,), dpr)
        b, blank, replay = frames(binary, (track, high), target, (500, 3100, 500), dpr)
        assert not np.array_equal(a, baseline) and not np.array_equal(b, baseline)
        assert not np.array_equal(a, b)
        assert not blank.any() and np.array_equal(b, replay)
        assert not b[:30].any() and not b[-30:].any()
        if kind in ('gradient_map', 'posterize'):
            for result in (a, b):
                assert np.array_equal(result[..., 3], baseline[..., 3])
            if kind == 'posterize':
                assert np.isin(a[a[..., 3] == 255, :3], [0, 255]).all()
        outputs[target] = b
    gpu, raster = outputs['gpu'], outputs['raster']
    covered = (gpu[..., 3] > 8) | (raster[..., 3] > 8)
    delta = np.abs(premultiplied(gpu) - premultiplied(raster))[covered]
    assert delta.mean() < 3 and np.percentile(delta, 95) < 10


@pytest.mark.parametrize('chain', [
    ('oil_paint',), ('liquid_edge',), ('pixel_sort',), ('radial_blur',), ('microlens',),
    ('film_wear',), ('grain_clumping',), ('oil_paint', 'afterimage', 'pixel_smear'),
])
def test_raster_filter_wipe_and_seek_match_fresh_render(binary, chain):
    """相邻扫色、动态纹理换帧、倒放与跳转都应和直接渲染同一时刻逐像素一致。"""
    from krok_helper.subtitle_render.domain.timing import default_post_filter

    track, style = source(chain[0])
    entries = tuple(replace(default_post_filter(kind), trigger='always') for kind in chain)
    src = track, replace(style, post_filters=entries)
    fresh, = frames(binary, src, times=(560,))
    start, forward, changed, backward, _, seek = frames(binary, src, times=(543, 560, 590, 560, 2300, 560))
    assert not np.array_equal(start, changed)
    for frame in (forward, backward, seek):
        assert np.array_equal(frame, fresh)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_radial_blur_reaches_all_sides_but_flare_is_horizontal(binary, target):
    track, style = optical_line('radial_blur', detail=100)
    track = replace(track, lines=[replace(track.lines[0], chars=[TimingChar('A', 200)])])
    style = replace(style, line_y_position='center')
    plain, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    radial, = frames(binary, (track, style), target)
    flare, = frames(binary, (track, with_post_filter(style, post_filter_kind='anamorphic_flare')), target)
    y, x = np.nonzero(plain[..., 3])
    for result in (radial, flare):
        rows, columns = np.nonzero(result[..., 3] > 4)
        assert columns.min() < x.min() - 2 and columns.max() > x.max() + 2
        if result is radial:
            assert rows.min() < y.min() - 2 and rows.max() > y.max() + 2
        else:
            assert rows.min() >= y.min() and rows.max() <= y.max()
            core = plain[..., 3] == 255
            assert np.array_equal(result[core], plain[core])


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_afterimage_uses_previous_wipes_in_filter_order(binary, target):
    from krok_helper.subtitle_render.domain.timing import PostFilterEntry

    track, style = source('afterimage')
    echo = PostFilterEntry('afterimage', strength_pct=100, param_pct=50)
    grain = PostFilterEntry('film_grain', strength_pct=90)
    # The 50% duration samples every 68 ms. Check a cold seek, reverse seek
    # and replay against the independently rendered input to the temporal filter.
    times = (550, 482, 414, 346)
    inputs = frames(binary, (track, stacked(style, grain)), target, times)
    expected = sum(w * premultiplied(frame) for w, frame in
                   zip((0.54, 0.25, 0.14, 0.07), inputs, strict=True))
    first, start, replay, hidden = frames(binary, (track, stacked(style, grain, echo)), target,
                                           (550, 5, 550, 3100))
    assert np.array_equal(first, replay) and not hidden.any()
    assert np.array_equal(start, frames(binary, (track, stacked(style, grain)), target, (5,))[0])
    assert np.abs(premultiplied(first) - expected).max() <= 3
    assert not np.array_equal(first, inputs[0])
    reversed_order, = frames(binary, (track, stacked(style, echo, grain)), target, (550,))
    assert not np.array_equal(first, reversed_order)


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_smear_follows_selected_direction_and_keeps_core(binary, target):
    track, style = source('pixel_smear')
    plain, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    y, x = np.where(plain[..., 3])
    for param, axis, sign in ((50, 1, 1), (75, 0, 1), (25, 0, -1), (100, 1, -1)):
        look = with_post_filter(style, post_filter_param_pct=param)
        image, = frames(binary, (track, look), target)
        assert np.all(image[..., 3] >= plain[..., 3])
        out = np.where(image[..., 3])
        origin = (y, x)
        assert (sign * out[axis]).max() > (sign * origin[axis]).max() + 3
        assert (sign * out[axis]).min() == (sign * origin[axis]).min()
        assert np.array_equal(np.unique(out[1-axis]), np.unique(origin[1-axis]))


@pytest.mark.parametrize('target', ['gpu', 'raster'])
def test_liquid_edges_respect_translucent_ink(binary, target):
    track, style = source('liquid_edge')
    fill = PaintFill(color='#80909090')
    colors = style.karaoke_colors
    style = replace(style, karaoke_colors=replace(colors, before=replace(colors.before, text=fill),
                                                 after=replace(colors.after, text=fill)))
    plain, = frames(binary, (track, replace(style, post_filter_enabled=False)), target)
    liquid, = frames(binary, (track, style), target)
    assert liquid[..., 3].max() == plain[..., 3].max() == 128
    assert (liquid[..., 3][plain[..., 3] == 0] > 0).any()
    assert np.array_equal(liquid[..., 0], liquid[..., 1])


def test_custom_gradient_colors_apply_to_global_and_line(binary):
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, PostFilterEntry
    track, style = optical_line('gradient_map')
    entry = PostFilterEntry('gradient_map', strength_pct=100,
                            gradient_colors=('#000000', '#00FF00', '#FFFFFF'))
    look = style_from_dict(style_to_dict(stacked(style, entry)))
    assert look.post_filters == (entry,)
    line = replace(track.lines[0], post_filter_override=LinePostFilterOverride(filters=(entry,)))
    for target in ('gpu', 'raster'):
        expected, = frames(binary, (track, look), target, (900,))
        actual, = frames(binary, (replace(track, lines=[line]), replace(style, post_filter_enabled=False)),
                         target, (900,))
        assert np.array_equal(expected, actual)
        opaque = actual[actual[..., 3] == 255, :3]
        # 深灰字芯映射为绿，纯白描边保留白色。
        assert np.any((opaque[:, 1] > 50) & (opaque[:, 0] == 0) & (opaque[:, 2] == 0))
        assert np.any((opaque == 255).all(axis=1))


def test_line_override_stack_matches_the_same_global_stack(binary):
    """逐行覆盖整组滤镜时，画面与全局使用同一组滤镜完全一致。"""
    from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, PostFilterEntry
    track, style = optical_line('bloom')
    chain = (PostFilterEntry('wave', strength_pct=80), PostFilterEntry('bloom', strength_pct=70))
    global_frame, = frames(binary, (track, stacked(style, *chain)), 'raster', (900,))
    line = replace(track.lines[0], post_filter_override=LinePostFilterOverride(filters=chain))
    override_frame, = frames(binary, (replace(track, lines=[line]), replace(style, post_filter_enabled=False)),
                             'raster', (900,))
    assert np.array_equal(global_frame, override_frame)
