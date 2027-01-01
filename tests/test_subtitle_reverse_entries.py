"""对照真实歌词入场与倒放退场，覆盖整行画面、唱字时钟和压缩时间窗。"""
from dataclasses import replace
from typing import get_args

import numpy as np
import pytest

from krok_helper.subtitle_render.domain.timing import SwordAnimation, VISUAL_EXIT_LABELS
from krok_helper.subtitle_render.domain.paint import PaintFill
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_line_fade import premultiplied
from test_subtitle_skia_outline_ruby import upper_ir
from test_subtitle_skia_print_filters import binary
from test_subtitle_skia_protocol import collect, sample, selection
from test_subtitle_skia_ruby_groups import configure
from test_subtitle_skia_turbulence import annotated_lyric, ruby_split
from test_subtitle_skia_print_filters import application  # noqa: F401 - pytest fixtures


# 成对时刻取相同的离散相位；最后一帧再次回拖到 100ms。
TIMES = (0, 40, 100, 160, 200, 4300, 4340, 4400, 4460, 4500, 100)


def mirror_source():
    """固定唱前唱后填色，避免把合法的逐字颜色变化算进入退场像素差异。"""
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "Wind", [(0, "wi"), (2, "nd")])
    return track, replace(style, entry_lead_ms=200, exit_fade_ms=200, scanline_enabled=False,
                          karaoke_colors=replace(style.karaoke_colors, after=style.karaoke_colors.before))


def assert_sweep(mid, full, direction="right", *, entering=True, threshold=128):
    """取锋面两侧的首尾三分之一，比较完整笔画中该帧仍可见的比例。"""
    # 将屏幕纵轴暂作横轴。入场经过起点时显字，退场经过起点时消字。
    if direction in ("up", "down"):
        mid, full = mid.swapaxes(0, 1), full.swapaxes(0, 1)
    if (direction in ("left", "up")) == entering:
        mid, full = mid[:, ::-1], full[:, ::-1]
    ink = full[..., 3] > 128
    _, xs = np.nonzero(ink)
    assert xs.size
    left, right = int(xs.min()), int(xs.max()) + 1
    third = max(1, (right - left) // 3)
    visible = mid[..., 3] > threshold
    ratios = []
    for part in (slice(left, left + third), slice(right - third, right)):
        mask = ink[:, part]
        assert mask.any()
        ratios.append(visible[:, part][mask].mean())
    assert ratios[0] > ratios[1] + .30, ratios


def assert_transition_frames(frames, kind):
    """核对有独立入场和退场动作的特效，其余逐帧核对入退场镜像。"""
    assert not frames[0].any() and not frames[9].any()
    assert frames[2][..., 3].any() and np.any(frames[2] != frames[4])
    assert np.array_equal(frames[2], frames[-1])
    if kind in ("wind_dissolve", "burn_erosion"):
        assert_sweep(frames[2], frames[4])
    elif kind in ("mirror_flip", "eclipse"):
        assert_sweep(frames[2], frames[4])
        assert_sweep(frames[7], frames[5], entering=False)
        assert np.array_equal(frames[4], frames[5])
    elif kind in ("water_refraction", "long_exposure", "film_burn", "ink_bleed", "paper_tear", "neon_tube",
                  "iridescent_dust"):
        assert not np.array_equal(frames[2], frames[7])
        assert np.array_equal(frames[4], frames[5])
    elif kind == "bell_echo":
        # 两端都是光环向外扩散。相同文字透明度下，早期的光环比晚期靠近行中央。
        assert not np.array_equal(frames[1], frames[8])
        assert np.array_equal(frames[4], frames[5])
    elif kind == "dimension_slash":
        # 同样的碎片位置，入场刚刚挥刀，退场时刀光已经熄灭。
        assert frames[1][..., 3].sum() > frames[8][..., 3].sum()
        assert np.array_equal(frames[4], frames[5])
    else:
        for index in range(1, 5):
            assert np.array_equal(frames[index], frames[9 - index]), index


def directional_scenes():
    """同一句带注音的歌词用两个不同轴出入场，覆盖四个方向及两个独立配置字段。"""
    track, base = mirror_source()
    for kind, prefix in (("wind_dissolve", "wind"), ("burn_erosion", "burn")):
        for entry, exit_ in (("left", "down"), ("right", "up"), ("down", "left"), ("up", "right")):
            directions = {f"{prefix}_entry_direction": entry, f"{prefix}_exit_direction": exit_}
            yield track, replace(base, entry_anim=kind, exit_anim=kind, **directions), entry, exit_


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_skia_four_sweep_directions(binary, target):
    """真实 sidecar 的 GPU 和 CPU 合成应处理相同的方向，并保证回拖得到相同画面。"""
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for gen, (track, style, entry, exit_) in enumerate(directional_scenes(), 1):
            configure(process, upper_ir(binary, (track, style), 1))
            mid_in, full_in, full_out, mid_out, replay = collect(process, (100, 200, 4300, 4400, 100), generation=gen)[0]
            assert_sweep(mid_in, full_in, entry)
            assert_sweep(mid_out, full_out, exit_, entering=False)
            assert np.array_equal(mid_in, replay)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_skia_entry_directions_and_mirrored_shapes(binary, target):
    """两个真实 Skia 后端按同一时间序列出帧，项目可同时指定入场和退场。"""
    track, base = mirror_source()
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, kind in enumerate(VISUAL_EXIT_LABELS, 1):
            style = replace(base, entry_anim=kind, exit_anim=kind, wind_exit_direction="up")
            scene = upper_ir(binary, (track, style), 1)
            line = scene["skia_layout"]["lines"][0]
            expected = {"kind": kind, "duration_ms": 200}
            assert line["visual_entry"] == expected
            if kind == "wind_dissolve":
                expected["direction"] = "up"
            assert line["visual_exit"] == expected
            configure(process, scene)
            frames, _ = collect(process, TIMES, generation=generation)
            assert_transition_frames(frames, kind)


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("kind", (
    "lens_focus", "long_exposure", "backlight", "prism_dispersion", "film_burn", "eclipse",
))
def test_light_transitions_preserve_singing_and_use_the_lyric_shape(binary, target, kind):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, font_size_px=72, entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, replace(style, entry_anim=kind, exit_anim=kind)), 1))
        frames, _ = collect(process, (50, 125, 250, 1500, 3900, 4200, 4310, 4380, 4455, 4310))
        configure(process, upper_ir(binary, (track, replace(style, entry_anim="none", exit_anim="none")), 1))
        plain, _ = collect(process, (250, 1500, 3900), generation=2)

    for original, actual in zip(plain, frames[2:5], strict=True):
        assert np.array_equal(actual, original)
    first, mid, full, _, sung, half, late, dim, last, replay = frames
    assert np.array_equal(late, replay)
    y, x = np.nonzero(full[..., 3] > 128)
    if kind == "lens_focus":
        # 光斑超出字面，随后轮廓收紧、笔画重新变实。
        assert np.ptp(np.nonzero(first[..., 3] > 32)[0]) > np.ptp(y) + 8
        assert (first[..., 3] > 200).sum() < (mid[..., 3] > 200).sum() < (full[..., 3] > 200).sum()
    elif kind == "long_exposure":
        assert_sweep(mid, full)
        # 最后只剩越过行尾的细长光轨。
        _, tail = np.nonzero(last[..., 3] > 32)
        assert tail.max() > x.max() + 10 and np.ptp(tail) > .3 * np.ptp(x)
    elif kind == "backlight":
        assert late[..., 3].sum() > 1.5 * sung[..., 3].sum()
        assert (late.min(axis=2) > 200).sum() > (sung[..., 3] > 128).sum() * .6
        assert last[..., 3].max() < dim[..., 3].max()
    elif kind == "prism_dispersion":
        # 彩色分身沿对角线分开，原字面两端出现不同的主色。
        left = late[:, :x.min(), :3][late[:, :x.min(), 3] > 64]
        right = late[:, x.max()+1:, :3][late[:, x.max()+1:, 3] > 64]
        assert left.size and right.size
        assert left[:, 2].mean() > left[:, 1].mean()
        assert right[:, 0].mean() > right[:, 2].mean()
    elif kind == "film_burn":
        # 漏光照亮字间空隙，灼斑向内扩张，在原本不透明的笔画中烧出空洞。
        gaps = (full[..., 3] == 0) & (mid[..., 3] > 128)
        assert gaps[y.min():y.max(), x.min():x.max()].any()
        mask = sung[..., 3] > 200
        assert (dim[..., 3][mask] < 32).sum() > (half[..., 3][mask] < 32).sum() + .2 * mask.sum()
    else:
        # 最后的一点星芒靠近行尾，前面的字已被遮住。
        _, star = np.nonzero(last.min(axis=2) > 205)
        assert star.size and star.mean() > x.max() - 12
        assert not last[:, :int(x.mean()), 3].any()


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("kind", ("ink_bleed", "paper_tear", "neon_tube"))
def test_paper_and_neon_preserve_singing_and_have_distinct_exits(binary, target, kind):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, font_size_px=72, entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    times = (25, 50, 75, 125, 185, 250, 1500, 3900, 4110, 4182, 4200, 4260, 4350, 4380, 4440)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, replace(style, entry_anim=kind, exit_anim=kind)), 1))
        frames, _ = collect(process, (*times, 4182))
        configure(process, upper_ir(binary, (track, replace(style, entry_anim="none", exit_anim="none")), 1))
        plain, _ = collect(process, (250, 1500, 3900), generation=2)

    at = dict(zip(times, frames[:-1], strict=True))
    assert np.array_equal(at[4182], frames[-1])
    for t, original in zip((250, 1500, 3900), plain, strict=True):
        assert np.array_equal(at[t], original)
    alpha = {t: frame[..., 3] for t, frame in at.items()}
    if kind == "ink_bleed":
        # 墨迹逐渐填满，退场时向笔画外渗开，颜色变淡。
        assert 0 < alpha[75].sum() < alpha[125].sum() < alpha[185].sum()
        gaps = alpha[3900] == 0
        assert (alpha[4260][gaps] > 30).sum() > (alpha[4110][gaps] > 30).sum() > 0
        assert alpha[3900].max() > alpha[4260].max() > alpha[4380].max() > 0
    elif kind == "paper_tear":
        # 毛边从行首揭开，卷边从行尾退回，有一条亮色的纸背。
        assert_sweep(at[125], at[250])
        assert_sweep(at[4200], at[3900])
        edge = alpha[125] > 128
        assert np.unique(edge[edge.any(axis=1), ::-1].argmax(axis=1)).size > 4
        assert (at[4200].min(axis=2) > 210).sum() > (at[3900].min(axis=2) > 210).sum() + 30
    else:
        # 入场分区交替点亮，退场只剩部分字符在两个独立的时间窗内复亮。
        ink = alpha[250] > 200
        assert ((alpha[25][ink] > 200) & (alpha[50][ink] < 40)).mean() > .15
        assert ((alpha[25][ink] < 40) & (alpha[50][ink] > 200)).mean() > .15
        assert (alpha[185][ink] > 200).mean() > .95
        dim = max(alpha[t].sum() for t in (4110, 4260, 4440))
        for flash in (4182, 4350):
            assert alpha[flash].sum() > 3 * dim
            assert .25 < (alpha[flash][ink] < 40).mean() < .7


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("kind", ("film_burn", "eclipse"))
@pytest.mark.parametrize("vertical", (False, True))
def test_light_edges_ignore_glow_padding(binary, target, kind, vertical):
    # 光晕强度为零，只改变模糊所需的透明余量，亮边不应随之平移或变高。
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHH", [] if vertical else [(0, "hi")])
    style = replace(style, entry_anim=kind, exit_anim=kind, font_size_px=60, entry_lead_ms=250,
                    exit_fade_ms=600, vertical=vertical, viewport_offset_x=-180 if vertical else 0,
                    scanline_enabled=False, decoration_kind="glow", decoration_kind_before="glow",
                    glow_strength=0.)
    samples = []
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, radius in enumerate((2, 14), 1):
            glow = replace(style, glow_before_radius_px=radius, glow_after_radius_px=radius, glow_radius_px=radius)
            configure(process, upper_ir(binary, (track, glow), 1))
            frames, _ = collect(process, (50, 125, 250, 4200, 4310, 4380, 4455), generation=generation)
            samples.append(np.stack(frames)[..., 3].astype(int))
    assert np.abs(samples[0] - samples[1]).mean() < .02
    axis = 1 if vertical else 0
    ink = np.nonzero(samples[1][2] > 64)[axis]
    light = np.nonzero(samples[1].max(axis=0) > 64)[axis]
    assert np.ptp(light) <= np.ptp(ink) * 1.12 + 2


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("kind", ("water_mist", "stardust"))
def test_mist_and_stardust_sweep_then_linger(binary, target, kind):
    """两端都保留行首先显、行尾先散的顺序，扫过后仍有雾或离开笔画的星点。"""
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHH", [])
    style = replace(style, font_size_px=56, entry_anim=kind, exit_anim=kind,
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    times = (100, 200, 250, 3900, 4020, 4260, 4390, 4260)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for gen, direction in enumerate(("right", "left", "down"), 1):
            vertical = direction == "down"
            layout = replace(style, right_to_left=direction == "left", vertical=vertical,
                             viewport_offset_x=-180 if vertical else 0)
            configure(process, upper_ir(binary, (track, layout), 1))
            frames, _ = collect(process, times, generation=gen)
            forming, opening, full, sung, closing, tail, dim, replay = frames
            assert np.array_equal(tail, replay)
            # 只比较完全显出的笔画，蓝白光雾可能比半透明阈值更亮。
            assert_sweep(opening, full, direction, threshold=240)
            assert_sweep(closing, sung, direction, threshold=240)
            ink = sung[..., 3] > 128
            alpha = tail[..., 3]
            assert (alpha[~ink] > 40).sum() > 20
            assert 0 < dim[..., 3].sum() < alpha.sum()
            assert np.array_equal(forming[..., 3], alpha)
            if kind == "water_mist":
                assert (alpha > 40).sum() > ink.sum()
                assert np.all(tail[alpha > 40, 2] > tail[alpha > 40, 0])
            else:
                assert 0 < (alpha > 128).sum() < ink.sum() * .3


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("direction", ("right", "left", "down"))
def test_iridescent_dust_sweep_cloud_and_last_stars(binary, target, direction):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHH", [(0, "hi")])
    vertical = direction == "down"
    style = replace(style, font_size_px=56, entry_anim="iridescent_dust", exit_anim="iridescent_dust",
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False, vertical=vertical,
                    viewport_offset_x=-180 if vertical else 0, right_to_left=direction == "left")
    times = (0, 25, 100, 200, 250, 1500, 3900, 4020, 4260, 4380, 4440, 4500, 4260)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times)
        plain = replace(style, entry_anim="none", exit_anim="none")
        configure(process, upper_ir(binary, (track, plain), 1))
        originals, _ = collect(process, (250, 1500, 3900), generation=2)
    at = dict(zip(times[:-1], frames[:-1], strict=True))
    assert np.array_equal(at[4260], frames[-1])
    assert not at[0].any() and not at[4500].any()
    for t, original in zip((250, 1500, 3900), originals, strict=True):
        assert np.array_equal(at[t], original)
    # 发光区域也能达到不透明，用仍保持原色的笔画判断方向。
    for mid, full in ((200, 250), (4020, 3900)):
        kept = np.all(at[mid] == at[full], axis=2)
        assert_sweep(at[mid] * kept[..., None], at[full], direction)
    cloud = at[4260]
    assert cloud[..., 3].sum() > at[100][..., 3].sum()
    assert cloud[..., 3].sum() > at[4380][..., 3].sum() > at[4440][..., 3].sum() > 0
    # 仅剩星芒时，唱前和唱后的星芒位置、轮廓和透明度相同。
    assert np.array_equal(at[25][..., 3], at[4440][..., 3])
    # 光云有白芯，笔画外能同时看到青色和粉紫色。
    assert (cloud.min(axis=2) > 225).sum() > 20
    halo = cloud[(at[3900][..., 3] == 0) & (cloud[..., 3] > 40)]
    r, g, b, _ = halo.astype(int).T
    assert ((g > r + 25) & (b > r + 25)).sum() > 10
    assert ((r > g + 25) & (b > g + 25)).sum() > 10


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("vertical", (False, True))
@pytest.mark.parametrize("kind", ("feather_burst", "petal_burst"))
def test_glyph_burst_opens_from_the_middle_then_drifts_beyond_the_ink(binary, target, vertical, kind):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHH", [(2, "hi")])
    # 唱前唱后用不同的纯色，避免把渐变画笔边缘的取整差异算作粒子的位移。
    sung_fill = replace(style.karaoke_colors.after, text=PaintFill(color="#FFFF8877"))
    style = replace(style, font_size_px=50, ruby_font_size_px=20, ruby_gap_px=4, vertical=vertical,
                    karaoke_colors=replace(style.karaoke_colors, after=sung_fill),
                    viewport_offset_x=-180 if vertical else 0, scanline_enabled=False,
                    entry_anim=kind, exit_anim=kind, entry_lead_ms=250, exit_fade_ms=600)
    # 羽毛先亮再散。对齐两端时长不同的相同进度，检查笔画剥离和远处飘散两个阶段。
    close_ms, open_ms = (175, 4080) if kind == "feather_burst" else (200, 4020)
    times = (0, 100, close_ms, 250, 1500, 3900, open_ms, 4260, 4400, 4500, 4260)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times)
        plain = replace(style, entry_anim="none", exit_anim="none")
        configure(process, upper_ir(binary, (track, plain), 1))
        original, _ = collect(process, (250, 1500, 3900), generation=2)
    empty, forming, closing, full, singing, sung, opening, flying, dim, off, replay = frames
    assert not empty.any() and not off.any()
    for actual, expected in zip((full, singing, sung), original, strict=True):
        assert np.array_equal(actual, expected)
    assert np.array_equal(flying, replay)
    for a, b in ((forming, flying), (closing, opening)):
        assert np.array_equal(a[..., 3], b[..., 3])
        assert not np.array_equal(a, b)

    # 先从中间剥开，两头仍是原笔画。散开后字面两侧都有粒子，末尾渐暗。
    ink = sung[..., 3] > 128
    along, across = (0, 1) if vertical else (1, 0)
    positions = np.nonzero(ink)[along]
    u = (positions - positions.min()) / np.ptp(positions)
    # 用字形的覆盖率测量剥离范围，避免半透明边缘 RGB 预乘取整的影响。
    retained = sung[..., 3][ink] == opening[..., 3][ink]
    assert retained[(u < .15) | (u > .85)].mean() > .80
    assert retained[(u > .4) & (u < .6)].mean() < .15
    original_span = np.nonzero(ink)[across]
    flight = np.nonzero(flying[..., 3] > 48)[across]
    assert flight.min() < original_span.min() - 5 and flight.max() > original_span.max() + 5
    assert 0 < dim[..., 3].sum() < flying[..., 3].sum()
    if kind == "petal_burst":
        # 唱前和唱后都应有粉色的花瓣。花瓣和羽毛不能共用同一套着色。
        for frame in (forming, flying):
            r, g, b, a = frame.astype(int).transpose(2, 0, 1)
            assert ((r > g + 25) & (b > g + 10) & (a > 80)).sum() > 30


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("color", ("#FFFFFFFF", "#FF304A70"))
@pytest.mark.parametrize("kind", (
    "feather_burst", "paper_crane", "glass_chime", "gold_leaf", "firefly_dance", "light_threads", "senko_hanabi",
))
def test_morph_lighting_reverses_without_washing_out_the_line(binary, target, color, kind):
    track, style = mirror_source()
    fills = replace(style.karaoke_colors.before, text=PaintFill(color=color))
    style = replace(style, karaoke_colors=replace(style.karaoke_colors, before=fills, after=fills),
                    entry_anim=kind, exit_anim=kind,
                    entry_lead_ms=250, exit_fade_ms=600)
    # 250 ms 入场和 600 ms 退场按同一进度取样，覆盖旧的整行闪白点（12%）及其前后。
    phases = (0, 6, 12, 16, 22, 60)
    times = [250 - p * 250 // 100 for p in phases] + [3900 + p * 600 // 100 for p in phases]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times)
    for arrival, leaving in zip(frames[:len(phases)], frames[len(phases):], strict=True):
        assert np.array_equal(arrival, leaving)
    still, early, opening, warm, breaking, flying = frames[:len(phases)]
    ink = still[..., 3] > 240
    empty = still[..., 3] == 0
    assert ink.any() and flying[..., 3][ink].mean() < 100
    # 笔画外的覆盖量相对完整字面归一化，白字也能检出整行光晕。
    halo = [f[..., 3][empty].sum() / still[..., 3].sum() for f in (early, opening, warm, breaking)]
    delta = opening[ink].astype(int) - still[ink]
    if kind == "feather_burst":
        assert (opening[ink, 3] > 235).all()
        assert 0 < halo[0] < halo[1] < halo[2] < .35 and halo[3] < halo[2]
        if color != "#FFFFFFFF":
            assert 20 < delta[:, :3].mean() < 70
    elif kind == "senko_hanabi":
        # 点火时先染上暖色，蓝通道不会跟着红通道一起冲到白色。
        red, green, blue = delta[:, :3].mean(axis=0)
        assert red > green > blue and red - blue > 50
        assert 0 < halo[0] < halo[1] < halo[2] < .30
    else:
        # 局部已开始折叠、反光或发亮，同时多数笔画仍保持原样。
        unchanged = (np.abs(delta) <= 3).all(axis=1).mean()
        assert .5 < unchanged < .95
        assert max(halo[:2]) < .08


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("vertical", (False, True))
@pytest.mark.parametrize("kind", (
    "butterfly_flight", "dandelion_drift", "bubble_pop",
    "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
))
def test_glyph_morph_follows_ink_and_retraces_its_motion(binary, target, vertical, kind):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHH", [(2, "hi")])
    sung = replace(style.karaoke_colors.after, text=PaintFill(color="#FFFF8877"))
    style = replace(style, font_size_px=50, ruby_font_size_px=20, ruby_gap_px=4, vertical=vertical,
                    viewport_offset_x=-180 if vertical else 0, scanline_enabled=False,
                    karaoke_colors=replace(style.karaoke_colors, after=sung),
                    entry_anim=kind, exit_anim=kind, entry_lead_ms=250, exit_fade_ms=600)
    # 两端用不同的时长，在 26%、60%、80% 的消散进度比较轨迹。最后回拖并检查重放。
    times = (0, 50, 100, 185, 250, 1500, 3900, 4056, 4260, 4380, 4440, 4500, 4260)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times)
        configure(process, upper_ir(binary, (track, replace(style, entry_anim="none", exit_anim="none")), 1))
        still, _ = collect(process, times[4:7], generation=2)
    assert not frames[0].any() and not frames[11].any()
    assert all(np.array_equal(a, b) for a, b in zip(frames[4:7], still, strict=True))
    assert np.array_equal(frames[8], frames[-1])
    for a, b in zip(frames[1:4], frames[9:6:-1], strict=True):
        assert np.array_equal(a[..., 3], b[..., 3])
        assert not np.array_equal(a, b)
    r, g, b, a = frames[8].astype(int).transpose(2, 0, 1)
    assert 0 < frames[10][..., 3].sum() < a.sum()
    y, x = np.nonzero(a > 40)
    sy, sx = np.nonzero(still[2][..., 3] > 128)
    if kind == "butterfly_flight":
        assert ((b > r + 30) & (a > 90)).sum() > 100
        assert y.mean() < sy.mean() - 10
    elif kind == "dandelion_drift":
        assert x.mean() > sx.mean() + 10 and y.mean() < sy.mean() - 10
        assert ((r > b + 50) & (g > b + 10) & (a > 90)).sum() > 25
    elif kind == "bubble_pop":
        # 泡膜同时出现冷暖色，并保留半透明内壁。破裂后大部分实色高光消失。
        assert ((b > r + 30) & (a > 90)).sum() > 50
        assert ((r > b + 50) & (g > b + 10) & (a > 90)).sum() > 50
        assert ((a > 12) & (a < 156)).sum() > (a > 180).sum() > 100
        assert (frames[10][..., 3] > 180).sum() < (a > 180).sum() / 3
        assert y.mean() < sy.mean() - 10
    elif kind == "firefly_dance":
        assert ((g > r + 16) & (g > b + 20) & (a > 40)).sum() > 60
        assert ((a > 10) & (a < 150)).sum() > (a > 185).sum()
        assert y.mean() < sy.mean() - 10
    elif kind == "paper_crane":
        # 白纸和朱红折背同时存在，纸鹤在笔画上方展开。
        assert ((r > 180) & (g > 180) & (b > 155) & (a > 158)).sum() > 50
        assert ((r > g + 38) & (b < g + 20) & (a > 90)).sum() > 40
        assert y.min() < sy.min() - 8
    elif kind == "gold_leaf":
        assert ((r > b + 50) & (g > b + 10) & (a > 90)).sum() > 120
        assert y.max() > sy.max() + 10
    elif kind == "light_threads":
        assert ((b > r + 30) & (a > 90)).sum() > 100
        assert ((a > 10) & (a < 150)).sum() > (a > 185).sum()
        # 光丝从行首沿书写方向抽出，竖排时转向纵轴。
        assert (y.mean() - sy.mean() if vertical else x.mean() - sx.mean()) > 18


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_japanese_transitions_preserve_readings_and_live_wipe(binary, target):
    """逐字相隔 110 ms，入场不能占用唱字时间，回看也应复现相同的注音和走字颜色。"""
    from skia_cute_fixture import cute_lyric_sample

    track, base = cute_lyric_sample(True)
    style = replace(base, font_size_px=72, ruby_font_size_px=26, stroke_width_px=2, ruby_stroke_width_px=1,
                    scanline_enabled=False, karaoke_anim="none", sing_fx="none", post_filter_enabled=False,
                    post_filters=(), entry_anim="none", exit_anim="none", entry_lead_ms=400, exit_fade_ms=600)
    kinds = (
        "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
        "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
        *get_args(SwordAnimation),
    )
    held = (400, 750, 1100, 1400)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        plain, _ = collect(process, held)
        assert not np.array_equal(plain[0], plain[1]) and not np.array_equal(plain[1], plain[-1])
        transitions = []
        for generation, kind in enumerate(kinds, 2):
            animated = replace(style, entry_anim=kind, exit_anim=kind)
            configure(process, upper_ir(binary, (track, animated), 1))
            frames, _ = collect(process, (200, *held, 1700, 200), generation=generation)
            for actual, expected in zip(frames[1:5], plain, strict=True):
                assert np.array_equal(actual, expected), kind
            entry, exit_ = frames[0], frames[-2]
            assert np.array_equal(entry, frames[-1]), kind
            assert entry.any() and not np.array_equal(entry, plain[0]), kind
            assert exit_.any() and not np.array_equal(exit_, plain[-1]), kind
            assert all(not np.array_equal(entry, other) for other in transitions), kind
            if kind == "split_flap":
                # 借用邻字时只有字面换位，翻叶的暗面不能跟着跑到整行左侧。
                x = np.nonzero(plain[0][..., 3])[1]
                margin = style.font_size_px // 3
                for frame in (entry, exit_):
                    cols = np.nonzero(frame[..., 3])[1]
                    assert cols.min() >= x.min() - margin and cols.max() <= x.max() + margin
            transitions.append(entry)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_glyph_morph_can_mix_arrivals_and_departures(binary, target):
    track, style = mirror_source()
    choices = ("butterfly_flight", "bubble_pop", "dandelion_drift", "feather_burst", "petal_burst",
               "firefly_dance", "paper_crane", "gold_leaf", "light_threads", "glass_chime", "senko_hanabi",
               "chime_sway", "moonbeam", "split_flap", "sumi_flow")
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        previous = None
        for gen, entering in enumerate((*choices, choices[0]), 1):
            leaving = choices[gen % len(choices)]
            scene = replace(style, entry_anim=entering, exit_anim=leaving)
            configure(process, upper_ir(binary, (track, scene), 1))
            arrival, departure = collect(process, (80, 4420), generation=gen)[0]
            if previous is not None:
                assert np.array_equal(previous, arrival)
            assert departure.any() and not np.array_equal(arrival, departure)
            previous = departure


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_water_settles_then_a_ring_clears_the_middle_first(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, entry_anim="water_refraction", exit_anim="water_refraction", font_size_px=72,
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    times = (100, 200, 250, 3900, 4200, 4380, 4200)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        rough, calm, full, sung, wave, tail, replay = collect(process, times)[0]

    def height(frame):
        return np.ptp(np.nonzero(frame[..., 3] > 64)[0])

    # 等高笔画先上下起伏，开唱时复原。退场水波同时向左右两端推进。
    assert height(rough) > height(calm) + 10
    assert height(calm) > height(full)
    assert np.array_equal(wave, replay)
    ys, xs = np.nonzero(sung[..., 3] > 128)
    cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    # 检查波环内部的圆盘，字面上下仍可见沿圆弧扩散的余光。
    y, x = np.nonzero(wave[..., 3])
    assert np.hypot(x - cx, y - cy).min() > .12 * np.ptp(xs)
    distance = (np.arange(wave.shape[1]) - cx) / np.ptp(xs)
    for sign in (-1, 1):
        assert wave[:, sign * distance > .35, 3].max() > 200
    assert height(wave) > height(sung)
    assert 0 < tail[..., 3].sum() < wave[..., 3].sum()


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_mirrors_follow_reading_order_and_leave_a_narrow_reflection(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, entry_anim="mirror_flip", exit_anim="mirror_flip", font_size_px=72,
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for gen, rtl in enumerate((False, True), 1):
            configure(process, upper_ir(binary, (track, replace(style, right_to_left=rtl)), 1))
            opening, full, closing, edge, off = collect(process, (125, 250, 4200, 4465, 4500), generation=gen)[0]
            direction = "left" if rtl else "right"
            assert_sweep(opening, full, direction)
            assert_sweep(closing, full, direction, entering=False)
            y, x = np.nonzero(edge[..., 3] > 128)
            assert np.ptp(x) <= 4 and np.ptp(y) > 30
            assert (x.mean() < full.shape[1] / 2) == rtl
            assert not off.any()


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_space_fold_closes_from_reading_end_to_one_edge(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, entry_anim="space_fold", exit_anim="space_fold", font_size_px=72,
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for generation, rtl in enumerate((False, True), 1):
            configure(process, upper_ir(binary, (track, replace(style, right_to_left=rtl)), 1))
            frames, _ = collect(process, (25, 250, 3900, 4140, 4200, 4380, 4440), generation=generation)
            # 等高的 H 在折脊处会抬高。行尾先折，行首仍然平整。
            y, x = np.nonzero(frames[3][..., 3] > 70)
            third = np.ptp(x) / 3
            left = np.ptp(y[x < x.min() + third])
            right = np.ptp(y[x > x.max() - third])
            assert (left - right if rtl else right - left) > 3
            widths = [np.ptp(np.nonzero(f[..., 3] > 70)[1]) for f in frames[2:]]
            assert all(a > b for a, b in zip(widths, widths[1:]))
            # 出入场都经过行中心的细竖边。
            _, full = np.nonzero(frames[1][..., 3] > 70)
            for frame in (frames[0], frames[-1]):
                y, x = np.nonzero(frame[..., 3] > 70)
                assert np.ptp(x) <= 3 and np.ptp(y) > 30
                assert abs(x.mean() - (full.min() + full.max()) / 2) < 2
            if not rtl:
                mid = frames[3]
        # Utopia 改用全画布截图，透明余量不应让唱完的笔画在折面上变形。
        configure(process, upper_ir(binary, (track, replace(style, karaoke_anim="utopia")), 1))
        folded = collect(process, (4140,), generation=3)[0][0]
        assert np.abs(mid[..., 3].astype(int) - folded[..., 3]).mean() < .1


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_black_hole_bends_inner_strokes_and_collapses_to_line_center(binary, target):
    # 等高字形的中轴原本水平，可直接测量内外侧笔画的弯曲程度。
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, entry_anim="black_hole", exit_anim="black_hole", font_size_px=72,
                    entry_lead_ms=250, exit_fade_ms=600, scanline_enabled=False)
    times = (0, 50, 125, 250, 1500, 3900, 4050, 4200, 4380, 4440, 4500, 4050)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times)
        plain = replace(style, entry_anim="none", exit_anim="none")
        configure(process, upper_ir(binary, (track, plain), 1))
        steady, _ = collect(process, (250, 1500, 3900), generation=2)

    assert not frames[0].any() and not frames[10].any()
    assert np.array_equal(frames[6], frames[-1])
    for original, actual in zip(steady, frames[3:6], strict=True):
        assert np.array_equal(original, actual)

    def ink(frame):
        return np.nonzero(frame[..., 3] > 70)

    fy, fx = ink(frames[5])
    cx, cy = (fx.min() + fx.max()) / 2, (fy.min() + fy.max()) / 2
    y, x = ink(frames[6])
    # 两侧向相反方向旋入，靠近中心的偏移大于远端，排除整行刚性旋转。
    for side in (-1, 1):
        u = side * (x - cx) / np.ptp(fx)
        inner = y[(u > .10) & (u < .20)]
        outer = y[u > .37]
        assert side * (inner.mean() - cy) > abs(outer.mean() - cy) + 5

    radii = []
    for frame in frames[5:10]:
        y, x = ink(frame)
        radii.append(np.hypot(x - cx, y - cy).max())
    assert all(a > b for a, b in zip(radii, radii[1:]))
    assert radii[-1] < .05 * np.ptp(fx)
    assert np.array_equal(frames[1][..., 3], frames[8][..., 3])
    assert np.array_equal(frames[2][..., 3], frames[7][..., 3])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_iai_cuts_through_main_ink_and_carries_readings_with_top_half(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHH", [(0, "hi"), (2, "hi")])
    style = replace(style, font_size_px=70, ruby_font_size_px=26, ruby_gap_px=3,
                    exit_anim="iai_slash", exit_fade_ms=100, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, (4400, 4420, 4464, 4500, 4420))
    full, flash, split, end, replay = frames
    assert not end.any() and np.array_equal(flash, replay)

    # 单道刀光横贯正文，不能因上方有注音而抬高切线。
    gap = ruby_split(full)
    ys, xs = np.nonzero(full[gap:, :, 3] > 128)
    middle = gap + (ys.min() + ys.max()) // 2
    r, _, b, a = flash.astype(int).transpose(2, 0, 1)
    y, x = np.nonzero((b > 170) & (b > r + 25) & (a > 100))
    assert x.min() < xs.min() and x.max() > xs.max()
    assert np.max(np.abs(y - middle)) < 6
    # 额外经过一层字幕图像时半透明边缘会取整一次，注音轮廓仍须完全相同。
    assert np.array_equal(full[:gap, :, 3], flash[:gap, :, 3])
    np.testing.assert_allclose(np.rint(premultiplied(full[:gap])), np.rint(premultiplied(flash[:gap])), atol=1)
    assert full[middle, :, 3].max() > 128 and split[middle, :, 3].max() < 20

    def shift(rows):
        return (np.nonzero(split[rows, :, 3] > 128)[1].mean()
                - np.nonzero(full[rows, :, 3] > 128)[1].mean())

    top = shift(slice(gap, middle))
    assert top > 5 and shift(slice(middle, None)) < -5
    assert abs(shift(slice(None, gap)) - top) < 3


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_twin_blades_strike_together_at_25_degrees(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHHH", [])
    style = replace(style, font_size_px=56, exit_anim="twin_blades", exit_fade_ms=500, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, (4000, 4040, 4150, 4400))
    full, start, crossed, split = frames
    ys, xs = np.nonzero(full[..., 3] > 128)
    cx, cy = round((xs.min() + xs.max()) / 2), round((ys.min() + ys.max()) / 2)
    distance = 3 * style.font_size_px // 2

    # 在字面上下各取一条横线，测量刀痕中心与书写轴的夹角，并验证两道刀光交叉换边。
    def check_pair(frame, dy):
        row = frame[cy + dy].astype(int)
        lit = np.flatnonzero(row[:, 3] > 128)
        for side in (-1, 1):
            cols = lit[(lit - cx) * side > 0]
            assert cols.size
            angle = np.degrees(np.arctan2(abs(dy), abs(np.median(cols) - cx)))
            assert angle == pytest.approx(25, abs=1)
            blue_minus_red = (row[cols, 2] - row[cols, 0]).mean()
            assert blue_minus_red > 40 if side * dy > 0 else blue_minus_red < -40

    check_pair(start, -distance)
    assert not start[cy + distance, :, 3].any()
    check_pair(crossed, -distance)
    check_pair(crossed, distance)
    # 余光熄灭后，中心留空，四块笔画分别移到原字面四边以外。
    y, x = np.nonzero(split[..., 3] > 65)
    assert np.hypot(x - cx, y - cy).min() > style.font_size_px / 3
    assert x.min() < xs.min() and x.max() > xs.max()
    assert y.min() < ys.min() and y.max() > ys.max()


@pytest.mark.parametrize("target", ("raster", "gpu"))
@pytest.mark.parametrize("vertical", (False, True), ids=("rtl", "vertical"))
def test_sword_motion_in_short_windows_and_nondefault_layouts(binary, target, vertical):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHH", [(0, "hi")])
    style = replace(style, font_size_px=56, scanline_enabled=False, exit_fade_ms=100,
                    vertical=vertical, right_to_left=not vertical, viewport_offset_x=-180 if vertical else 0)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, replace(style, exit_anim="none")), 1))
        plain, _ = collect(process, (1500, 4400))
        for generation, kind in enumerate(get_args(SwordAnimation), 2):
            configure(process, upper_ir(binary, (track, replace(style, exit_anim=kind)), 1))
            frames, _ = collect(process, (1500, 4400, 4430, 4455, 4500, 4430), generation=generation)
            singing, full, first, second, empty, replay = frames
            assert np.array_equal(plain[0], singing) and np.array_equal(plain[1], full), kind
            assert not empty.any() and np.array_equal(first, replay), kind
            assert first.any() and second.any() and not np.array_equal(first, second), kind
            if kind in ("crescent_slash", "ink_slash", "piercing_arrow", "sword_rain"):
                # 先经过阅读起点，尚未扫到的笔画应当保留原色。
                remaining = np.all(first == full, axis=2)
                assert_sweep(first * remaining[..., None], full, "down" if vertical else "left", entering=False)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_dimension_slash_crosses_lyric_then_separates_real_strokes(binary, target):
    track, base = mirror_source()
    style = replace(base, entry_anim="dimension_slash", exit_anim="dimension_slash")
    times = (0, 100, 200, 1500, 4300, 4368, 4450, 4500, 4368)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, base), 1))
        plain, _ = collect(process, times)
        configure(process, upper_ir(binary, (track, style), 1))
        frames, _ = collect(process, times, generation=2)

    # 首字开唱前合拢，唱字和注音照常绘制，回拖同一毫秒时刀痕不变。
    for i in (2, 3, 4):
        assert np.array_equal(frames[i], plain[i])
    assert not frames[0].any() and not frames[7].any()
    assert np.array_equal(frames[5], frames[8])

    # 在字面上方、下方分别横切，单道斜线无法产生多段独立亮芯。
    full = frames[4][..., 3]
    rows = np.nonzero(full > 128)[0]
    for frame in (frames[1], frames[5]):
        for y in (rows.min() - 10, rows.max() + 10):
            lit = frame[y, :, 3] > 60
            assert np.count_nonzero(lit[1:] & ~lit[:-1]) >= 3

    # 余光熄灭后，部分原笔画已经离开原位，透明区内也有滑出的真实碎片。
    split = frames[6][..., 3]
    assert ((full > 180) & (split < 20)).sum() > 100
    assert ((full < 10) & (split > 90)).sum() > 100


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_scramble_uses_caption_paints_and_an_independent_change_clock(binary, target):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "mmmm", [(0, "ab"), (3, "cd")])
    line, = track.lines
    chars = [replace(c, start_ms=1000 + 300 * i) for i, c in enumerate(line.chars)]
    track = replace(track, lines=[replace(line, chars=chars, end_ms=2200)], rubies=[
        replace(r, pos_start_ms=chars[i].start_ms, pos_end_ms=chars[i].start_ms + 300)
        for r, i in zip(track.rubies, (0, 3), strict=True)])
    paint = replace(style.karaoke_colors.before, text=PaintFill(color="#FF503ED6"),
                    stroke=PaintFill(color="#FFEDBB33"), stroke2=PaintFill(color="#FF126687"))
    # 分开相邻的双层描边，排除未唱和已唱时覆盖顺序相反造成的边缘舍入。
    style = replace(style, entry_lead_ms=1000, exit_fade_ms=1000, font_size_px=85, letter_spacing_px=14,
                    karaoke_colors=replace(style.karaoke_colors, before=paint, after=paint),
                    stroke_width_px=6, stroke2_width_px=5, stroke2_enabled=True, scanline_enabled=False)
    effect = replace(style, entry_anim="text_scramble", exit_anim="text_scramble")
    scene = upper_ir(binary, (track, effect), 1)
    cells = scene["skia_layout"]["lines"][0]["cells"]
    times = (0, 20, 75, 85, 500, 585, 1000, 1300, 3500, 4000, 4480, 4500, 500)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, scene)
        frames, _ = collect(process, times)
        configure(process, upper_ir(binary, (track, style), 1))
        plain, _ = collect(process, (1000, 1300, 3500), generation=2)
    assert not frames[0].any() and not frames[-2].any()
    assert np.array_equal(frames[1], frames[2]) and not np.array_equal(frames[2], frames[3])
    assert np.array_equal(frames[1], frames[10])
    assert np.array_equal(frames[4], frames[9]) and np.array_equal(frames[4], frames[-1])
    for expected, actual in zip(plain, frames[6:9], strict=True):
        assert np.array_equal(expected, actual)
    for rgb in ((80, 62, 214), (237, 187, 51), (18, 102, 135)):
        assert (frames[1][..., :3] == rgb).all(axis=2).any()
    # 两个字已经复原（含所属注音），另两个仍在跳动，后半句的注音未提前露出。
    split = int(cells[2]["layout_left"])
    assert np.array_equal(frames[4][:, :split-8], plain[0][:, :split-8])
    assert np.array_equal(frames[4][:, :split-8], frames[5][:, :split-8])
    assert not np.array_equal(frames[4][:, split:], frames[5][:, split:])
    top = ruby_split(plain[0])
    assert plain[0][:top, split:, 3].any() and not frames[4][:top, split:, 3].any()


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_scramble_skips_single_point_spaces_in_role_gradients(binary, tmp_path, target):
    from skia_text_fixture import make_point_space_font
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.engine.render.skia_ir import build_skia_render_ir
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess

    font = make_point_space_font(tmp_path / "point-space.ttf")
    track, style = annotated_lyric("LinK P05 字体", "字 \u3000字", [])
    line, = track.lines
    track = replace(track, lines=[replace(line, chars=[replace(c, role_label="A") for c in line.chars])])
    # 单字渐变保留了蓝色的纯色设置，空格没有墨迹，不能变成蓝色的窄符号。
    fill = PaintFill(mode="gradient_vertical", color="#00A6FF", start_color="#FFF0DF", end_color="#670515")
    paint = replace(style.karaoke_colors.before, text=fill, stroke=PaintFill(color="#FFFFFF"))
    role = SubtitleStyleScheme(karaoke_colors=replace(style.karaoke_colors, before=paint, after=paint))
    style = replace(style, font_weight=400, custom_style_schemes={"A": role}, scanline_enabled=False,
                    entry_anim="text_scramble", exit_anim="text_scramble", entry_lead_ms=250, exit_fade_ms=250)
    with SkiaTextMetricsProcess(binary) as metrics:
        scene = build_skia_render_ir(track, style, measure=metrics.measure,
                                     resolve_font=lambda _: ({"path": str(font)}, {}), width=640, height=360, fps=60)
    _, half_space, full_space, _ = scene["skia_layout"]["lines"][0]["cells"]
    # 排除相邻符号伸入空格的描边。
    gap = slice(round(half_space["layout_left"]) + style.stroke_width_px,
                round(full_space["layout_right"]) - style.stroke_width_px)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, scene)
        entering, locked, settled, held, leaving = collect(process, (20, 210, 250, 4290, 4480))[0]
    for frame in (entering, leaving):
        assert frame[..., 3].any() and not np.array_equal(frame, settled)
        assert not frame[:, gap, 3].any()
    # 只有两个字参与换码，250 ms 的窗口内到 200 ms 就应全部定格。
    assert np.array_equal(locked, settled) and np.array_equal(held, settled)


@pytest.mark.parametrize("layout", ("vertical", "rtl", "reverse"))
def test_scramble_locks_cells_in_writing_order_before_singing(binary, layout):
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "mmmm", [])
    track = replace(track, lines=[replace(track.lines[0], wipe_reverse=layout == "reverse")])
    style = replace(style, vertical=layout == "vertical", right_to_left=layout == "rtl",
                    viewport_offset_x=-180 if layout == "vertical" else 0, font_size_px=56,
                    entry_anim="text_scramble", entry_lead_ms=1000, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        mid, full, repeat = collect(process, (125, 250, 125))[0]
    assert np.array_equal(mid, repeat)
    if layout == "vertical":
        mid, full = mid.swapaxes(0, 1), full.swapaxes(0, 1)
    else:
        mid, full = mid[:, ::-1], full[:, ::-1]
    _, x = np.nonzero(full[..., 3] > 128)
    third = np.ptp(x) // 3
    assert np.array_equal(mid[:, :x.min() + third], full[:, :x.min() + third])
    assert not np.array_equal(mid[:, x.max() - third:], full[:, x.max() - third:])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_reconstruction_locks_characters_and_coarsens_pixels(binary, target):
    track, base = mirror_source()
    times = (1500, 4300, 4340, 4400, 4460, 4488, 4498)
    frames = {}
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for gen, kind in enumerate(("none", "data_decode", "pixel_rebuild"), 1):
            style = replace(base, entry_anim=kind, exit_anim=kind)
            configure(process, upper_ir(binary, (track, style), 1))
            images, _ = collect(process, times, generation=gen)
            frames[kind] = {t: image[..., 3] for t, image in zip(times, images, strict=True)}
            assert np.array_equal(frames[kind][1500], frames["none"][1500])

    # 退场中途仅尾部变成乱码。全部解锁后仍在换码，断电时立即清空。
    code = frames["data_decode"]
    _, xs = np.nonzero(code[4300] > 128)
    diff = np.abs(code[4400].astype(int) - code[4300]) > 18
    quarter = np.ptp(xs) // 4
    assert not diff[:, :xs.min() + quarter].any()
    assert diff[:, xs.max() - quarter:].sum() > 100
    assert not np.array_equal(code[4460], code[4488])
    assert code[4488].any() and not code[4498].any()

    # 同一块内 alpha 一致，按发生跳变的列数检查逐级马赛克。
    pixels = frames["pixel_rebuild"]
    def edges(t):
        a = pixels[t]
        return np.count_nonzero(np.any(a[:, 1:] != a[:, :-1], axis=0))

    assert edges(4300) > edges(4340) > edges(4400) > edges(4460) > 0
    assert 0 < pixels[4498].max() < pixels[4460].max()


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_signal_transitions_tear_roll_and_scan_only_around_singing(binary, target):
    """从同一行的真实帧检查撕裂、上卷、扫描方向和仅在关机前出现的两次闪烁。"""
    track, base = mirror_source()
    times = (40, 100, 190, 1500, 4300, 4310, 4320, 4330, 4340, 4400, 4460, 4490, 4496)
    frames = {}
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        for gen, kind in enumerate(("none", "signal_glitch", "vhs_rewind", "hologram"), 1):
            style = replace(base, entry_anim=kind, exit_anim=kind)
            configure(process, upper_ir(binary, (track, style), 1))
            frames[kind] = dict(zip(times, collect(process, times, generation=gen)[0], strict=True))
            assert np.array_equal(frames[kind][1500], frames["none"][1500])

    def rows(frame):
        return np.nonzero(frame[..., 3] > 64)[0]

    def alpha(frame):
        return int(frame[..., 3].sum())

    full = frames["none"][4300]
    glitch = frames["signal_glitch"]
    rgb = glitch[4400][..., :3]
    for channel in range(3):
        assert ((rgb[..., channel] > 190) & (rgb[..., (channel + 1) % 3] < 60)
                & (glitch[4400][..., 3] > 128)).sum() > 100
    assert np.ptp(np.nonzero(glitch[4400][..., 3] > 64)[1]) > np.ptp(np.nonzero(full[..., 3] > 64)[1])
    assert glitch[4490].any() and not glitch[4496].any()

    vhs = frames["vhs_rewind"]
    assert rows(vhs[40]).mean() < rows(vhs[100]).mean() < rows(full).mean()
    assert rows(vhs[4460]).max() < rows(vhs[4400]).max() < rows(full).max()

    holo = frames["hologram"]
    assert rows(holo[40]).min() > rows(holo[100]).min() > rows(full).min()
    assert rows(holo[4400]).min() < rows(holo[4460]).min()
    assert alpha(holo[4310]) < .4 * alpha(holo[4320]) > alpha(holo[4330])
    assert alpha(holo[4340]) > 2 * alpha(holo[4330])
    assert alpha(holo[190]) > 2 * alpha(holo[4310])


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_crt_pulls_all_four_corners_in_before_the_center(binary, target):
    # 等高的 H 让四角收缩能与整行等比压扁区分开。
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "HHHHHH", [])
    style = replace(style, exit_anim="crt", exit_fade_ms=600, scanline_enabled=False)
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        bent, full, replay = collect(process, (4020, 3900, 4020))[0]

    assert np.array_equal(bent, replay)
    fy, fx = np.nonzero(full[..., 3] > 128)
    y, x = np.nonzero(bent[..., 3] > 128)
    assert x.min() > fx.min() and x.max() < fx.max()
    assert np.ptp(y) > .5 * np.ptp(fy)
    edge = .10 * np.ptp(x)
    for side in (y[x < x.min() + edge], y[x > x.max() - edge]):
        assert side.min() > y.min() + .10 * np.ptp(y)
        assert side.max() < y.max() - .10 * np.ptp(y)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_crt_collapses_annotated_line_to_beam_then_point(binary, target):
    track, base = mirror_source()
    style = replace(base, entry_anim="crt", exit_anim="crt")
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        full, compressed, beam, dot, dim, off = collect(process, (4300, 4340, 4380, 4465, 4490, 4500))[0]

    def size(image):
        y, x = np.nonzero(image[..., 3] > 128)
        return np.ptp(x) + 1, np.ptp(y) + 1

    width, height = size(full)
    assert .3 * height < size(compressed)[1] < .7 * height
    assert size(beam)[0] > .9 * width and size(beam)[1] < .2 * height
    assert (beam.min(axis=2) > 220).sum() > .5 * width
    assert max(size(dot)) < .15 * width
    y, x = np.nonzero(dot[..., 3] > 128)
    assert beam[round(y.mean()), round(x.mean()), 3] > 200
    assert 0 < dim[..., 3].max() < dot[..., 3].max()
    assert not off.any()


@pytest.mark.parametrize(("layout", "rotation"), (
    ("rtl", 0), ("vertical", 0), ("horizontal", 90), ("horizontal", 180)
))
def test_screen_direction_is_independent_of_writing_axis(binary, layout, rotation):
    """换书写方向或旋转视图后，仍按最终画面横坐标检查左侧先显。"""
    track, base = mirror_source()
    base = replace(base, vertical=layout == "vertical", right_to_left=layout == "rtl",
                   viewport_offset_x=-180 if layout == "vertical" else 0,
                   viewport_rotation_deg=rotation, wind_exit_direction="down")
    with SkiaRendererProcess(binary, selection=selection("raster")) as process:
        for gen, kind in enumerate(("wind_dissolve", "burn_erosion"), 1):
            configure(process, upper_ir(binary, (track, replace(base, entry_anim=kind)), 1))
            mid, full, replay = collect(process, (100, 200, 100), generation=gen)[0]
            assert_sweep(mid, full)
            assert np.array_equal(mid, replay)


@pytest.mark.parametrize("target", ("raster", "gpu"))
def test_mixed_entry_and_exit_keep_original_singing_clock(binary, target):
    """混搭时入场与退场各有自己的时长，实际唱字时仍显示原扫色和注音。"""
    _, base = sample()
    track, style = annotated_lyric(base.font_family, "Wave", [(0, "wa"), (2, "ve")])
    times = [0, 125, 250, 615, 4000, 4300, 615]
    with SkiaRendererProcess(binary, selection=selection(target)) as process:
        configure(process, upper_ir(binary, (track, style), 1))
        original, _ = collect(process, times)
        mixed = replace(style, entry_anim="burn_erosion", entry_lead_ms=900,
                        exit_anim="digital_dissolve", exit_fade_ms=400)
        scene = upper_ir(binary, (track, mixed), 1)
        line = scene["skia_layout"]["lines"][0]
        assert line["visual_entry"] == {"kind": "burn_erosion", "duration_ms": 250}
        assert line["visual_exit"] == {"kind": "digital_dissolve", "duration_ms": 400}
        configure(process, scene)
        frames, _ = collect(process, times, generation=2)
    assert not frames[0].any() and frames[1].any() and np.any(frames[1] != original[1])
    for index in (2, 3, 4, 6):
        assert np.array_equal(frames[index], original[index])
    assert np.any(frames[5] != original[5])
