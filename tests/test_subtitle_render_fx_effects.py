"""2026-09 逐字几何特效 / 描边闪光 / 装饰粒子的核心数学与 IR 契约测试。

镜像约束：transitions._geo_char_state ↔ d2d_fx.geoCharState、
particles.burst_particles_at ↔ d2d_fx.burstParticlesAt——这里断言的是
Python 侧不变量（确定性、窗口、单调性、哈希域），跨后端逐位一致由
两侧共用同一整数哈希与纯函数轨迹保证。
"""

from __future__ import annotations

import math

from dataclasses import replace

import pytest

from krok_helper.subtitle_render.domain.models import (
    Style,
    style_from_dict,
    style_to_dict,
)
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride
from krok_helper.subtitle_render.engine.fx.particles import (CHAR_TIME_OFFSETS_MS, FALL_LINE_PHASES, FX_SPRITES, burst_particles_at, line_has_fx_particles, line_particle_tail_end_ms, particle_speed_factor, plan_line_bursts, scaled_particle_duration_ms)


def test_particle_combinations_round_trip_in_all_scopes_and_follow_role_renames():
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme, remap_particle_role_reference
    from krok_helper.subtitle_render.domain.role_effects import RoleEffects
    from krok_helper.subtitle_render.domain.timing import ParticleSettings, TimingLine, TimingTrack, remap_track_role_labels
    from krok_helper.subtitle_render.serialization.timing import (
        line_animation_override_from_dict, line_animation_override_to_dict,
    )

    settings = ParticleSettings(fx_particle_size_em=.28, fx_particle_color_mode="role", fx_particle_above_text=True,
                                fx_particle_role_name="副歌", fx_particle_speed_pct=-350)
    role = RoleEffects(particle="heart", sing_fx_extra=("sprinkle",), particle_settings=settings)
    style = Style(sing_fx="twinkle", sing_fx_extra=("note", "bubble"), fx_particle_above_text=True,
                  custom_style_schemes={"主唱": SubtitleStyleScheme(role_effects=role)})
    line = LineAnimationOverride(sing_fx="petal", sing_fx_extra=("snow",), particle_settings=settings)
    restored = style_from_dict(style_to_dict(style))
    assert restored.sing_fx_extra == ("note", "bubble")
    assert restored.fx_particle_above_text is True
    assert restored.custom_style_schemes["主唱"].role_effects == role
    override = line_animation_override_from_dict(line_animation_override_to_dict(line))
    assert override == line

    track = TimingTrack(lines=[TimingLine(chars=[], end_ms=300, animation_override=override)])
    for old, new in (("副歌", "和声"), ("和声", None)):
        restored = remap_particle_role_reference(restored, {old: new})
        assert remap_track_role_labels(track, {old: new})
        for item in (restored.custom_style_schemes["主唱"].role_effects, track.lines[0].animation_override):
            assert item.particle_settings.fx_particle_role_name == new
            assert item.particle_settings.fx_particle_color_mode == ("role" if new else "color")


@pytest.mark.parametrize("kind", [
    "twinkle", "twinkle_classic", "note", "heart", "moon_jump",
    "petal", "feather", "snow", "snow_solid",
])
def test_custom_singing_lifetime_covers_simple_particle_effects(kind):
    style = Style(sing_fx=kind, fx_particle_life_mode="fixed", fx_particle_life_min_ms=900)
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3000, [(1200, 1600)])
    assert bursts
    assert all(burst["life_min_ms"] == burst["life_max_ms"] == 900 for burst in bursts)
    assert all(burst["nominal_life_ms"] > 0 for burst in bursts)


def test_above_text_only_moves_singing_particles_and_preserves_burst_clocks():
    style = Style(sing_fx="note", sing_fx_extra=("twinkle", "flame"), entry_anim="note", exit_anim="note",
                  scanline_enabled=True, scanline_effect="star")
    assert style_from_dict({}).fx_particle_above_text is False
    assert style_from_dict({"fx_particle_above_text": "false"}).fx_particle_above_text is False

    def plan(look):
        return plan_line_bursts(look, 0, 0, 2800, 1900, [(700, 1400), (1400, 1900)])

    regular = plan(style)
    above = plan(replace(style, fx_particle_above_text=True))
    assert all("above_text" not in b for b in regular)
    assert {"twinkle", "note", "flame", "ember"} <= {b["kind"] for b in above if b.get("above_text")}
    assert {"note", "scanline"} <= {b["kind"] for b in above if "above_text" not in b}
    assert [{k: v for k, v in b.items() if k != "above_text"} for b in above] == regular


def test_moon_jump_stays_above_the_ink_and_fades_on_descent():
    style = Style(sing_fx="moon_jump", entry_anim="none", exit_anim="none")
    windows = [(100, 280), (280, 450), (450, 450), (450, 1700)]
    first, last = plan_line_bursts(style, 0, 0, 2500, 1700, windows, char_visible=[True, False, True, True])
    assert [(b["char_index"], b["start_ms"]) for b in (first, last)] == [(0, 100), (3, 450)]
    assert first["count"] == 3 and not first["front"]
    assert first["color"] == "#FFFFFF"
    assert style_from_dict(style_to_dict(style)).sing_fx == "moon_jump"

    def at(t):
        return burst_particles_at(first, t, 80, 200, 100, 100)

    assert not at(99) and not at(first["end_ms"])
    launch, peak, fall = at(140), at(380), at(590)
    assert launch and len(peak) == 3 and peak == at(380)
    assert peak[0].y < min(launch[0].y, fall[0].y)
    assert min(p.x for p in peak) < 80 < max(p.x for p in peak)
    assert 0 < fall[0].alpha < peak[0].alpha
    for t in range(100, first["end_ms"], 5):
        assert all(p.y + p.size_px / 2 < 200 for p in at(t))


def test_moon_jump_as_extra_uses_custom_colors_size_density_and_speed():
    style = Style(entry_anim="none", exit_anim="none", sing_fx="note", sing_fx_extra=("moon_jump",),
                  fx_particle_count=28, fx_particle_color="#125AFF", fx_particle_color2="#BADA55",
                  fx_particle_size_em=.3, fx_particle_speed_pct=1000)
    restored = style_from_dict(style_to_dict(style))
    bursts = plan_line_bursts(restored, 0, 0, 2000, 1500, [(500, 1500)])
    moons = [b for b in bursts if b["kind"] == "moon_jump"]
    assert {b["color"] for b in moons} == {"#125AFF", "#BADA55"}
    assert sum(b["count"] for b in moons) == 6
    assert all(b["size_px"] == .3 * style.font_size_px and b["time_scale"] == .1 for b in moons)


@pytest.mark.parametrize("kind", ["sakura", "feather", "snow", "snow_solid", "star", "note"])
def test_custom_scanline_lifetime_preserves_emission_window(kind):
    style = Style(scanline_enabled=True, scanline_effect=kind,
                  scanline_effect_life_mode="range",
                  scanline_effect_life_min_ms=300, scanline_effect_life_max_ms=900)
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3000, [(1200, 1600)])
    scanline = [burst for burst in bursts if burst["kind"] == "scanline"]
    assert scanline
    assert all(burst["emit_ms"] == 400 for burst in scanline)
    assert all(burst["end_ms"] == 1200 + 400 + 900 for burst in scanline)


def test_custom_lifetime_is_repeatable_and_does_not_change_transition_particles():
    style = Style(sing_fx="twinkle", entry_anim="petal", entry_lead_ms=600,
                  fx_particle_life_mode="range", fx_particle_life_min_ms=300,
                  fx_particle_life_max_ms=900)
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3000, [(1200, 1600)])
    singing = next(burst for burst in bursts if burst["kind"] == "twinkle")
    entry = [burst for burst in bursts if burst["kind"] == "petal"]
    assert entry and all("life_min_ms" not in burst for burst in entry)
    sample = burst_particles_at(singing, 1650, 500, 300, 120, 100)
    assert sample == burst_particles_at(singing, 1650, 500, 300, 120, 100)
    assert style_from_dict(style_to_dict(style)).fx_particle_life_mode == "range"


def test_extended_lifetime_keeps_particle_moving_after_original_motion_window():
    burst = {
        "kind": "twinkle", "seed": 2, "count": 1, "start_ms": 0,
        "end_ms": 3200, "nominal_life_ms": 700,
        "life_min_ms": 2500, "life_max_ms": 2500,
        "size_px": 10, "travel_px": 40,
    }
    early, = burst_particles_at(burst, 1000, 0, 0, 100, 100)
    late, = burst_particles_at(burst, 1300, 0, 0, 100, 100)
    assert (early.x, early.y) != (late.x, late.y)
    assert early.alpha > late.alpha > 0


@pytest.mark.parametrize("kind", ["flame", "lightning", "ripple", "paw_stamp"])
def test_custom_lifetime_skips_composite_and_stamp_effects(kind):
    style = Style(sing_fx=kind, fx_particle_life_mode="fixed", fx_particle_life_min_ms=900)
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3000, [(1200, 1600)])
    assert bursts and all("life_min_ms" not in burst for burst in bursts)


def test_plan_line_bursts_kinds_and_windows():
    """出入场动画粒子（固定默认档）+ 唱字粒子（旋钮档）的规划契约。"""
    style = Style(
        entry_anim="sparkle",
        entry_lead_ms=600,
        exit_anim="ripple",
        exit_fade_ms=600,
        sing_fx="twinkle",
        fx_particle_size_em=0.5,
        fx_particle_count=10,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style,
        line_index=2,
        display_start_ms=1000,
        display_end_ms=4000,
        line_end_ms=3900,
        char_windows=[(1200, 1600), (1600, 1600), (1600, 3000)],
    )
    kinds = [burst["kind"] for burst in bursts]
    # 入场动画：星光逐字符（2026-10 结构统一，3 字 × 双色拆分 = 6 条
    # burst）；整行数量预算 14 颗均匀分到 3 字 = 4+6+4（双色各拆 2+2 /
    # 3+3 / 2+2），左→右逐字错峰 = SPARKLE_SWEEP_MS/(n-1) = 175ms，窗口
    # 终点与旧行锚点档同一条（显示窗起点 + 700ms）。
    assert kinds.count("sparkle") == 6
    sparkle = [b for b in bursts if b["kind"] == "sparkle"]
    assert all(b["anchor"] == "char" for b in sparkle)
    assert [b["char_index"] for b in sparkle] == [0, 0, 1, 1, 2, 2]
    assert sum(b["count"] for b in sparkle) == 14
    assert sorted(b["count"] for b in sparkle) == [2, 2, 2, 2, 3, 3]
    first_start = {}
    for burst in sparkle:
        first_start.setdefault(burst["char_index"], burst["start_ms"])
        assert burst["end_ms"] == 1700
        assert burst["sweep"] == 0
    assert first_start == {0: 971, 1: 1179, 2: 1286}  # 20 数偏移表
    assert {b["color"] for b in sparkle} == {"#FFB7C5", "#FFD7E0"}
    assert sparkle[0]["size_px"] == pytest.approx(100 * 0.40)
    # 退场动画涟漪（2026-10 分离口径）：标准错峰（步距 175）+ 每环完整
    # 寿命 600ms；锚点 = max(行末 3900, 显示末 4000 - 950) = 3900，
    # 末环越过显示窗终点（渲染端尾奏通道续播）。
    assert kinds.count("ripple") == 6
    exit_ripples = [b for b in bursts if b["kind"] == "ripple"]
    assert {b["start_ms"] for b in exit_ripples} == {3871, 4079, 4186}
    assert all(b["end_ms"] == b["start_ms"] + 600 for b in exit_ripples)
    assert [b["char_index"] for b in exit_ripples] == [0, 0, 1, 1, 2, 2]
    assert sorted({b["count"] for b in exit_ripples}) == [1, 2]
    assert all(b["anchor"] == "char" for b in exit_ripples)
    assert {b["color"] for b in exit_ripples} == {"#FFB7C5", "#FFD7E0"}
    # 唱字（旋钮档）：零时长字符不发射；星光并入出入场运动学后每字数量
    # = max(5, count//2)（默认 7，2026-10 密度对齐出入场观感）。
    assert kinds.count("twinkle") == 2
    twinkle = next(b for b in bursts if b["kind"] == "twinkle")
    assert twinkle["count"] == 5
    assert twinkle["anchor"] == "char"
    assert twinkle["end_ms"] == twinkle["start_ms"] + 700
    assert twinkle["size_px"] == pytest.approx(50.0)  # 100px * 0.5em 旋钮
    # 行下标参与种子：不同行不同轨迹；同参数可复现。
    other = plan_line_bursts(
        style, 3, 1000, 4000, 3900, [(1200, 1600), (1600, 1600), (1600, 3000)]
    )
    assert other[0]["seed"] != sparkle[0]["seed"]
    again = plan_line_bursts(
        style, 2, 1000, 4000, 3900, [(1200, 1600), (1600, 1600), (1600, 3000)]
    )
    assert again[0]["seed"] == sparkle[0]["seed"]


def test_entry_exit_sparkle_per_char_roles_budget_and_sweep():
    """入退场星光逐字符结构（2026-10 统一）：外观走完整解析——多角色行
    每字跟自己的方案（图片、follow_mix 前后各一均生效）；整行 14 颗数量
    预算按可见字符分配；入场左→右、退场右→左错峰；空格不参与；不再输
    出 ``char_colors`` 专用颜色表。"""
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role

    scheme_a = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=PaintFill(mode="image", image_path="a.png")
            ),
            after=KaraokeColorState(
                text=PaintFill(mode="image", image_path="a.png")
            ),
        )
    )
    scheme_b = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=PaintFill(mode="image", image_path="b.png")
            ),
            after=KaraokeColorState(
                text=PaintFill(mode="image", image_path="b.png")
            ),
        )
    )
    style = Style(
        font_size_px=100,
        entry_anim="sparkle",
        entry_lead_ms=600,
        exit_anim="sparkle",
        exit_fade_ms=600,
        anim_fx_color_mode="follow_after",
        anim_fx_color_layers="decor",
        karaoke_anim="none",
        custom_style_schemes={"主唱": scheme_a, "和声": scheme_b},
        karaoke_colors=_karaoke_matrix("#111111", "#222222"),
    )
    # 4 字符，字 1 是空格（char_visible=False 不参与）；A/B/A 角色分布。
    char_styles = [
        style_for_role(style, "主唱"),
        style_for_role(style, "主唱"),
        style_for_role(style, "和声"),
        style_for_role(style, "主唱"),
    ]
    visible = [True, False, True, True]
    windows = [(1200, 1600), (1600, 1600), (1600, 2000), (2000, 2400)]
    bursts = plan_line_bursts(
        style,
        0,
        1000,
        4000,
        3900,
        windows,
        char_visible=visible,
        char_styles=char_styles,
    )
    assert all("char_colors" not in b for b in bursts)
    entry = [b for b in bursts if b["kind"] == "sparkle" and b["start_ms"] < 1700]
    # 预算 14 颗均匀分 3 槽 = 4+6+4（粒子major 网格）；单态档每字一条 burst。
    assert [b["char_index"] for b in entry] == [0, 2, 3]
    assert [b["count"] for b in entry] == [4, 6, 4]
    # 每字跟自己的角色：字 0/3 = 主唱 a.png，字 2 = 和声 b.png。
    assert entry[0]["paint"]["fill"]["mode"] == "image"
    assert entry[0]["paint"]["fill"]["image_path"] == "a.png"
    assert entry[1]["paint"]["fill"]["image_path"] == "b.png"
    assert entry[2]["paint"]["fill"]["image_path"] == "a.png"
    # 入场左→右：字 0 → 2 → 3，错峰 = 350/(3-1) = 175ms，终点同 1700。
    assert [b["start_ms"] for b in entry] == [971, 1111, 1387]
    assert all(b["end_ms"] == 1700 for b in entry)
    # 退场右→左（2026-10 分离口径）：120ms 退场旋钮不再压缩粒子——
    # exit_start = max(3900, 4000-600) = 3900，标准错峰 175ms、每字
    # 完整寿命 600ms，末字越过显示窗终点完整播放（旧「窗预算钳制/120
    # 兜底」已随分离口径废除——旋钮只控制文字渐隐）。
    exit_sparkle = sorted(
        (
            b
            for b in bursts
            if b["kind"] == "sparkle" and b["start_ms"] > 3000
        ),
        key=lambda b: b["start_ms"],
    )
    assert {b["char_index"] for b in exit_sparkle} == {0, 2, 3}
    assert {b["start_ms"] for b in exit_sparkle} == {3937, 4011, 4221}
    assert all(b["end_ms"] == b["start_ms"] + 600 for b in exit_sparkle)

    # follow_mix（前后各一）：多角色行星光同样逐字跟各自角色（此前
    # 行锚点档取首字符方案覆盖整行）。
    mix_style = replace(
        style, fx_particle_color_mode="follow_mix"
    )
    mix_char_styles = [
        style_for_role(mix_style, "主唱"),
        style_for_role(mix_style, "和声"),
    ]
    mix_bursts = plan_line_bursts(
        mix_style,
        0,
        1000,
        4000,
        3900,
        [(1200, 1600), (1600, 2000)],
        char_visible=[True, True],
        char_styles=mix_char_styles,
    )
    mix_entry = [
        b for b in mix_bursts
        if b["kind"] == "sparkle" and b["start_ms"] < 1700
    ]
    # 每字拆「走字前/后」两条变体；字 0 全部 a.png，字 1 全部 b.png。
    by_char = {0: [], 1: []}
    for burst in mix_entry:
        by_char[burst["char_index"]].append(
            burst["paint"]["fill"]["image_path"]
        )
    assert set(by_char[0]) == {"a.png"}
    assert set(by_char[1]) == {"b.png"}


def test_entry_sparkle_count_budget_on_long_line():
    """整行 14 颗数量预算：长行按可见字符**均匀**分配（每字 0~1 颗，
    部分字符分不到，但行首/行尾必有粒子——不再集中给前几个字符），
    单字行独占全部预算；空格不占预算。"""
    style = Style(
        font_size_px=100,
        entry_anim="sparkle",
        entry_lead_ms=600,
        karaoke_anim="none",
    )
    windows = [(1000, 1100)] * 20
    bursts = plan_line_bursts(
        style,
        0,
        1000,
        3000,
        2900,
        windows,
        char_visible=[True] * 9 + [False] + [True] * 10,
    )
    sparkle = [b for b in bursts if b["kind"] == "sparkle"]
    assert sum(b["count"] for b in sparkle) == 14
    assert all(b["char_index"] != 9 for b in sparkle)  # 空格不参与
    assert max(b["count"] for b in sparkle) <= 1
    assert len(sparkle) == 14  # 19 槽 14 颗：14 个槽各 1 颗（每字单 burst）
    # 粒子major 均匀网格：两端字符必有粒子（回归：曾只分给前 14 个字）。
    char_indexes = {b["char_index"] for b in sparkle}
    assert 0 in char_indexes and 19 in char_indexes
    assert min(char_indexes) == 0
    assert max(char_indexes) == 19

    single = plan_line_bursts(
        style, 0, 1000, 3000, 2900, [(1000, 1600)], char_visible=[True]
    )
    single_sparkle = [b for b in single if b["kind"] == "sparkle"]
    assert len(single_sparkle) == 2  # 双色拆 7+7
    assert sum(b["count"] for b in single_sparkle) == 14


def test_entry_sparkle_single_particle_keeps_both_variants():
    """回归（单颗预算丢弃第二变体）：预算分到每字 1 颗时长行，两种
    默认颜色都要出现——按字符序轮换变体，而不是固定只发第一种。"""
    style = Style(
        font_size_px=100,
        entry_anim="sparkle",
        entry_lead_ms=600,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style,
        0,
        1000,
        3000,
        2900,
        [(1000, 1100)] * 20,
        char_visible=[True] * 20,
    )
    sparkle = [b for b in bursts if b["kind"] == "sparkle"]
    assert all(b["count"] == 1 for b in sparkle)
    # 双色档：跨字符必须两种颜色都在（曾整行只剩第一种）。
    assert {b["color"] for b in sparkle} == {"#FFB7C5", "#FFD7E0"}


def test_short_exit_sparkle_every_char_visible():
    """回归（短退场粒子无法出生）：三字行 120ms 退场窗口——错峰必须为
    出生延迟与最短可见寿命让位，且求值器把随机出生延迟钳到窗口内，
    每个字符的粒子在整个窗口内逐毫秒至少有一帧可见。"""
    style = Style(
        font_size_px=100,
        entry_anim="none",
        exit_anim="sparkle",
        exit_fade_ms=120,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style,
        0,
        1000,
        4000,
        3900,
        [(1200, 1600), (1600, 2000), (2000, 2400)],
        char_visible=[True] * 3,
    )
    sparkle = [b for b in bursts if b["kind"] == "sparkle"]
    assert sparkle
    for burst in sparkle:
        span = burst["end_ms"] - burst["start_ms"]
        # 求值期：随机出生延迟被钳到「寿命 - 最短可见寿命」，钳制上限
        # 之后必须已可见、并一直可见到窗口末尾（回归：3998ms 启动的字符
        # 曾因 130ms 延迟全程不可见）。
        clamped_delay = min(130.0, max(float(span) - 40.0, 0.0))
        first_visible = next(
            t_ms
            for t_ms in range(burst["start_ms"], burst["end_ms"] + 1)
            if burst_particles_at(burst, t_ms, 500.0, 300.0, 120.0, 100.0)
        )
        assert first_visible <= burst["start_ms"] + clamped_delay + 1
        assert burst_particles_at(
            burst, burst["end_ms"] - 1, 500.0, 300.0, 120.0, 100.0
        )


def test_plan_line_bursts_anim_kinds_and_sing_ripple():
    """音符/拼接入场动画 + 唱字涟漪档。"""
    style = Style(
        entry_anim="note",
        entry_lead_ms=600,
        exit_anim="dissolve_out",
        exit_fade_ms=600,
        sing_fx="ripple",
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    kinds = [burst["kind"] for burst in bursts]
    # 音符入场：逐字形错落（行级相位表） + ±80ms 确定性时间抖动，每字 3
    # 颗粒子按 1:2 权重拆成 2 组（note 1 颗 / note_dot 2 颗），双色变体再
    # 把 2 颗的组对半拆开 → 每字 3 条 burst、颗数各 1，造型仍为 1:2。
    assert kinds.count("note") == 9
    notes = [b for b in bursts if b["kind"] == "note"]
    for char_index in range(3):
        rows = [b for b in notes if b["char_index"] == char_index]
        assert len(rows) == 3
        assert sorted(b["count"] for b in rows) == [1, 1, 1]
        expected = (
            1000
            + round(350 * FALL_LINE_PHASES[char_index])
            + CHAR_TIME_OFFSETS_MS[char_index]
        )
        assert {b["start_ms"] for b in rows} == {expected}
        assert sorted(b["sprite"] for b in rows) == [
            "note", "note_dot", "note_dot",
        ]
    assert len({b["start_ms"] for b in notes}) > 1  # 逐字不再严格等差错峰
    assert {b["sprite"] for b in notes} == {"note", "note_dot"}
    assert {b["color"] for b in notes} == {"#FFB7C5", "#FFD7E0"}
    # 消散退场：像素方块、固定默认档（7 颗/字拆双色 4+3）。
    assert kinds.count("dissolve") == 6
    dissolve = next(b for b in bursts if b["kind"] == "dissolve")
    assert dissolve["count"] == 4
    assert dissolve["size_px"] == pytest.approx(100 * 0.40 * 0.75)
    assert {b["color"] for b in bursts if b["kind"] == "dissolve"} == {
        "#FFB7C5", "#FFD7E0",
    }
    # 唱字涟漪：每字两圈细环、旋钮尺寸 ×3.6（三个窗都非零时长）。
    assert kinds.count("ripple") == 3
    sing_ripple = next(b for b in bursts if b["kind"] == "ripple")
    assert sing_ripple["count"] == 3  # RIPPLE_RING_COUNT
    assert sing_ripple["size_px"] == pytest.approx(100 * 0.40 * 3.6)
    assert any(
        abs(sing_ripple["start_ms"] - base) <= 80
        for base in (1200, 1600, 2000)
    )


def test_burst_particles_window_and_shapes():
    style = Style(
        entry_anim="sparkle",
        entry_lead_ms=600,
        exit_anim="ripple",
        exit_fade_ms=600,
        fx_particle_count=6,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(style, 0, 0, 1000, 900, [(0, 500)])
    sparkle = bursts[0]
    assert burst_particles_at(
        sparkle, sparkle["start_ms"] - 1, 0.0, 0.0, 0, 0
    ) == []
    assert burst_particles_at(
        sparkle, sparkle["end_ms"] + 1, 0.0, 0.0, 0, 0
    ) == []
    # 整行盒：粒子应铺满整行宽度（sweep=1，出生按横向位置错峰）。
    states = burst_particles_at(sparkle, 300, 0.0, 0.0, 600.0, 100.0)
    assert 0 < len(states) <= sparkle["count"]
    for state in states:
        assert 0.0 < state.alpha <= 1.0
        assert state.size_px > 0.0
        assert -360.0 <= state.x <= 360.0

    ripple_bursts = plan_line_bursts(
        Style(exit_anim="ripple", exit_fade_ms=600, karaoke_anim="none"),
        0, None, 2000, 1900, [(0, 100)],
    )
    # 固定默认档拆樱花粉双色（3 环 → 2+1）；环级物理用合成 3 环 burst 验。
    assert [b["kind"] for b in ripple_bursts[:2]] == ["ripple", "ripple"]
    assert sorted(b["count"] for b in ripple_bursts[:2]) == [1, 2]
    ripple = {**ripple_bursts[0], "count": 3}
    assert ripple["kind"] == "ripple"
    # 水波纹：第 2 环延迟 150ms、第 3 环 300ms 出生；各环完整走完「小→大」。
    first_only = burst_particles_at(ripple, ripple["start_ms"] + 50, 0.0, 0.0, 0, 0)
    assert len(first_only) == 1
    two = burst_particles_at(ripple, ripple["start_ms"] + 200, 0.0, 0.0, 0, 0)
    assert len(two) == 2
    all_rings = burst_particles_at(ripple, ripple["start_ms"] + 380, 0.0, 0.0, 0, 0)
    assert len(all_rings) == 3
    # 后出生的环更年轻 → 半径更小、更亮。
    assert all_rings[2].size_px < all_rings[1].size_px < all_rings[0].size_px
    assert all_rings[2].alpha > all_rings[1].alpha > all_rings[0].alpha
    assert burst_particles_at(ripple, ripple["end_ms"] + 1, 0.0, 0.0, 0, 0) == []


def test_line_animation_override_accepts_new_kinds():
    override = LineAnimationOverride(
        entry_anim="wave_in",
        exit_anim="converge_out",
    )
    assert override.entry_anim == "wave_in"
    assert override.exit_anim == "converge_out"


def test_style_controller_keeps_new_geo_kinds():
    """回归护栏：属性面板样式漏斗（PropertyStyleController.update →
    normalize_entry/exit_animation）必须保留新几何档位。

    2026-09 用户实测定位：白名单缺新档位时回落 "none"，表现为「选中
    新特效后所有字幕行被刷为无、预览退化为无特效」——渲染端一切正常。
    """
    from krok_helper.subtitle_render.settings.property_controllers import (
        PropertyStyleController,
    )

    controller = PropertyStyleController()
    base = Style()
    cases = {
        "entry_anim": (
            "tracking_in", "wave_in", "stretch_in", "glow_in", "assemble_in",
            "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
        ),
        "exit_anim": (
            "scatter_out", "converge_out", "stretch_out", "glow_out", "dissolve_out",
            "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
        ),
        "section_head_anim": (
            "tracking_in", "wave_in", "stretch_in", "glow_in", "assemble_in",
            "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
        ),
        "section_tail_anim": (
            "scatter_out", "converge_out", "stretch_out", "glow_out", "dissolve_out",
            "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
        ),
    }
    for field, values in cases.items():
        for value in values:
            result = controller.update(base, {field: value})
            assert getattr(result.style, field) == value
    # 未知值仍回落 none（既有语义不回归）。
    assert controller.update(base, {"entry_anim": "bogus"}).style.entry_anim == "none"


def test_ring_sprite_bezier_midpoints_stay_on_circle():
    """回归护栏（纯数学，无 Qt 依赖）：圆环 sprite 的每段贝塞尔中点必须
    落在圆周上（距圆心 = 半径，±2%）。

    2026-09 用户实测定位：_circle_commands 的 flip 只反转了角度、没同步
    反转切向，内圆四段贝塞尔外翻、孔洞被挤成菱形（铜钱观感）。
    """
    import math

    commands = FX_SPRITES["ring"]["path_commands"]
    circles: list[tuple[float, list[tuple[float, float]]]] = []
    current_radius = 0.0
    points: list[tuple[float, float]] = []
    previous = (0.0, 0.0)
    for command in commands:
        kind = command[0]
        if kind == "M":
            if points:
                circles.append((current_radius, points))
            current_radius = abs(float(command[1]))
            previous = (float(command[1]), float(command[2]))
            points = []
        elif kind == "C":
            p0 = previous
            c1 = (float(command[1]), float(command[2]))
            c2 = (float(command[3]), float(command[4]))
            p1 = (float(command[5]), float(command[6]))
            mid = tuple(
                (p0[i] + 3 * c1[i] + 3 * c2[i] + p1[i]) / 8.0 for i in (0, 1)
            )
            points.append(mid)
            previous = p1
    if points:
        circles.append((current_radius, points))

    assert len(circles) == 2
    for radius, mids in circles:
        # kappa 圆的每段中点落在 45° 弧上，距圆心即半径（±2%）；
        # 旧缺陷（切向未随绕向翻转）下中点半径会掉到 ~0.41r。
        for mid in mids:
            distance = math.hypot(*mid)
            assert distance == pytest.approx(radius, rel=0.02), (
                f"半径 {radius} 的贝塞尔中点 {mid} 偏离圆周"
            )


def test_plan_line_bursts_assemble_and_dissolve():
    """粒子拼接/消散：由动画档位驱动，逐字错峰、锚在字符上。"""
    style = Style(
        entry_anim="assemble_in",
        entry_lead_ms=600,
        exit_anim="dissolve_out",
        exit_fade_ms=600,
        fx_particle_count=12,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4000, 3900,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    kinds = [burst["kind"] for burst in bursts]
    # 固定默认档樱花粉双色：每字 7 颗拆 4+3（拆后总量守恒）。
    assert kinds.count("assemble") == 6
    assert kinds.count("dissolve") == 6
    assemble = next(b for b in bursts if b["kind"] == "assemble")
    assert assemble["anchor"] == "char"
    assert assemble["count"] == 4  # 固定档 max(4, 14//2)=7 拆双色
    assert assemble["start_ms"] == 1000
    assert assemble["end_ms"] == 1000 + 320
    dissolve = next(b for b in bursts if b["kind"] == "dissolve")
    assert dissolve["start_ms"] >= 3900 - 120  # 最小窗钳制


def test_sing_particles_skip_whitespace_chars():
    """空格无走字内容：唱字粒子跳过；出入场粒子仍整行参与。"""
    style = Style(
        sing_fx="twinkle",
        entry_anim="ripple",
        entry_lead_ms=600,
        karaoke_anim="none",
    )
    # 「あ い」中间是空格：3 个字符窗。
    windows = [(1200, 1600), (1600, 2000), (2000, 2400)]
    visible = [True, False, True]
    bursts = plan_line_bursts(
        style, 0, 1000, 4000, 3900, windows, char_visible=visible
    )
    sing_starts = [b["start_ms"] for b in bursts if b["kind"] == "twinkle"]
    # 空格（1600 起）不发射唱字粒子。
    assert 1600 not in sing_starts
    assert sorted(sing_starts) == [1200, 2000]
    # 入场涟漪仍按整行逐字（3 字 × 固定档双色 2+1 拆），含空格位。
    ripples = [b for b in bursts if b["kind"] == "ripple"]
    assert [b["char_index"] for b in ripples] == [0, 0, 1, 1, 2, 2]


# ---------------------------------------------------------------------------
# 2026-10 粒子颜色模式（单独颜色 / 跟随字体·走字前后 / 复用配色方案）
# 与「入退场同用」联动开关
# ---------------------------------------------------------------------------


def _karaoke_matrix(before: str, after: str):
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import solid_fill

    return KaraokeColors(
        before=KaraokeColorState(text=solid_fill(before)),
        after=KaraokeColorState(text=solid_fill(after)),
    )


def test_particle_color_modes_follow_font_states():
    """跟随字体·走字前/后：取所在行有效配色的主文字填充折算实色。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        particle_solid_color,
    )

    style = Style(
        fx_particle_color="#00FF00",
        karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
    )
    assert particle_solid_color(style) == "#00FF00"  # 默认单独颜色
    assert particle_solid_color(
        Style(
            fx_particle_color="#00FF00",
            karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
            fx_particle_color_mode="follow_before",
        )
    ) == "#123456"
    assert particle_solid_color(
        Style(
            fx_particle_color="#00FF00",
            karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
            fx_particle_color_mode="follow_after",
        )
    ) == "#ABCDEF"
    # 旧工程无配色矩阵：走 legacy 推导（before=base_color，after=fill_color）。
    legacy_before = particle_solid_color(
        Style(
            base_color="#2468AC",
            fill_color="#FF00FF",
            fx_particle_color_mode="follow_before",
        )
    )
    legacy_after = particle_solid_color(
        Style(
            base_color="#2468AC",
            fill_color="#FF00FF",
            fx_particle_color_mode="follow_after",
        )
    )
    assert legacy_before == "#2468AC" and legacy_after == "#FF00FF"


def test_particle_color_mode_gradient_averages_stops():
    """渐变/拼色填充折算为停止色平均；图片填充回退单独颜色。"""
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )
    from krok_helper.subtitle_render.engine.fx.particles import (
        fill_to_solid_color,
        particle_solid_color,
    )

    gradient = PaintFill(
        mode="gradient_horizontal",
        start_color="#FF0000",
        end_color="#0000FF",
        gradient_stops=[(0, "#FF0000"), (50, "#00FF00"), (100, "#0000FF")],
    )
    # (FF0000 + 00FF00 + 0000FF) / 3 = (85, 85, 85)。
    assert fill_to_solid_color(gradient, "#123456") == "#555555"
    split = PaintFill(
        mode="split_vertical",
        split_top_color="#FF0000",
        split_bottom_color="#0000FF",
        split_stops=[(0, "#FF0000"), (100, "#0000FF")],
    )
    assert fill_to_solid_color(split, "#123456") == "#7F007F"
    image = PaintFill(mode="image", image_path="x.png")
    assert fill_to_solid_color(image, "#00FF00") == "#00FF00"
    style = Style(
        fx_particle_color="#00FF00",
        fx_particle_color_mode="follow_after",
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=gradient),
        ),
    )
    assert particle_solid_color(style) == "#555555"


def test_particle_color_mode_role_source_and_dangling_fallback():
    """复用配色方案：取来源「走字后-主文字」；悬空引用回退单独颜色。"""
    from krok_helper.subtitle_render.domain.models import (
        SCANLINE_GLOBAL_ROLE_KEY,
        SubtitleStyleScheme,
    )
    from krok_helper.subtitle_render.engine.fx.particles import (
        particle_solid_color,
    )

    scheme = SubtitleStyleScheme(
        karaoke_colors=_karaoke_matrix("#000000", "#EE7700")
    )
    style = Style(
        fx_particle_color="#00FF00",
        fx_particle_color_mode="role",
        fx_particle_role_name="主唱",
        custom_style_schemes={"主唱": scheme},
        karaoke_colors=_karaoke_matrix("#111111", "#222222"),
    )
    assert particle_solid_color(style) == "#EE7700"
    # 全局默认 = 主样式自身的走字后。
    assert particle_solid_color(
        Style(
            fx_particle_color="#00FF00",
            fx_particle_color_mode="role",
            fx_particle_role_name=SCANLINE_GLOBAL_ROLE_KEY,
            karaoke_colors=_karaoke_matrix("#111111", "#222222"),
        )
    ) == "#222222"
    # 名字悬空（历史工程/手工 JSON）：回退 color 档。
    assert particle_solid_color(
        Style(
            fx_particle_color="#00FF00",
            fx_particle_color_mode="role",
            fx_particle_role_name="已删除",
        )
    ) == "#00FF00"


def test_anim_fx_settings_are_independent_from_sing_particles():
    """入退场粒子颜色/尺寸独立于唱字装饰粒子；数量恒固定。"""

    def _style(**extra):
        base = dict(
            entry_anim="assemble_in",
            entry_lead_ms=600,
            exit_anim="dissolve_out",
            exit_fade_ms=600,
            sing_fx="twinkle",
            fx_particle_size_em=0.5,
            fx_particle_count=10,
            fx_particle_color="#FF8800",
            font_size_px=100,
            karaoke_anim="none",
        )
        base.update(extra)
        return Style(**base)

    windows = [(1200, 1600), (1600, 3000)]
    base = plan_line_bursts(_style(), 0, 1000, 4000, 3900, windows)
    # 入退场默认档：樱花粉双色 + 40% 字号（不随唱字旋钮）。
    assemble = [b for b in base if b["kind"] == "assemble"]
    assert sorted(b["count"] for b in assemble) == [3, 3, 4, 4]
    assert {b["color"] for b in assemble} == {"#FFB7C5", "#FFD7E0"}
    for burst in assemble:
        assert burst["size_px"] == pytest.approx(100 * 0.40 * 0.75)
    twinkle = next(b for b in base if b["kind"] == "twinkle")
    assert twinkle["color"] == "#FF8800"
    assert twinkle["size_px"] == pytest.approx(50.0)

    # 只改入退场目标：颜色/尺寸独立生效，唱字设置不变。
    custom = plan_line_bursts(
        _style(
            anim_fx_color_mode="color",
            anim_fx_color="#FF8800",
            anim_fx_color2="#FFFFFF",
            anim_fx_size_em=0.5,
        ),
        0,
        1000,
        4000,
        3900,
        windows,
    )
    assemble_custom = [b for b in custom if b["kind"] == "assemble"][:2]
    assert {b["color"] for b in assemble_custom} == {"#FF8800", "#FFFFFF"}
    for burst in assemble_custom:
        assert burst["size_px"] == pytest.approx(50.0 * 0.75)
    assert sorted(b["count"] for b in assemble_custom) == [3, 4]
    assert next(b for b in custom if b["kind"] == "twinkle")["color"] == "#FF8800"

    # 入退场颜色模式独立：跟随字体只影响入退场目标。
    follow = plan_line_bursts(
        _style(
            anim_fx_color_mode="follow_after",
            karaoke_colors=_karaoke_matrix("#000000", "#EE7700"),
        ),
        0,
        1000,
        4000,
        3900,
        windows,
    )
    assert next(b for b in follow if b["kind"] == "assemble")["color"] == "#EE7700"
    # 唱字颜色模式切换不会带动入退场。
    follow_sing = plan_line_bursts(
        _style(
            fx_particle_color_mode="follow_after",
            karaoke_colors=_karaoke_matrix("#000000", "#EE7700"),
        ),
        0,
        1000,
        4000,
        3900,
        windows,
    )
    assert {
        b["color"] for b in follow_sing if b["kind"] == "assemble"
    } == {"#FFB7C5", "#FFD7E0"}
    assert next(
        b for b in follow_sing if b["kind"] == "twinkle"
    )["color"] == "#EE7700"


def test_particle_color_mode_serialization_roundtrip():
    """三类粒子颜色字段的工程序列化往返、非法值回退与旧开关迁移。"""
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    style = Style(
        fx_particle_color_mode="follow_after",
        fx_particle_role_name="主唱",
        anim_fx_color_mode="color",
        anim_fx_color="#112233",
        anim_fx_color2="#445566",
        anim_fx_size_em=0.7,
        scanline_effect_color_mode="role",
        scanline_effect_role_name="和声",
        scanline_effect_color="#778899",
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.fx_particle_color_mode == "follow_after"
    assert restored.fx_particle_role_name == "主唱"
    assert restored.anim_fx_color_mode == "color"
    assert restored.anim_fx_color == "#112233"
    assert restored.anim_fx_color2 == "#445566"
    assert restored.anim_fx_size_em == pytest.approx(0.7)
    assert restored.scanline_effect_color_mode == "role"
    assert restored.scanline_effect_role_name == "和声"
    assert restored.scanline_effect_color == "#778899"
    # 旧工程 payload（无新字段）：三类目标各自默认，不炸。
    legacy = style_from_dict({})
    assert legacy.fx_particle_color_mode == "color"
    assert legacy.fx_particle_role_name is None
    assert legacy.fx_particle_color2 == "#FFFFFF"  # 双色槽默认白（恒双色）
    assert legacy.anim_fx_color_mode == "sakura"
    assert legacy.anim_fx_size_em == pytest.approx(0.40)
    assert legacy.scanline_effect_color_mode == "theme"
    # 旧版「入退场同用」开关：一次性把老粒子设置搬进 anim_fx_*。
    migrated = style_from_dict(
        {
            "fx_apply_to_entry_exit": True,
            "fx_particle_color_mode": "color",
            "fx_particle_color": "#AABBCC",
            "fx_particle_color2": "#DDEEFF",
            "fx_particle_size_em": 0.8,
        }
    )
    assert migrated.anim_fx_color_mode == "color"
    assert migrated.anim_fx_color == "#AABBCC"
    assert migrated.anim_fx_color2 == "#DDEEFF"
    assert migrated.anim_fx_size_em == pytest.approx(0.8)
    # 旧版扫字线粒子共用 fx_particle_*：改过颜色时搬进独立字段。
    scanline_legacy = style_from_dict(
        {
            "scanline_effect": "snow",
            "fx_particle_color_mode": "color",
            "fx_particle_color": "#123456",
            "fx_particle_color2": "#654321",
        }
    )
    assert scanline_legacy.scanline_effect_color_mode == "color"
    assert scanline_legacy.scanline_effect_color == "#123456"
    assert scanline_legacy.scanline_effect_color2 == "#654321"
    # 旧版默认白对应旧「主题色」口径：保持新默认 theme。
    scanline_theme = style_from_dict(
        {"scanline_effect": "snow", "fx_particle_color_mode": "color"}
    )
    assert scanline_theme.scanline_effect_color_mode == "theme"
    # 双色槽往返。
    dual = style_from_dict(
        style_to_dict(
            Style(fx_particle_color="#40E0FF", fx_particle_color2="#FF69B4")
        )
    )
    assert dual.fx_particle_color == "#40E0FF"
    assert dual.fx_particle_color2 == "#FF69B4"
    # 取色层级往返 + 非法值回退（默认仅实色）。
    assert Style().fx_particle_color_layers == "solid"
    layered = style_from_dict(
        style_to_dict(Style(fx_particle_color_layers="all"))
    )
    assert layered.fx_particle_color_layers == "all"
    bogus = style_to_dict(Style())
    bogus["fx_particle_color_layers"] = "bogus"
    assert style_from_dict(bogus).fx_particle_color_layers == "solid"
    # 非法值回落默认；空串来源名归一 None。
    payload = style_to_dict(Style())
    payload["fx_particle_color_mode"] = "brighten"  # 粒子无此档
    payload["fx_particle_role_name"] = "  "
    payload["anim_fx_color_mode"] = "theme"  # 入退场无主题色档
    payload["scanline_effect_color_mode"] = "brighten"  # 扫字线粒子无亮化档
    degraded = style_from_dict(payload)
    assert degraded.fx_particle_color_mode == "color"
    assert degraded.fx_particle_role_name is None
    assert degraded.anim_fx_color_mode == "sakura"
    assert degraded.scanline_effect_color_mode == "theme"


def test_particle_role_reference_remap_chain():
    """来源改名连带改写；删除连模式一起回退单独颜色（扫字线同款）。"""
    from krok_helper.subtitle_render.domain.models import (
        remap_particle_role_reference,
    )

    style = Style(fx_particle_color_mode="role", fx_particle_role_name="主唱")
    renamed = remap_particle_role_reference(style, {"主唱": "领唱"})
    assert renamed is not None
    assert renamed.fx_particle_role_name == "领唱"
    assert renamed.fx_particle_color_mode == "role"
    deleted = remap_particle_role_reference(style, {"主唱": None})
    assert deleted is not None
    assert deleted.fx_particle_color_mode == "color"
    assert deleted.fx_particle_role_name is None
    # 引用未触及返回 None（调用方跳过样式写回）。
    assert remap_particle_role_reference(style, {"和声": "伴唱"}) is None
    assert remap_particle_role_reference(Style(), {"主唱": None}) is None
    # 入退场目标独立引用：改名同步、删除回退默认颜色档。
    anim_style = Style(anim_fx_color_mode="role", anim_fx_role_name="主唱")
    anim_renamed = remap_particle_role_reference(anim_style, {"主唱": "领唱"})
    assert anim_renamed is not None
    assert anim_renamed.anim_fx_role_name == "领唱"
    assert anim_renamed.anim_fx_color_mode == "role"
    anim_deleted = remap_particle_role_reference(anim_style, {"主唱": None})
    assert anim_deleted is not None
    assert anim_deleted.anim_fx_color_mode == "sakura"
    assert anim_deleted.anim_fx_role_name is None


# ---------------------------------------------------------------------------
# 2026-10 二期：逐字角色解析 + 完整装饰规格（渐变/描边/二重描边 + 极坐标环）
# ---------------------------------------------------------------------------


def _gradient_fill(mode: str, start: str, end: str):
    from krok_helper.subtitle_render.domain.paint import PaintFill

    return PaintFill(
        mode=mode,
        start_color=start,
        end_color=end,
        gradient_stops=[(0, start), (100, end)],
        split_top_color=start,
        split_bottom_color=end,
        split_stops=[(0, start), (100, end)],
    )


def test_particle_paint_spec_follows_each_chars_role():
    """跟随字体逐字取色：同一行内不同角色方案的字符拿到各自的三层规格。"""
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role

    scheme_a = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=_gradient_fill(
                "gradient_horizontal", "#FF8800", "#00FF88"
            ))
        )
    )
    scheme_b = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=_gradient_fill(
                "gradient_vertical", "#FF0000", "#0000FF"
            ))
        )
    )
    style = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="decor",
        karaoke_anim="none",
        custom_style_schemes={"主唱": scheme_a, "和声": scheme_b},
        karaoke_colors=_karaoke_matrix("#111111", "#222222"),
    )
    char_styles = [
        style_for_role(style, "主唱"),
        style_for_role(style, "和声"),
        None,  # 未挂角色的字符：回落行样式
    ]
    windows = [(1200, 1600), (1600, 2000), (2000, 2400)]
    bursts = plan_line_bursts(
        style, 0, 1000, 4000, 3900, windows, char_styles=char_styles
    )
    twinkle = sorted(
        (b for b in bursts if b["kind"] == "twinkle"),
        key=lambda b: b["char_index"],
    )
    assert len(twinkle) == 3
    # 字 0：主唱方案的横向渐变；字 1：和声方案的竖向渐变；字 2：行样式纯色。
    assert twinkle[0]["paint"]["fill"]["mode"] == "gradient_horizontal"
    assert twinkle[1]["paint"]["fill"]["mode"] == "gradient_vertical"
    assert twinkle[2]["paint"]["fill"]["mode"] == "solid"
    assert twinkle[2]["paint"]["fill"]["color"] == "#222222"
    # 实色回退同步按字符解析（burst.color 与规格同源）。
    assert twinkle[0]["color"] == "#7FC344"  # (FF8800+00FF88)/2
    assert twinkle[1]["color"] == "#7F007F"
    assert twinkle[2]["color"] == "#222222"
    # 未提供 char_styles 时（旧调用方）：整体回落行样式。
    fallback = plan_line_bursts(style, 0, 1000, 4000, 3900, windows)
    assert all(
        b["paint"]["fill"]["color"] == "#222222"
        for b in fallback
        if b["kind"] == "twinkle"
    )


def test_particle_solid_layer_keeps_gradient_fill_only():
    """“仅实色” = 仅文字填充层：渐变/图片照样透传，只去掉描边1/描边2/
    装饰；纯 solid 填充才走无 paint 的纯色快路径（2026-10-18 老 BUG）。"""
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
    )

    gradient = _gradient_fill("gradient_horizontal", "#FF8800", "#00FF88")
    style = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="solid",
        karaoke_anim="none",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=4,
        decoration_kind="shadow",
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=gradient),
        ),
    )
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3900, [(1200, 1600)])
    spec = next(b for b in bursts if b["kind"] == "twinkle")["paint"]
    assert spec["fill"]["mode"] == "gradient_horizontal"
    assert spec["fill"]["start_color"] == "#FF8800"
    assert spec["fill"]["end_color"] == "#00FF88"
    assert spec["stroke_width_px"] == 0.0
    assert spec["stroke2_width_px"] == 0.0
    assert "decor" not in spec

    solid_style = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="solid",
        karaoke_anim="none",
        karaoke_colors=_karaoke_matrix("#111111", "#FF8800"),
    )
    solid_bursts = plan_line_bursts(
        solid_style, 0, 1000, 4000, 3900, [(1200, 1600)]
    )
    assert "paint" not in next(
        b for b in solid_bursts if b["kind"] == "twinkle"
    )


def test_particle_paint_spec_stroke_widths_scale_with_source_font():
    """描边/二重描边宽按 粒子尺寸/来源字号 缩放，上限半个粒子边长。"""
    style = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_size_em=0.5,  # 粒子 50px
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="stroke",
        karaoke_anim="none",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=4,
        karaoke_colors=_karaoke_matrix("#000000", "#FFFFFF"),
    )
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3900, [(1200, 1600)])
    spec = next(b for b in bursts if b["kind"] == "twinkle")["paint"]
    assert spec["stroke_width_px"] == pytest.approx(8 * 0.5)
    assert spec["stroke2_width_px"] == pytest.approx(4 * 0.5)
    # 巨描边钳到半个粒子边长。
    huge = Style(
        font_size_px=20,
        sing_fx="twinkle",
        fx_particle_size_em=0.5,  # 粒子 10px，半边长 5px
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="stroke",
        karaoke_anim="none",
        stroke_width_px=40,
        stroke2_enabled=False,
        karaoke_colors=_karaoke_matrix("#000000", "#FFFFFF"),
    )
    capped = plan_line_bursts(huge, 0, 1000, 4000, 3900, [(1200, 1600)])
    assert (
        next(b for b in capped if b["kind"] == "twinkle")["paint"][
            "stroke_width_px"
        ]
        <= 5.0 + 1e-6
    )
    # UseEdge2 关闭：二重描边宽恒 0（N3 语义不回归）。
    off = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="stroke",
        karaoke_anim="none",
        stroke_width_px=8,
        stroke2_enabled=False,
        stroke2_width_px=4,
        karaoke_colors=_karaoke_matrix("#000000", "#FFFFFF"),
    )
    off_spec = next(
        b for b in plan_line_bursts(off, 0, 1000, 4000, 3900, [(1200, 1600)])
        if b["kind"] == "twinkle"
    )["paint"]
    assert off_spec["stroke2_width_px"] == 0.0


def test_particle_paint_spec_image_fill_passes_through():
    """图片填充按位图笔刷透传（两条后端共用 sprite 剪影平铺口径），
    实色仅作缺图回退；取色层级为 solid 时图片也产出规格。"""
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )

    image_fill = PaintFill(mode="image", image_path="x.png")
    style = Style(
        font_size_px=100,
        sing_fx="twinkle",
        fx_particle_color="#ABCDEF",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="decor",
        karaoke_anim="none",
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=image_fill)
        ),
    )
    bursts = plan_line_bursts(style, 0, 1000, 4000, 3900, [(1200, 1600)])
    spec = next(b for b in bursts if b["kind"] == "twinkle")["paint"]
    assert spec["fill"]["mode"] == "image"
    assert spec["fill"]["image_path"] == "x.png"

    # 默认取色层级（solid）下图片同样产出规格（仅实色层没有可用实色）。
    solid_layers_style = replace(style, fx_particle_color_layers="solid")
    solid_bursts = plan_line_bursts(
        solid_layers_style, 0, 1000, 4000, 3900, [(1200, 1600)]
    )
    solid_spec = next(b for b in solid_bursts if b["kind"] == "twinkle")["paint"]
    assert solid_spec["fill"]["mode"] == "image"
    assert solid_spec["stroke_width_px"] == 0.0


def _role_image_scheme(color: str, *, dark_before: str = "#202020"):
    """构造「走字前=近黑实色、走字后=纯色图片」的角色方案：入场时刻
    文字本体尚未走字（before 态近黑），画面上的彩色像素只能来自跟随
    「走字后」图片的入退场粒子。"""
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )

    return SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(
                text=PaintFill(mode="solid", color=dark_before)
            ),
            after=KaraokeColorState(
                text=PaintFill(mode="image", image_path=color)
            ),
        )
    )


def test_ripple_bursts_carry_no_stroke_and_spec_cache_reuses():
    """涟漪光环不带描边（环体发丝线，叠描边显著变粗——2026-10 用户口径）；
    同一「样式 × 角色 × 尺寸」组合的装饰规格全帧复用同一对象（缓存命中）。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        clear_particle_paint_cache,
    )

    clear_particle_paint_cache()
    style = Style(
        font_size_px=64,
        sing_fx="ripple",
        karaoke_anim="none",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="decor",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=4,
        karaoke_colors=_karaoke_matrix("#40E0FF", "#FF5A6F"),
    )
    windows = [(1200, 1600), (1600, 2000)]
    first = plan_line_bursts(style, 0, 1000, 4000, 3900, windows)
    rings = [b for b in first if b["kind"] == "ripple"]
    assert rings, "涟漪 burst 应存在"
    for burst in rings:
        assert burst["paint"]["stroke_width_px"] == 0.0
        assert burst["paint"]["stroke2_width_px"] == 0.0
    # 非涟漪档（twinkle）仍带描边——开关只作用于涟漪。
    twinkle_style = Style(
        font_size_px=64,
        sing_fx="twinkle",
        karaoke_anim="none",
        fx_particle_color_mode="follow_after",
        fx_particle_color_layers="stroke",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=4,
        karaoke_colors=_karaoke_matrix("#40E0FF", "#FF5A6F"),
    )
    twinkle = plan_line_bursts(twinkle_style, 0, 1000, 4000, 3900, windows)
    spec = next(b for b in twinkle if b["kind"] == "twinkle")["paint"]
    assert spec["stroke_width_px"] > 0.0
    assert spec["stroke2_width_px"] > 0.0
    # 缓存 identity：同参数二次规划，spec 与实色对象复用（只烘焙一次）。
    again = plan_line_bursts(style, 0, 1000, 4000, 3900, windows)
    ring_a = next(b for b in first if b["kind"] == "ripple")
    ring_b = next(b for b in again if b["kind"] == "ripple")
    assert ring_a["paint"] is ring_b["paint"]
    assert ring_a["color"] is ring_b["color"] or ring_a["color"] == ring_b["color"]
    # 样式对象更换（编辑后）后缓存不串：新解析、值正确。
    edited = Style(
        font_size_px=64,
        sing_fx="ripple",
        karaoke_anim="none",
        fx_particle_color_mode="follow_after",
        stroke_width_px=8,
        karaoke_colors=_karaoke_matrix("#40E0FF", "#112233"),
    )
    edited_ring = next(
        b
        for b in plan_line_bursts(edited, 0, 1000, 4000, 3900, windows)
        if b["kind"] == "ripple"
    )
    assert edited_ring["color"] == "#112233"
    clear_particle_paint_cache()


def test_entry_exit_sparkle_follows_first_char_role():
    """回归护栏（2026-10 用户实测）：联动开启时行锚点入退场跟随首字符角色。

    逐字角色不进行样式（只有歌手方案进），行锚点 burst（入退场星光）此前
    直接回落行样式 = 全局默认——主文字挂角色 A、唱字跟随正确、入退场却跟
    了全局默认。修复后行锚点取首字符的角色样式（无角色 = 行样式，语义不
    变；与指示灯/音量柱「段首行第一个角色」同款先例）。
    """
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )
    from krok_helper.subtitle_render.engine.fx.particles import (
        clear_particle_paint_cache,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role

    clear_particle_paint_cache()
    role_a = SubtitleStyleScheme(
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(text=PaintFill(mode="solid", color="#40E0FF"))
        )
    )
    style = Style(
        font_size_px=64,
        sing_fx="note",
        entry_anim="sparkle",
        entry_lead_ms=600,
        exit_anim="sparkle",
        exit_fade_ms=600,
        karaoke_anim="none",
        fx_particle_color_mode="follow_after",
        custom_style_schemes={"A": role_a},
        karaoke_colors=KaraokeColors(
            after=KaraokeColorState(
                text=PaintFill(mode="solid", color="#FF5A6F")
            )
        ),
    )
    windows = [(1200, 1600), (1600, 2000), (2000, 2400)]
    char_styles = [style_for_role(style, "A") for _ in windows]
    bursts = plan_line_bursts(
        style, 0, 1000, 4000, 3900, windows, char_styles=char_styles
    )
    note = next(b for b in bursts if b["kind"] == "note")
    # 唱字音符跟随角色 A；入退场星光独立默认档（不再被唱字设置带动）。
    assert note["color"] == "#40E0FF"
    assert {
        b["color"] for b in bursts if b["kind"] == "sparkle"
    } == {"#FFB7C5", "#FFD7E0"}
    followed = plan_line_bursts(
        Style(**{**style.__dict__, "anim_fx_color_mode": "follow_after"}),
        0,
        1000,
        4000,
        3900,
        windows,
        char_styles=char_styles,
    )
    assert next(
        b for b in followed if b["kind"] == "sparkle"
    )["color"] == "#40E0FF"
    # 星光画在主文字前（2026-10 用户复调：背后看不清），音符在前。
    assert next(b for b in followed if b["kind"] == "sparkle")["front"] is True
    assert note["front"] is True
    clear_particle_paint_cache()


# ---------------------------------------------------------------------------
# 2026-10 花瓣（樱花飘落）：入场飘入 / 退场飘散 / 唱字飘动 + 双色随机档。
# ---------------------------------------------------------------------------


def test_plan_line_bursts_petal_entry_exit_sing():
    """花瓣三档规划接线（与音符同构）：错峰、计数、行程与旋钮口径。"""
    style = Style(
        entry_anim="petal",
        entry_lead_ms=600,
        exit_anim="petal",
        exit_fade_ms=600,
        sing_fx="petal",
        fx_particle_count=14,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    # 入场花瓣：整体前移 340ms（20% 寿命）先于文字发射，字内 0~45% 寿命
    # 错峰 + 行级固定伪随机相位（约 0/0.37/0.72 × min(900ms, 55% 寿命)）。
    entry = [b for b in bursts if b["kind"] == "petal" and b["sweep"] == 1]
    assert len(entry) == 6
    expected_entry_starts = (631, 997, 1244)
    for char_index, expected_start in enumerate(expected_entry_starts):
        starts = {
            b["start_ms"] for b in entry if b["char_index"] == char_index
        }
        assert starts == {expected_start}
    assert len({b["start_ms"] for b in entry}) > 1
    assert sorted({b["count"] for b in entry}) == [1, 2]
    assert {b["color"] for b in entry} == {"#FFB7C5", "#FFD7E0"}
    assert all(b["travel_px"] == 0.0 for b in entry)
    assert all(b["end_ms"] == b["start_ms"] + 1700 for b in entry)
    # 退场花瓣：行级伪随机相位（约 0/0.37/0.72 × min(900ms, 55% 寿命)）
    # + 逐字寿命 1200ms；越过显示窗终点，尾奏通道续播。
    exit_petals = [b for b in bursts if b["kind"] == "petal" and b["sweep"] == -1]
    assert len(exit_petals) == 6
    for char_index, expected_start in enumerate((4071, 4348, 4511)):
        starts = {
            b["start_ms"] for b in exit_petals if b["char_index"] == char_index
        }
        assert starts == {expected_start}
    assert len({b["start_ms"] for b in exit_petals}) > 1
    assert all(b["end_ms"] == b["start_ms"] + 1200 for b in exit_petals)
    assert {b["color"] for b in exit_petals} == {"#FFB7C5", "#FFD7E0"}
    # 唱字花瓣：sweep=0、每字 max(3, 14//3)=4 颗、尺寸吃旋钮（40% 字号）。
    sing = [b for b in bursts if b["kind"] == "petal" and b["sweep"] == 0]
    assert len(sing) == 3
    assert all(b["count"] == 4 for b in sing)
    assert sing[0]["start_ms"] in (1200, 1600, 2000)
    assert sing[0]["size_px"] == pytest.approx(100 * 0.40)


def test_petal_trajectory_windows_and_downward_drift():
    """花瓣轨迹：窗口外为空、确定性、三档都单调下沉且**贴近字框**
    （box 比例寻路——星光/音符同约定；初版字号倍数行程出生过高被否）。"""
    base = {
        "kind": "petal", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 900, "count": 6, "seed": 12345,
        "size_px": 30.0, "travel_px": 0.0, "front": True,
    }
    for sweep in (1, -1, 0):
        burst = {**base, "sweep": sweep}
        assert burst_particles_at(burst, -1, 0.0, 0.0, 120.0, 100.0) == []
        assert burst_particles_at(burst, 901, 0.0, 0.0, 120.0, 100.0) == []
        early = burst_particles_at(burst, 500, 0.0, 0.0, 120.0, 100.0)
        again = burst_particles_at(burst, 500, 0.0, 0.0, 120.0, 100.0)
        assert early == again  # 纯时间函数：重放逐位一致
        assert len(early) == 6  # 连续出生窗 0~405ms < 500
        late = burst_particles_at(burst, 700, 0.0, 0.0, 120.0, 100.0)
        for before, after in zip(early, late):
            assert after.y >= before.y  # 无 y 向摇摆项：单调下沉
        # 2026-10-18：透明度前 75% 保持、落到底才收；落点至少到字底
        #（0.42+ box_h），不是过字中线就消失。
        hold = burst_particles_at(burst, 450, 0.0, 0.0, 120.0, 100.0)
        assert hold and min(state.alpha for state in hold) > 0.7
        bottom = burst_particles_at(burst, 899, 0.0, 0.0, 120.0, 100.0)
        if sweep > 0:
            assert bottom and min(state.y for state in bottom) > 35.0
            if sweep < 0:
                # 飘逸随机、**终点向右**：每颗粒子终点在起点右侧（幅度
                # 随机），再叠走字风；整簇随时间右移。
                assert sum(s.x for s in late) > sum(s.x for s in early)
            else:
                # 走字风（2026-10-21）：入场/唱字也必须整体向右后方漂，
                # 不再绕中心点对称摆动——按簇和判方向。
                assert sum(s.x for s in late) > sum(s.x for s in early)
            # 贴近字框：横向在「字宽 + 走字风漂移 + 小扑动」范围内；
            # 纵向 [-0.95, +1.2] box_h（不再飘进行间距）。
            for states in (early, late):
                for state in states:
                    assert 0.0 < state.alpha <= 1.0
                    assert state.size_px > 0.0
                    if sweep < 0:
                        assert -100.0 <= state.x <= 320.0
                    else:
                        assert abs(state.x) <= 150.0
                assert -95.0 <= state.y <= 260.0


def test_petal_two_color_variant_split():
    """双色档：同轨迹拆两条 burst（数量对半、种子错开、各带一实色）；
    2026-10 用户口径：双色系一律实色（单独颜色双槽 / 前后实色 / 樱花粉）。"""
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
        PaintFill,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import solid_fill

    sakura = Style(
        sing_fx="petal",
        fx_particle_color_mode="sakura",
        fx_particle_count=14,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(sakura, 0, 0, 3000, 2900, [(100, 400)])
    petals = [b for b in bursts if b["kind"] == "petal"]
    assert len(petals) == 2
    assert sorted(b["count"] for b in petals) == [2, 2]  # 4 → 2+2
    assert {b["color"] for b in petals} == {"#FFB7C5", "#FFD7E0"}
    assert petals[0]["seed"] != petals[1]["seed"]
    assert all("paint" not in b for b in petals)  # 双色档不带装饰规格
    # 奇数数量：余数归第一条（唱字档数量吃旋钮：9 → 每字 3 → 2+1；
    # 入退场动画粒子走固定樱花粉默认档、与这里独立）。
    odd = Style(
        sing_fx="petal",
        fx_particle_color_mode="sakura",
        fx_particle_count=9,
        font_size_px=100,
        karaoke_anim="none",
    )
    odd_bursts = plan_line_bursts(odd, 0, 0, 3000, 2900, [(100, 400)])
    entry_pair = [b for b in odd_bursts if b["kind"] == "petal"]
    assert sorted(b["count"] for b in entry_pair) == [1, 2]

    # 跟随字体·前后实色：两实色 = 行配色走字前/后「主文字」实色，
    # 不携带装饰规格（渐变折停止色平均）。
    mix = Style(
        sing_fx="petal",
        fx_particle_color_mode="follow_mix",
        karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
        font_size_px=100,
        karaoke_anim="none",
    )
    mix_bursts = plan_line_bursts(mix, 0, 0, 3000, 2900, [(100, 400)])
    mix_petals = [b for b in mix_bursts if b["kind"] == "petal"]
    assert {b["color"] for b in mix_petals} == {"#123456", "#ABCDEF"}
    assert all("paint" not in b for b in mix_petals)
    # 渐变走字后态：仅实色层现在携带**填充渐变规格**（2026-10-18 修复：
    # 仅实色 = 仅文字配色，不是退化成平均实色）；burst.color 仍保留平均
    # 实色作旧渲染端回退。
    gradient = PaintFill(
        mode="gradient_horizontal",
        start_color="#FF0000",
        end_color="#0000FF",
        gradient_stops=[(0, "#FF0000"), (50, "#00FF00"), (100, "#0000FF")],
    )
    grad_style = Style(
        sing_fx="petal",
        fx_particle_color_mode="follow_mix",
        fx_particle_color="#00FF00",
        font_size_px=100,
        karaoke_anim="none",
        karaoke_colors=KaraokeColors(
            before=KaraokeColorState(text=solid_fill("#2468AC")),
            after=KaraokeColorState(text=gradient),
        ),
    )
    grad_bursts = plan_line_bursts(grad_style, 0, 0, 3000, 2900, [(100, 400)])
    grad_petals = [b for b in grad_bursts if b["kind"] == "petal"]
    assert {b["color"] for b in grad_petals} == {"#2468AC", "#555555"}
    before_variant = [b for b in grad_petals if b["color"] == "#2468AC"]
    after_variant = [b for b in grad_petals if b["color"] == "#555555"]
    assert all("paint" not in b for b in before_variant)
    assert after_variant[0]["paint"]["fill"]["mode"] == "gradient_horizontal"
    assert after_variant[0]["paint"]["stroke_width_px"] == 0.0
    assert "decor" not in after_variant[0]["paint"]

    # 单独颜色档·双色槽：恒双色随机混发——颜色二默认白色（白色即颜色
    # 本身，无「未设置」态，2026-10 用户口径：必须设置双色）。
    single = Style(
        sing_fx="petal",
        fx_particle_color="#40E0FF",
        font_size_px=100,
        karaoke_anim="none",
    )
    single_bursts = plan_line_bursts(single, 0, 0, 3000, 2900, [(100, 400)])
    petals = [b for b in single_bursts if b["kind"] == "petal"]
    assert len(petals) == 2
    assert {b["color"] for b in petals} == {"#40E0FF", "#FFFFFF"}
    # 设置颜色二 → 双色随机混发。
    dual = Style(
        sing_fx="petal",
        fx_particle_color="#40E0FF",
        fx_particle_color2="#FF69B4",
        font_size_px=100,
        karaoke_anim="none",
    )
    dual_bursts = plan_line_bursts(dual, 0, 0, 3000, 2900, [(100, 400)])
    dual_petals = [b for b in dual_bursts if b["kind"] == "petal"]
    assert len(dual_petals) == 2
    assert {b["color"] for b in dual_petals} == {"#40E0FF", "#FF69B4"}
    # 两槽同色：折单 burst（观感等价的双色折叠，省一半 burst）。
    same = Style(
        sing_fx="petal",
        fx_particle_color="#40E0FF",
        fx_particle_color2="#40E0FF",
        font_size_px=100,
        karaoke_anim="none",
    )
    same_bursts = plan_line_bursts(same, 0, 0, 3000, 2900, [(100, 400)])
    same_petals = [b for b in same_bursts if b["kind"] == "petal"]
    assert len(same_petals) == 1
    assert same_petals[0]["count"] == 4 and same_petals[0]["color"] == "#40E0FF"


def test_petal_role_mode_pair_but_other_kinds_stay_single():
    """复用配色方案：花瓣取来源走字前/后双色；其余粒子保持走字后单色。"""
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    scheme = SubtitleStyleScheme(
        karaoke_colors=_karaoke_matrix("#000000", "#EE7700")
    )
    style = Style(
        fx_particle_color="#00FF00",
        fx_particle_color_mode="role",
        fx_particle_role_name="主唱",
        custom_style_schemes={"主唱": scheme},
        font_size_px=100,
        karaoke_anim="none",
    )
    from dataclasses import replace as _replace

    petal_style = _replace(style, sing_fx="petal")
    petal_bursts = plan_line_bursts(petal_style, 0, 0, 3000, 2900, [(100, 400)])
    petal_pair = [b for b in petal_bursts if b["kind"] == "petal"]
    assert {b["color"] for b in petal_pair} == {"#000000", "#EE7700"}
    # 花瓣的 role 档 = 来源走字前/后实色双色（不带装饰规格，
    # 与 follow_mix「前后实色」同口径）。
    assert all("paint" not in b for b in petal_pair)
    # 音符在同一 role 模式下保持单色（走字后）——不改既有观感；1:2 造型
    # 权重会拆成 2 条 burst，但每条仍是同一实色。
    note_style = _replace(style, sing_fx="note")
    note_bursts = plan_line_bursts(note_style, 0, 0, 3000, 2900, [(100, 400)])
    notes = [b for b in note_bursts if b["kind"] == "note"]
    assert len(notes) == 2
    assert sorted(b["count"] for b in notes) == [1, 2]
    assert {b["color"] for b in notes} == {"#EE7700"}
    assert {b["sprite"] for b in notes} == {"note", "note_dot"}


# ---------------------------------------------------------------------------
# 2026-10 三期：取色层级（仅实色 / +描边 / +装饰 / 全有，偏好记忆）
# ---------------------------------------------------------------------------


def test_particle_color_layers_trim_source_decor():
    """取色层级四档（2026-10 用户口径）：solid（默认）/ +描边（不加装饰，
    描边栈按方案）/ +装饰（不加描边，仅装饰层）/ 全有（描边栈 + 装饰）。"""
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColorState,
        KaraokeColors,
    )
    from krok_helper.subtitle_render.engine.style.style_semantics import solid_fill

    def _style(layers: str, **extra) -> Style:
        base = dict(
            font_size_px=100,
            sing_fx="twinkle",
            fx_particle_size_em=0.5,  # 粒子 50px → 缩放 0.5
            fx_particle_color_mode="follow_after",
            fx_particle_color_layers=layers,
            karaoke_anim="none",
            stroke_width_px=8,
            stroke2_enabled=True,
            stroke2_width_px=4,
            shadow_offset_x=6,
            shadow_offset_y=4,
            karaoke_colors=KaraokeColors(
                after=KaraokeColorState(text=solid_fill("#FF5A6F"))
            ),
        )
        base.update(extra)
        return Style(**base)

    def _burst(layers: str, **extra) -> dict:
        bursts = plan_line_bursts(
            _style(layers, **extra), 0, 0, 1000, 900, [(0, 400)]
        )
        return next(b for b in bursts if b["kind"] == "twinkle")

    # 默认 = 仅实色：不携带 paint 规格（纯色剪影）。
    assert Style().fx_particle_color_layers == "solid"
    burst = _burst("solid")
    assert "paint" not in burst
    assert burst["color"] == "#FF5A6F"
    # +描边：按方案描边栈（方案启用二重描边 → 一起加），不加装饰。
    spec = _burst("stroke")["paint"]
    assert spec["stroke_width_px"] == pytest.approx(4.0)  # 8 × 0.5
    assert spec["stroke2_width_px"] == pytest.approx(2.0)  # 4 × 0.5
    assert "decor" not in spec
    # 方案未启用二重描边：只加单描边（仍按方案）。
    spec = _burst("stroke", stroke2_enabled=False)["paint"]
    assert spec["stroke_width_px"] == pytest.approx(4.0)
    assert spec["stroke2_width_px"] == 0.0
    # +装饰：不加描边、仅装饰层（默认方案 decoration_kind=shadow → 偏移剪影）。
    spec = _burst("decor")["paint"]
    assert spec["stroke_width_px"] == 0.0
    assert spec["stroke2_width_px"] == 0.0
    assert spec["decor"]["kind"] == "shadow"
    assert spec["decor"]["offset_x_px"] == pytest.approx(3.0)  # 6 × 0.5
    assert spec["decor"]["offset_y_px"] == pytest.approx(2.0)  # 4 × 0.5
    # 全有：描边栈 + 装饰层。
    spec = _burst("all")["paint"]
    assert spec["stroke_width_px"] == pytest.approx(4.0)
    assert spec["stroke2_width_px"] == pytest.approx(2.0)
    assert spec["decor"]["kind"] == "shadow"
    # 装饰随角色方案的 decoration_kind：glow → 半径/浓度（走字后半径）。
    glow_spec = _burst(
        "all",
        decoration_kind="glow",
        glow_after_radius_px=12,
        glow_concentration_level=1,
    )["paint"]
    assert glow_spec["decor"]["kind"] == "glow"
    assert glow_spec["decor"]["radius_px"] == pytest.approx(6.0)  # 12 × 0.5
    assert glow_spec["decor"]["concentration_level"] == 1
    # 走字前档取 before 半径（每态各自的发光半径）。
    before_glow = _burst(
        "decor",
        fx_particle_color_mode="follow_before",
        decoration_kind="glow",
        glow_before_radius_px=10,
        glow_after_radius_px=30,
    )["paint"]
    assert before_glow["decor"]["radius_px"] == pytest.approx(5.0)
    # decoration_kind=none：装饰档不产出装饰（退化为纯色 / 描边栈）。
    none_spec = _burst("decor", decoration_kind="none")["paint"]
    assert "decor" not in none_spec
    assert none_spec["stroke_width_px"] == 0.0
    none_all = _burst("all", decoration_kind="none")["paint"]
    assert "decor" not in none_all
    assert none_all["stroke_width_px"] == pytest.approx(4.0)


def test_particle_color_layers_apply_to_dual_variants():
    """前后各一 / 花瓣复用：双变体各带该态的裁剪规格（层级统一生效）。"""
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    mix = Style(
        font_size_px=100,
        sing_fx="petal",
        fx_particle_color_mode="follow_mix",
        fx_particle_color_layers="all",
        karaoke_anim="none",
        stroke_width_px=8,
        stroke2_enabled=True,
        stroke2_width_px=4,
        karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
    )
    petals = [
        b
        for b in plan_line_bursts(mix, 0, 0, 3000, 2900, [(100, 400)])
        if b["kind"] == "petal"
    ]
    assert len(petals) == 2
    assert all("paint" in b for b in petals)
    assert {b["paint"]["fill"]["color"] for b in petals} == {
        "#123456", "#ABCDEF",
    }
    assert all(b["paint"]["stroke_width_px"] > 0.0 for b in petals)
    assert all(b["paint"]["decor"]["kind"] == "shadow" for b in petals)
    # 默认仅实色档：同一配置不带规格（旧观感）。
    plain = Style(
        font_size_px=100,
        sing_fx="petal",
        fx_particle_color_mode="follow_mix",
        karaoke_anim="none",
        karaoke_colors=_karaoke_matrix("#123456", "#ABCDEF"),
    )
    plain_petals = [
        b
        for b in plan_line_bursts(plain, 0, 0, 3000, 2900, [(100, 400)])
        if b["kind"] == "petal"
    ]
    assert all("paint" not in b for b in plain_petals)
    # 花瓣复用（role）同口径：来源态双变体带完整层级规格。
    scheme = SubtitleStyleScheme(
        karaoke_colors=_karaoke_matrix("#000000", "#EE7700")
    )
    role_style = Style(
        font_size_px=100,
        sing_fx="petal",
        fx_particle_color_mode="role",
        fx_particle_role_name="主唱",
        fx_particle_color_layers="all",
        custom_style_schemes={"主唱": scheme},
        karaoke_anim="none",
        stroke_width_px=8,
    )
    role_petals = [
        b
        for b in plan_line_bursts(role_style, 0, 0, 3000, 2900, [(100, 400)])
        if b["kind"] == "petal"
    ]
    assert all("paint" in b for b in role_petals)
    assert all("decor" in b["paint"] for b in role_petals)


# ---------------------------------------------------------------------------
# 2026-10 雪花（❄ 枝晶 + 匀速慢落 + ruby 锚出生 + 尺寸递减）：
# 入场飘入 / 退场飘散 / 唱字飘动。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("snow_kind", ["snow", "snow_solid"])
def test_plan_line_bursts_snow_entry_exit_sing(snow_kind):
    """雪花两档（·镂空/·实心）规划同源：出入场整行近似同刻 + 逐字
    ±80ms 时间抖动 + 早现晚收/同步晚收时序 + 雪色 + 逐字唱字；两档只差
    kind（决定 sprite）。"""
    style = Style(
        entry_anim=snow_kind,
        entry_lead_ms=600,
        exit_anim=snow_kind,
        exit_fade_ms=600,
        sing_fx=snow_kind,
        fx_particle_count=14,
        font_size_px=100,
        karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    # 入场雪花：整体前移 400ms（20% 寿命）先于文字发射，行级相位 + 每字
    # ±80ms 抖动；每字完整 2000ms 下落窗。
    entry = [b for b in bursts if b["kind"] == snow_kind and b["sweep"] == 1]
    assert len(entry) == 6
    assert {b["start_ms"] for b in entry} == {571, 937, 1184}
    assert len({b["start_ms"] for b in entry}) > 1
    assert {b["end_ms"] for b in entry} == {2571, 2937, 3184}
    assert sorted({b["count"] for b in entry}) == [1, 2]  # 拆雪色双色
    assert {b["color"] for b in entry} == {"#F2F8FF", "#BFDFFF"}
    assert all(b["travel_px"] == 0.0 for b in entry)
    # 退场雪花：落窗同样 2000ms，从显示末前 2s 起飘，逐字 ±80ms
    # 抖动；终点晚于显示末 300ms。
    exit_snow = [b for b in bursts if b["kind"] == snow_kind and b["sweep"] == -1]
    assert len(exit_snow) == 6
    assert {b["start_ms"] for b in exit_snow} == {2471, 2837, 3084}
    assert len({b["start_ms"] for b in exit_snow}) > 1
    assert {b["end_ms"] for b in exit_snow} == {4500}  # 4200 + 300
    assert {b["color"] for b in exit_snow} == {"#F2F8FF", "#BFDFFF"}
    # 唱字雪花：逐字发射（唱字窗起点）、每字 4 颗、尺寸吃旋钮。
    sing = [b for b in bursts if b["kind"] == snow_kind and b["sweep"] == 0]
    assert len(sing) == 3
    assert all(b["count"] == 4 for b in sing)
    assert sing[0]["size_px"] == pytest.approx(100 * 0.40)
    assert sing[0]["end_ms"] - sing[0]["start_ms"] == 1600


@pytest.mark.parametrize("snow_kind", ["snow", "snow_solid"])
def test_snow_default_colors_differ_from_other_kinds(snow_kind):
    """默认双色按 kind：雪花两档=雪白+冰蓝；花瓣与音符等维持樱花粉。"""
    def _sing_colors(kind: str) -> set[str]:
        bursts = plan_line_bursts(
            Style(
                sing_fx=kind,
                fx_particle_color_mode="sakura",
                fx_particle_count=12,
                font_size_px=100,
                karaoke_anim="none",
            ),
            0, 0, 3000, 2900, [(100, 400)],
        )
        return {b["color"] for b in bursts if b["kind"] == kind}

    assert _sing_colors(snow_kind) == {"#F2F8FF", "#BFDFFF"}
    assert _sing_colors("petal") == {"#FFB7C5", "#FFD7E0"}
    assert _sing_colors("twinkle") == {"#FFB7C5", "#FFD7E0"}


@pytest.mark.parametrize("snow_kind", ["snow", "snow_solid"])
def test_snow_trajectory_windows_and_bounds(snow_kind):
    """雪花两档轨迹同源：窗口外空、确定性、单调下沉、ruby 锚出生
    （高于字形顶）；尺寸全程稳定（去掉旧的缩小机制），三档都随走字风
    向右后方漂。"""
    base = {
        "kind": snow_kind, "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1800, "count": 6, "seed": 54321,
        "size_px": 30.0, "travel_px": 0.0, "front": True,
    }
    for sweep in (1, -1, 0):
        burst = {**base, "sweep": sweep}
        assert burst_particles_at(burst, -1, 0.0, 0.0, 120.0, 100.0) == []
        assert burst_particles_at(burst, 1801, 0.0, 0.0, 120.0, 100.0) == []
        early = burst_particles_at(burst, 900, 0.0, 0.0, 120.0, 100.0)
        assert early == burst_particles_at(
            burst, 900, 0.0, 0.0, 120.0, 100.0
        )  # 纯时间函数：重放逐位一致
        assert len(early) == 6  # 连续出生窗 0~810ms < 900
        late = burst_particles_at(burst, 1200, 0.0, 0.0, 120.0, 100.0)
        for before, after in zip(early, late):
            assert after.y >= before.y  # 无 y 向摇摆项：单调下沉
            # 尺寸全程稳定：末段只按速度渐隐（不再随播放缩小）。
            assert after.size_px == pytest.approx(before.size_px)
        # 2026-10-21 走字风：三档（飘入/飘散/唱字）都必须整体向右后方
        # 漂，而不是绕中心点的对称摆动——按簇和判方向。
        assert sum(s.x for s in late) > sum(s.x for s in early)
        # 连续出生（AE Box emitter）：进出场早期已有粒子，且整批在 t=900
        # 全部出生后纵向高度被拉开，不再同一高度整块出现；唱字档仍按
        # 字窗逐字触发，不做这个高度铺开。
        top = burst_particles_at(burst, 150, 0.0, 0.0, 120.0, 100.0)
        assert top
        if sweep != 0:
            early_y = [s.y for s in early]
            assert max(early_y) - min(early_y) > 40.0
        for states in (early, late):
            for state in states:
                assert 0.0 < state.alpha <= 1.0
                assert state.size_px > 0.0
                if sweep < 0:
                    assert -80.0 <= state.x <= 260.0
                else:
                    assert abs(state.x) <= 140.0  # 字框 + 走字风 + 小扑动
                assert -95.0 <= state.y <= 260.0
        if sweep > 0:
            # 飘入落到**字底或更低**：末期整簇已沉到字底附近（慢雪，
            # 1800ms 落程；不再过字中线就消失）。
            bottom = burst_particles_at(
                burst, 1790, 0.0, 0.0, 120.0, 100.0
            )
            assert bottom and min(s.y for s in bottom) > 40.0
        # 透明度前 78% 保持：1400ms 时（p≈0.8）仍清晰可见。
            hold = burst_particles_at(burst, 1000, 0.0, 0.0, 120.0, 100.0)
            assert hold and min(s.alpha for s in hold) > 0.5


def _sprite_loops(commands):
    """把 sprite path_commands 拆成闭合环（每个 M 起一环）。"""
    loops = []
    for command in commands:
        if command[0] == "M":
            loops.append([(float(command[1]), float(command[2]))])
        elif command[0] == "L":
            loops[-1].append((float(command[1]), float(command[2])))
    return loops


def _sprite_loop_area(points):
    """鞋带公式（逆时针为正）。"""
    total = 0.0
    for i in range(len(points)):
        x0, y0 = points[i]
        x1, y1 = points[(i + 1) % len(points)]
        total += x0 * y1 - x1 * y0
    return total * 0.5


def _sprite_loop_contains(point, polygon):
    """射线交叉计数：点是否在（可能凹的）简单多边形内。"""
    x, y = point
    inside = False
    for i in range(len(polygon)):
        x0, y0 = polygon[i]
        x1, y1 = polygon[(i + 1) % len(polygon)]
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def _sprite_loop_intersections(loops):
    """严格自交叠/环间交叠计数（1e-9 容差；共享端点与共线贴边不误报）。"""

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def sign(value):
        return 0 if abs(value) < 1e-9 else (1 if value > 0 else -1)

    segments = [
        (loop[i], loop[(i + 1) % len(loop)])
        for loop in loops
        for i in range(len(loop))
    ]
    hits = 0
    for i in range(len(segments)):
        p1, p2 = segments[i]
        for j in range(i + 1, len(segments)):
            p3, p4 = segments[j]
            if (
                sign(cross(p3, p4, p1)) * sign(cross(p3, p4, p2)) < 0
                and sign(cross(p1, p2, p3)) * sign(cross(p1, p2, p4)) < 0
            ):
                hits += 1
    return hits


def test_union_outline_overlapping_squares():
    """并集例程：重叠方块 → 单环，L 形顶点、面积精确、无自交叠。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        _union_outline,
    )

    def square(x0, y0, x1, y1):
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    loops = _union_outline(
        [square(0.0, 0.0, 10.0, 10.0), square(5.0, 5.0, 15.0, 15.0)]
    )
    assert len(loops) == 1
    assert len(loops[0]) == 8  # 4+4 顶点，重叠角两交点
    assert abs(_sprite_loop_area(loops[0]) - 175.0) < 1e-6
    assert _sprite_loop_intersections(loops) == 0


def test_union_outline_frame_gives_opposite_wound_hole():
    """并集例程：四边条围成回字形 → 外环 CCW + 洞环 CW（even-odd 与 winding
    都呈回字形，与 ring sprite 同款约定）。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        _union_outline,
    )

    loops = _union_outline(
        [
            [(-8.0, 6.0), (8.0, 6.0), (8.0, 10.0), (-8.0, 10.0)],
            [(-8.0, -10.0), (8.0, -10.0), (8.0, -6.0), (-8.0, -6.0)],
            [(-10.0, -8.0), (-6.0, -8.0), (-6.0, 8.0), (-10.0, 8.0)],
            [(6.0, -8.0), (10.0, -8.0), (10.0, 8.0), (6.0, 8.0)],
        ]
    )
    assert len(loops) == 2
    areas = sorted(_sprite_loop_area(loop) for loop in loops)
    # 洞 12×12；外环 20×20 减去四角 2×2 的阶梯缺口（刻意错位，避免共线重边）。
    assert abs(areas[0] + 144.0) < 1e-6  # 洞环 CW
    assert abs(areas[1] - 384.0) < 1e-6  # 外环 CCW
    assert _sprite_loop_intersections(loops) == 0


def test_snow_solid_and_hollow_plan_identically():
    """·实心/·镂空两档除 kind（决定 sprite）外规划完全一致：同一轨迹、
    配色与时序，差分只在 sprite。"""
    def plan(kind: str):
        style = Style(
            entry_anim=kind, entry_lead_ms=600, exit_anim=kind,
            exit_fade_ms=600, sing_fx=kind, fx_particle_count=14,
            font_size_px=100, karaoke_anim="none",
        )
        return plan_line_bursts(
            style, 0, 1000, 4200, 4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )

    hollow = plan("snow")
    solid = plan("snow_solid")
    assert len(hollow) == len(solid) > 0
    for one, other in zip(hollow, solid):
        assert (one["kind"], other["kind"]) == ("snow", "snow_solid")
        assert {k: v for k, v in one.items() if k != "kind"} == {
            k: v for k, v in other.items() if k != "kind"
        }


@pytest.mark.parametrize("sing_kind", ["petal", "snow", "snow_solid", "heart", "flame"])
def test_petal_and_snow_sing_particles_skip_whitespace(sing_kind):
    """空格例外（旧粒子口径）对花瓣/雪花同样成立：空格字符不发射唱字
    粒子（无走字内容），出入场粒子仍整行逐字参与（含空格位）。"""
    style = Style(
        sing_fx=sing_kind,
        entry_anim=sing_kind,
        entry_lead_ms=600,
        karaoke_anim="none",
    )
    # 「あ い」中间是空格：3 个字符窗。
    windows = [(1200, 1600), (1600, 2000), (2000, 2400)]
    visible = [True, False, True]
    bursts = plan_line_bursts(
        style, 0, 1000, 4000, 3900, windows, char_visible=visible
    )
    # 音符族（note/heart）与火焰族三档 sweep 全 0（原地出生型），唱字/
    # 入场按「起点是否落在唱字窗内」区分；花瓣/雪花族按 sweep 区分。
    if sing_kind == "flame":
        # 火焰 v3 拆四层色阶（flame/flame_alt），且出入场时长/簇数现在
        # 跟随时长旋钮、起点还带固定偏移表——直接分两次规划，避免用
        # 时间集合区分唱字/入场。
        flame_kinds = ("flame", "flame_alt")
        sing_bursts = plan_line_bursts(
            Style(sing_fx="flame", karaoke_anim="none"),
            0, 1000, 4000, 3900, windows, char_visible=visible,
        )
        sing = [b for b in sing_bursts if b["kind"] in flame_kinds]
        entry_bursts = plan_line_bursts(
            Style(entry_anim="flame", entry_lead_ms=600, karaoke_anim="none"),
            0, 1000, 4000, 3900, windows, char_visible=visible,
        )
        entry = [b for b in entry_bursts if b["kind"] in flame_kinds]
        assert not any(b["char_index"] == 1 for b in sing)
        assert {b["char_index"] for b in sing} == {0, 2}
        assert {b["char_index"] for b in entry} == {0, 1, 2}
        return
    if sing_kind in ("note", "heart"):
        sing = [b for b in bursts if b["kind"] == sing_kind
                and b["start_ms"] in (1200, 2000)]
        entry = [b for b in bursts if b["kind"] == sing_kind
                 and b["start_ms"] not in (1200, 2000)]
    else:
        sing = [b for b in bursts if b["kind"] == sing_kind and b["sweep"] == 0]
        entry = [b for b in bursts if b["kind"] == sing_kind and b["sweep"] == 1]
    # 空格（1600 起）不发射唱字粒子；可见字按造型权重拆条（默认单独颜色
    # 双白折叠单 burst——唱字粒子不吃固定默认档）。
    assert 1600 not in [b["start_ms"] for b in sing]
    assert sorted({b["start_ms"] for b in sing}) == [1200, 2000]
    if sing_kind == "note":
        # 1:2 权重 → 唱字每字 2 条；出入场再拆双色 → 3 条/字。
        assert sorted(b["char_index"] for b in sing) == [0, 0, 2, 2]
        assert sorted(b["char_index"] for b in entry) == [
            0, 0, 0, 1, 1, 1, 2, 2, 2,
        ]
    elif sing_kind == "heart":
        # 爱心只有原始心形 → 唱字每字 1 条；出入场固定双色拆成 2 条/字。
        assert sorted(b["char_index"] for b in sing) == [0, 2]
        assert sorted(b["char_index"] for b in entry) == [0, 0, 1, 1, 2, 2]
    else:
        # 花瓣/雪花入场仍按整行逐字（3 字 × 固定档双色拆分，含空格位）。
        assert sorted(b["char_index"] for b in entry) == [0, 0, 1, 1, 2, 2]


def test_heart_plans_follow_note_timing_with_single_shape():
    """爱心三档与音符共用时序编排（逐字相位/窗口/行程同款），但造型族
    按用户口径收敛：爱心只保留原始心形，音符按 1:2 拆八分/附点。"""
    def plan(kind: str):
        style = Style(
            entry_anim=kind, entry_lead_ms=600, exit_anim=kind,
            exit_fade_ms=600, sing_fx=kind, fx_particle_count=14,
            font_size_px=100, karaoke_anim="none",
        )
        return plan_line_bursts(
            style, 0, 1000, 4200, 4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )

    note = plan("note")
    heart = plan("heart")
    assert note and heart

    def per_char(bursts, kind):
        rows = {}
        for b in bursts:
            if b["kind"] != kind:
                continue
            rows.setdefault(b["char_index"], []).append(
                (b["start_ms"], b["end_ms"], b["size_px"], b["travel_px"])
            )
        return {
            char: sorted(set(values)) for char, values in rows.items()
        }

    note_rows = per_char(note, "note")
    heart_rows = per_char(heart, "heart")
    # 同一字符的起点/终点/尺寸/行程完全一致（只有造型与颗数不同）。
    assert note_rows.keys() == heart_rows.keys()
    for char_index in note_rows:
        assert note_rows[char_index] == heart_rows[char_index], char_index

    # 音符：唱字每字 1 颗八分 + 2 颗附点（1:2），只有两种造型。
    note_bursts = [b for b in note if b["kind"] == "note"]
    for char_index, window_start in enumerate((1200, 1600, 2000)):
        sing_counts = sorted(
            b["count"] for b in note_bursts
            if b["char_index"] == char_index
            and b["start_ms"] == window_start
        )
        assert sing_counts == [1, 2], char_index
    assert {b["sprite"] for b in note_bursts} == {"note", "note_dot"}
    # 爱心：每字 3 颗、单一原始心形（出入场拆双色时按 2+1 分发）。
    heart_bursts = [b for b in heart if b["kind"] == "heart"]
    assert {b["sprite"] for b in heart_bursts} == {"heart"}
    for char_index, window_start in enumerate((1200, 1600, 2000)):
        sing_counts = [
            b["count"] for b in heart_bursts
            if b["char_index"] == char_index
            and b["start_ms"] == window_start
        ]
        assert sing_counts == [3], char_index
        entry_total = sum(
            b["count"] for b in heart_bursts
            if b["char_index"] == char_index and b["start_ms"] < 1200
        )
        exit_total = sum(
            b["count"] for b in heart_bursts
            if b["char_index"] == char_index and b["start_ms"] > 3000
        )
        assert entry_total == exit_total == 3, char_index

    heart_all = [b for b in heart]
    # 出入场固定默认档双色：正红 + 浅粉（canvify 情人节表 Classic Valentine
    # Red/Blush Pink）；唱字不吃固定默认档（默认单独颜色=白，与音符同口径）。
    window_starts = {1200, 1600, 2000}
    anim_colors = {
        b["color"] for b in heart_all if b["start_ms"] not in window_starts
    }
    assert anim_colors == {"#E63946", "#F9C2D1"}


def test_heart_default_colors_differ_from_other_kinds():
    """默认双色按 kind：爱心=正红+浅粉；雪花=雪色；音符=樱花粉。"""

    def _sing_colors(kind: str) -> set[str]:
        bursts = plan_line_bursts(
            Style(
                sing_fx=kind,
                fx_particle_color_mode="sakura",
                fx_particle_count=12,
                font_size_px=100,
                karaoke_anim="none",
            ),
            0, 0, 3000, 2900, [(100, 400)],
        )
        return {b["color"] for b in bursts if b["kind"] == kind}

    assert _sing_colors("heart") == {"#E63946", "#F9C2D1"}
    assert _sing_colors("note") == {"#FFB7C5", "#FFD7E0"}


def test_heart_trajectory_identical_to_note():
    """轨迹同构：同参数下 heart 与 note 的求值器输出逐位一致（纯克隆，
    只有 sprite 不同——渲染期按 kind 取表）。"""
    base = {
        "kind": "note", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 900, "count": 6, "seed": 777,
        "size_px": 30.0, "travel_px": 54.0, "front": True, "sweep": 0,
    }
    for t in (120, 300, 600):
        note = burst_particles_at(base, t, 0.0, 0.0, 120.0, 100.0)
        heart = burst_particles_at(
            {**base, "kind": "heart"}, t, 0.0, 0.0, 120.0, 100.0
        )
        assert len(note) == len(heart)
        for a, b in zip(note, heart):
            assert (a.x, a.y, a.rotation_deg, a.size_px, a.alpha) == (
                b.x, b.y, b.rotation_deg, b.size_px, b.alpha
            )
        # 音符族语义：上升（y 随时间减小）+ 摆动。
        early = burst_particles_at(base, 150, 0.0, 0.0, 120.0, 100.0)
        late = burst_particles_at(base, 800, 0.0, 0.0, 120.0, 100.0)
        for a, b in zip(early, late):
            assert b.y < a.y


def test_entry_exit_particle_emission_decoupled_from_duration_knob():
    """2026-10 分离口径：粒子发射恒按标准速率——「入场/退场动画时长」
    旋钮（120ms~3000ms 全档位）不再改变粒子窗口；短旋钮下退场粒子越过
    显示窗终点完整播放；尾端淘汰界直接取规划 burst 的最大终点。"""
    def windows(exit_fade_ms: int):
        style = Style(
            entry_anim="note", entry_lead_ms=600,
            exit_anim="note", exit_fade_ms=exit_fade_ms,
            font_size_px=100, karaoke_anim="none",
        )
        bursts = plan_line_bursts(
            style, 0, 1000, 4200, 4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )
        entry = sorted(
            (b["char_index"], b["start_ms"], b["end_ms"])
            for b in bursts
            if b["kind"] == "note" and b["start_ms"] < 1500
        )
        exit_ = sorted(
            (b["char_index"], b["start_ms"], b["end_ms"])
            for b in bursts
            if b["kind"] == "note" and b["start_ms"] >= 3000
        )
        return entry, exit_

    baseline_entry, baseline_exit = windows(600)
    # 逐字行级相位（固定 20 数表 × 350ms）+ ±80ms 抖动：每字 3 条造型
    # 预设 burst 共享起点，起点不再严格按字符序等差错峰。
    for char_index in range(3):
        rows = [row for row in baseline_entry if row[0] == char_index]
        assert len(rows) == 3
        expected = (
            1000
            + round(350 * FALL_LINE_PHASES[char_index])
            + CHAR_TIME_OFFSETS_MS[char_index]
        )
        assert {row[1] for row in rows} == {expected}
        assert all(row[2] == row[1] + 800 for row in rows)
    assert len({row[1] for row in baseline_entry}) > 1
    for char_index in range(3):
        rows = [row for row in baseline_exit if row[0] == char_index]
        assert len(rows) == 3
        expected = (
            4100
            + round(350 * FALL_LINE_PHASES[char_index])
            + CHAR_TIME_OFFSETS_MS[char_index]
        )
        assert {row[1] for row in rows} == {expected}
        assert all(row[2] == row[1] + 800 for row in rows)
    # 发射窗口与时长旋钮完全解耦（各档位逐字段相等）。
    for fade in (120, 300, 600, 1200, 3000):
        entry, exit_ = windows(fade)
        assert entry == baseline_entry, fade
        assert exit_ == baseline_exit, fade
    # 末字终点越过显示窗终点（4200）——完整播放口径。
    assert max(row[2] for row in baseline_exit) > 4200
    # 尾端助手与规划同源：直接取规划 burst 的最大终点（不是保守解析式）。
    note_style = Style(
        entry_anim="note", entry_lead_ms=600,
        exit_anim="note", exit_fade_ms=600,
        font_size_px=100, karaoke_anim="none",
    )
    note_windows = [(1200, 1600), (1600, 2000), (2000, 3000)]
    note_bursts = plan_line_bursts(note_style, 0, 1000, 4200, 4100, note_windows)
    assert line_particle_tail_end_ms(
        note_style, 0, 1000, 4200, 4100, note_windows
    ) == max(b["end_ms"] for b in note_bursts)
    assert line_particle_tail_end_ms(
        Style(exit_anim="fade", karaoke_anim="none"), 0, 1000, 4200, 4100,
        note_windows,
    ) is None


def _bright_pixels(img) -> int:
    n = 0
    for y in range(0, img.height(), 3):
        for x in range(0, img.width(), 3):
            c = img.pixelColor(x, y)
            if c.red() > 40 or c.green() > 40:
                n += 1
    return n


def test_flame_plans_shape_presets_and_impact():
    """火焰规划：同簇四层用四种不同火形、下一簇轮换；点燃/熄灭叠火球、
    白闪、冲击环与飞散火星。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        FLAME_BODY_SHAPES,
        FLAME_CORE_SHAPES,
    )

    style = Style(
        entry_anim="flame", entry_lead_ms=600,
        exit_anim="flame", exit_fade_ms=600,
        sing_fx="flame", fx_particle_count=14,
        font_size_px=100, karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4700, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    fire = [b for b in bursts if b["kind"] in ("flame", "flame_alt")]
    assert {b["sprite"] for b in fire} == set(
        FLAME_BODY_SHAPES
    ) | set(FLAME_CORE_SHAPES)
    # 同一簇（同 start + char）四层四形，不重复。
    for char_index, start in {
        (b["char_index"], b["start_ms"]) for b in fire
    }:
        at = [
            b for b in fire
            if b["char_index"] == char_index and b["start_ms"] == start
        ]
        assert len(at) == 4
        assert len({b["sprite"] for b in at}) == 4

    fireball = [b for b in bursts if b["kind"] == "fireball"]
    flash = [b for b in bursts if b["kind"] == "flash"]
    wave = [b for b in bursts if b["kind"] == "shockwave"]
    spark = [b for b in bursts if b["kind"] == "spark"]
    # 冲击火星（入/退 × 3 字 × 双色）与唱字火星（每簇一撮，emit_x 标记）。
    impact_spark = [b for b in spark if "emit_x" not in b]
    sing_spark = [b for b in spark if "emit_x" in b]
    assert len(fireball) == 12  # 入/退 × 3 字 × 2 色
    assert len(flash) == len(wave) == 6
    assert len(impact_spark) == 12
    assert sing_spark
    # 唱字火星 5 颗拆双色 → 3+2；冲击火星 10 颗拆 5+5。
    assert sorted({b["count"] for b in sing_spark}) == [2, 3]
    assert sorted({b["count"] for b in impact_spark}) == [5]
    spark = impact_spark
    assert all(b["front"] for b in fireball)
    assert all(b["front"] for b in flash)
    assert all(not b["front"] for b in wave)
    assert all(b["front"] for b in spark)
    assert {b["color"] for b in flash} == {"#FFF3C4"}
    assert {b["sprite"] for b in fireball} <= set(FLAME_BODY_SHAPES)
    # 每条冲击都对应一个火流簇起点（冲击不会凭空出现）。
    fire_starts = {b["start_ms"] for b in fire}
    impact_starts = {b["start_ms"] for b in fireball + flash + wave + spark}
    assert impact_starts <= fire_starts


def test_flame_impact_trajectories():
    """火球膨胀、白闪衰减、冲击环扩散、火星向外飞散并下坠。"""
    fireball = {
        "kind": "fireball", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 260, "count": 6, "seed": 91,
        "size_px": 60.0, "travel_px": 30.0, "front": True, "sweep": 0,
    }
    early = burst_particles_at(fireball, 40, 0.0, 0.0, 120.0, 100.0)
    late = burst_particles_at(fireball, 200, 0.0, 0.0, 120.0, 100.0)
    assert early and late
    assert sum(p.size_px for p in late) > sum(p.size_px for p in early)
    assert burst_particles_at(fireball, 261, 0.0, 0.0, 120.0, 100.0) == []

    flash = {
        "kind": "flash", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 110, "count": 1, "seed": 7,
        "size_px": 120.0, "travel_px": 0.0, "front": True, "sweep": 0,
    }
    one = burst_particles_at(flash, 10, 0.0, 0.0, 120.0, 100.0)[0]
    two = burst_particles_at(flash, 90, 0.0, 0.0, 120.0, 100.0)[0]
    assert two.size_px > one.size_px
    assert two.alpha < one.alpha

    wave = {
        "kind": "shockwave", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 240, "count": 1, "seed": 11,
        "size_px": 100.0, "travel_px": 0.0, "front": False, "sweep": 0,
    }
    first = burst_particles_at(wave, 30, 0.0, 0.0, 120.0, 100.0)[0]
    last = burst_particles_at(wave, 210, 0.0, 0.0, 120.0, 100.0)[0]
    assert last.size_px > first.size_px * 1.5
    assert last.alpha < first.alpha

    spark = {
        "kind": "spark", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 380, "count": 10, "seed": 23,
        "size_px": 8.0, "travel_px": 100.0, "front": True, "sweep": 0,
    }
    early_spark = burst_particles_at(spark, 80, 0.0, 0.0, 120.0, 100.0)
    late_spark = burst_particles_at(spark, 320, 0.0, 0.0, 120.0, 100.0)
    assert early_spark and late_spark
    assert max(
        abs(p.x) + abs(p.y) for p in late_spark
    ) > max(abs(p.x) + abs(p.y) for p in early_spark)
    assert burst_particles_at(spark, 381, 0.0, 0.0, 120.0, 100.0) == []


def test_flame_plans_duration_driven_entry_exit_and_sing():
    """火焰 v3 规划（2026-10-18 用户口径更新）：火粒总长跟随出入场
    时长；文字全部出现/消失后只留 FLAME_TAIL_MS 短尾；四层色阶、
    背光/余烬/灰烬仍在；唱字按字长持续喷发。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        CHAR_TIME_OFFSETS_MS,
        FLAME_TAIL_MS,
    )

    fire_kinds = ("flame", "flame_alt")

    def plan(*, fade=600, entry_lead=600):
        style = Style(
            entry_anim="flame", entry_lead_ms=entry_lead,
            exit_anim="flame", exit_fade_ms=fade,
            sing_fx="none", font_size_px=100, karaoke_anim="none",
        )
        return plan_line_bursts(
            style,
            0,
            1000,
            4100 + fade,
            4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )

    # 入场：时长 600 → 3 簇/字、每字 32 颗；火在文字全部出现后 260ms
    # 熄灭。
    from krok_helper.subtitle_render.engine.fx.particles import (
        FLAME_PUFF_OFFSETS,
        FLAME_PUFF_SCALES,
        flame_puff_start_ms,
    )

    def puff_starts(
        base, char_index, spread, puff_ms, puffs, seed_offset,
        *, line_offset=True,
    ):
        char_start = base + round(spread * FALL_LINE_PHASES[char_index])
        if line_offset:
            char_start += CHAR_TIME_OFFSETS_MS[char_index]
        return sorted(
            flame_puff_start_ms(
                char_start, char_index, puff, puff_ms, seed_offset
            )
            for puff in range(puffs)
        )

    def puff_jitter_index(char_index, puff, seed_offset):
        return (char_index * 5 + puff + seed_offset) % len(FLAME_PUFF_OFFSETS)

    bursts = plan(fade=600, entry_lead=600)
    entry_fire_end = 1000 + 600 + FLAME_TAIL_MS
    entry = [b for b in bursts if b["kind"] in fire_kinds and b["start_ms"] < 3000]
    assert len(entry) == 3 * 3 * 4  # 字 × 簇 × 层
    expected_entry_sizes = set()
    expected_entry_travels = set()
    layer_sizes = (1.00, 0.88, 0.70, 0.50)
    layer_travels = (1.00, 0.94, 0.88, 0.80)
    for char_index in range(3):
        starts = sorted({
            b["start_ms"] for b in entry if b["char_index"] == char_index
        })
        assert starts == puff_starts(1000, char_index, 350, 200, 3, 16)
        per_char = [
            b for b in entry if b["char_index"] == char_index
        ]
        assert sum(b["count"] for b in per_char) == 32
        assert max(b["end_ms"] for b in per_char) == entry_fire_end
        for puff in range(3):
            scale = FLAME_PUFF_SCALES[
                (char_index * 3 + puff + 16) % len(FLAME_PUFF_SCALES)
            ]
            travel_scale = 0.92 + 0.16 * (
                (puff_jitter_index(char_index, puff, 16) % 5) / 4.0
            )
            for size_factor, travel_factor in zip(
                layer_sizes, layer_travels
            ):
                expected_entry_sizes.add(
                    round(42.0 * scale * size_factor, 2)
                )
                expected_entry_travels.add(
                    round(142.8 * travel_scale * travel_factor, 2)
                )
    # 每簇 4 层 = 2 主火团 + 2 细长焰芯（同一起点的四层四形）。
    for char_index, start in {
        (b["char_index"], b["start_ms"]) for b in entry
    }:
        at = [
            b for b in entry
            if b["char_index"] == char_index and b["start_ms"] == start
        ]
        assert len(at) == 4
        assert [b["kind"] for b in at].count("flame") == 2
        assert [b["kind"] for b in at].count("flame_alt") == 2
    # 四层色阶 + 尺寸/行程递减（逐簇尺寸/行程另有固定表抖动）。
    assert {b["color"] for b in entry} == {
        "#FF6B1A", "#FFA31A", "#FFD24A", "#FFF7D6",
    }
    assert {round(float(b["size_px"]), 2) for b in entry} == expected_entry_sizes
    assert {round(float(b["travel_px"]), 2) for b in entry} == expected_entry_travels
    # 入场时长翻倍 → 数量/簇数同比放大，短尾仍固定 260ms。
    longer = plan(fade=600, entry_lead=1200)
    longer_entry = [
        b for b in longer if b["kind"] in fire_kinds and b["start_ms"] < 3000
    ]
    longer_counts = [
        sum(
            b["count"]
            for b in longer_entry
            if b["char_index"] == char_index
        )
        for char_index in range(3)
    ]
    # 尾字第 5 簇越过短尾会被裁掉，因此允许 52~64；总量仍明显大于
    # 600ms 档（3×32）。
    assert all(52 <= count <= 64 for count in longer_counts)
    assert sum(longer_counts) > 3 * 32
    for char_index in range(3):
        per_char = [
            b for b in longer_entry if b["char_index"] == char_index
        ]
        assert len({b["start_ms"] for b in per_char}) in (4, 5)  # 5 簇/裁尾
        assert max(b["end_ms"] for b in per_char) == 1000 + 1200 + FLAME_TAIL_MS

    # 退场：总长跟随 fade；文字全部消失后 260ms 熄灭；各伴生层不越过短尾。
    for fade in (120, 600, 3000):
        bursts = plan(fade=fade, entry_lead=600)
        fire_end = 4100 + fade + FLAME_TAIL_MS
        flame = [
            b for b in bursts
            if b["kind"] in fire_kinds and b["start_ms"] >= 3000
        ]
        assert flame
        assert max(b["end_ms"] for b in flame) == fire_end
        assert all(b["end_ms"] <= fire_end for b in flame)
        for char_index in range(3):
            per_char = [b for b in flame if b["char_index"] == char_index]
            assert per_char  # 每个字都至少烧到短尾
        ash = [b for b in bursts if b["kind"] == "ash"]
        assert ash and all(b["end_ms"] <= fire_end for b in ash)
        assert {b["color"] for b in ash} == {"#9C9C9C", "#555555"}
        assert all(b["size_px"] == pytest.approx(14.0) for b in ash)
        assert all(b["travel_px"] == 0.0 for b in ash)
        glows = [
            b for b in bursts
            if b["kind"] == "flame_glow" and b["start_ms"] >= 3000
        ]
        assert glows and all(b["end_ms"] <= fire_end for b in glows)
        assert all(b["front"] is False for b in glows)
        assert all(b["size_px"] == pytest.approx(42.0 * 2.8) for b in glows)
        embers = [
            b for b in bursts
            if b["kind"] == "ember" and b["start_ms"] >= 3000
        ]
        assert embers and all(b["end_ms"] <= fire_end for b in embers)
        assert {b["color"] for b in embers} == {"#FFD873", "#FF7A1A"}
        assert all(b["size_px"] == pytest.approx(42.0 * 0.20) for b in embers)
        assert all(b["front"] is True for b in embers)

    # 唱字：按字长持续喷发。400ms 字 = 2 簇；1000ms 字 = 4 簇。
    sing_style = Style(
        sing_fx="flame", fx_particle_count=14,
        font_size_px=100, karaoke_anim="none",
    )
    sing = [
        b for b in plan_line_bursts(
            sing_style, 0, 1000, 4200, 4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )
        if b["kind"] in fire_kinds
    ]
    for char_index, base, puffs, puff_ms in (
        (0, 1200, 2, 200),
        (1, 1600, 2, 200),
        (2, 2000, 4, 250),
    ):
        starts = sorted({
            b["start_ms"] for b in sing if b["char_index"] == char_index
        })
        assert starts == puff_starts(
            base, char_index, 0, puff_ms, puffs, 7, line_offset=False
        ), char_index
    per_char_counts = {
        char_index: sum(
            b["count"] for b in sing if b["char_index"] == char_index
        )
        for char_index in range(3)
    }
    assert per_char_counts == {0: 16, 1: 16, 2: 32}
    assert {b["color"] for b in sing} == {
        "#FF6B1A", "#FFA31A", "#FFD24A", "#FFF7D6",
    }
    # 唱字火团尺寸 = 基准 48 × 唱字缩放 0.6（比原长火焰小 40%）× 逐簇尺寸
    # 倍数 × 四层色阶倍数。
    expected_sing_sizes = set()
    sing_puffs = {
        0: (1200, 2, 200),
        1: (1600, 2, 200),
        2: (2000, 4, 250),
    }
    for char_index, (_base, puffs, _puff_ms) in sing_puffs.items():
        for puff in range(puffs):
            scale = FLAME_PUFF_SCALES[
                (char_index * 3 + puff + 7) % len(FLAME_PUFF_SCALES)
            ]
            for size_factor in layer_sizes:
                expected_sing_sizes.add(
                    round(48.0 * 0.6 * scale * size_factor, 2)
                )
    sing_sizes = sorted({round(float(b["size_px"]), 2) for b in sing})
    assert set(sing_sizes) == expected_sing_sizes
    assert len([b for b in plan_line_bursts(
        sing_style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    ) if b["kind"] == "flame_glow"]) == 8
    assert len([b for b in plan_line_bursts(
        sing_style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    ) if b["kind"] == "ember"]) == 16


def test_flame_trajectory_rises_grows_then_cools():
    """火焰 v3 轨迹：单调上升（加速 p^1.35）、尺寸快涨后冷却收缩、
    速度拉伸（越升越窄越长）、快显长灭、确定性。"""
    base = {
        "kind": "flame", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1100, "count": 1, "seed": 4242,
        "size_px": 40.0, "travel_px": 136.0, "front": True, "sweep": 0,
    }
    at_200 = burst_particles_at(base, 200, 0.0, 0.0, 120.0, 100.0)[0]
    at_400 = burst_particles_at(base, 400, 0.0, 0.0, 120.0, 100.0)[0]
    at_800 = burst_particles_at(base, 800, 0.0, 0.0, 120.0, 100.0)[0]
    assert at_200 == burst_particles_at(base, 200, 0.0, 0.0, 120.0, 100.0)[0]
    assert at_400.y < at_200.y  # 上升
    assert at_200.y < 100.0  # 200ms 仍在字框下半部附近
    assert at_800.y < at_400.y
    assert at_400.size_px > at_200.size_px  # 快涨
    assert at_800.size_px < at_400.size_px  # 冷却收缩
    assert at_400.stretch_y > at_200.stretch_y  # 越长
    assert at_800.stretch_y > at_400.stretch_y
    assert at_400.stretch_x < at_200.stretch_x  # 越窄
    assert at_800.stretch_x < at_400.stretch_x
    for state in (at_200, at_400, at_800):
        assert 0.0 < state.alpha <= 1.0
    assert burst_particles_at(base, -1, 0.0, 0.0, 120.0, 100.0) == []
    assert burst_particles_at(base, 1101, 0.0, 0.0, 120.0, 100.0) == []
    # flame_alt 与主火团同一条运动学（只有 sprite 不同）。
    alt = {**base, "kind": "flame_alt"}
    for t in (200, 400, 800):
        main = burst_particles_at(base, t, 0.0, 0.0, 120.0, 100.0)
        other = burst_particles_at(alt, t, 0.0, 0.0, 120.0, 100.0)
        assert main == other


def test_ember_trajectory_rises_twinkles_and_shrinks():
    """余烬：快速上蹿、横向漂移、边升边缩小、闪烁衰减。"""
    base = {
        "kind": "ember", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1300, "count": 8, "seed": 777,
        "size_px": 8.0, "travel_px": 100.0, "front": True, "sweep": 0,
    }
    early = burst_particles_at(base, 300, 0.0, 0.0, 120.0, 100.0)
    late = burst_particles_at(base, 900, 0.0, 0.0, 120.0, 100.0)
    assert len(early) > 0 and len(late) > 0
    assert min(p.y for p in late) < min(p.y for p in early)
    for state in early + late:
        assert 0.0 < state.alpha <= 1.0
        assert state.stretch_x == pytest.approx(1.0)
        assert state.stretch_y == pytest.approx(1.0)
    assert burst_particles_at(base, 1301, 0.0, 0.0, 120.0, 100.0) == []


def test_ash_trajectory_falls_shrinks_and_fades():
    """灰烬轨迹：飘落（y 随时间增大）、边落边缩小、快显长灭。"""
    base = {
        "kind": "ash", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 950, "count": 6, "seed": 777,
        "size_px": 22.0, "travel_px": 0.0, "front": True, "sweep": 0,
    }
    early = burst_particles_at(base, 200, 0.0, 0.0, 120.0, 100.0)
    late = burst_particles_at(base, 800, 0.0, 0.0, 120.0, 100.0)
    assert len(early) > 0
    for a, b in zip(early, late):
        assert b.y > a.y  # 飘落（灰烬下坠，区别于火焰上升）
        assert b.size_px < a.size_px  # 边落边缩小
    for state in early + late:
        assert 0.0 < state.alpha <= 1.0
    assert burst_particles_at(base, -1, 0.0, 0.0, 120.0, 100.0) == []
    assert burst_particles_at(base, 951, 0.0, 0.0, 120.0, 100.0) == []


# ---------------------------------------------------------------------------
# 2026-10 羽毛（AE 漂浮表达式）与闪电（AE Advanced Lightning）：
# 入场 / 退场 / 唱字三档，sprite 契约、规划时序与双端共用轨迹公式。
# ---------------------------------------------------------------------------


def _sprite_outline_points(commands):
    """sprite 命令的轮廓顶点（含贝塞尔/二次曲线的端点）。"""
    points = []
    for command in commands:
        if command[0] in {"M", "L"}:
            points.append((float(command[1]), float(command[2])))
        elif command[0] == "C":
            points.append((float(command[5]), float(command[6])))
        elif command[0] == "Q":
            points.append((float(command[3]), float(command[4])))
    return points


def test_plan_feather_entry_exit_sing():
    """羽毛三档：固定标准窗（3 颗/字）、白+暖米白双色、1700ms 慢落；
    退场尾奏终点覆盖完整寿命 + 逐字偏移。"""
    style = Style(
        entry_anim="feather", entry_lead_ms=600,
        exit_anim="feather", exit_fade_ms=600,
        sing_fx="feather", fx_particle_count=14,
        font_size_px=100, karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    entry = [b for b in bursts if b["sweep"] == 1]
    assert len(entry) == 6  # 3 字 × 2 色变体
    assert {b["start_ms"] for b in entry} == {631, 997, 1244}
    assert {b["end_ms"] for b in entry} == {2331, 2697, 2944}
    assert {b["color"] for b in entry} == {"#FFFFFF", "#FFF1D6"}
    assert sorted({b["count"] for b in entry}) == [1, 2]  # 3 颗拆双色
    assert all(b["size_px"] == 40.0 for b in entry)

    exit_bursts = [b for b in bursts if b["sweep"] == -1]
    assert len(exit_bursts) == 6
    assert {b["start_ms"] for b in exit_bursts} == {4071, 4437, 4684}
    assert {b["end_ms"] for b in exit_bursts} == {5771, 6137, 6384}

    sing = [b for b in bursts if b["sweep"] == 0]
    assert len(sing) == 3
    assert [b["start_ms"] for b in sing] == [1200, 1600, 2000]
    assert all(b["count"] == 4 for b in sing)
    assert all(b["end_ms"] - b["start_ms"] == 1700 for b in sing)
    # 尾端淘汰界 = 规划 burst 的最大终点（与 GPU 扫描行 bursts 同源）。
    assert line_particle_tail_end_ms(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    ) == max(b["end_ms"] for b in bursts) == 6384


def test_plan_lightning_entry_exit_sing():
    """闪电三档：每字窗口多次重击、核心前置 + 放大暗色辉光垫后，位置
    由同一 seed/公式决定；唱字窗口随字长延伸（上限 1.2s）。"""
    style = Style(
        entry_anim="lightning", entry_lead_ms=600,
        exit_anim="lightning", exit_fade_ms=600,
        sing_fx="lightning", fx_particle_count=14,
        font_size_px=100, karaoke_anim="none",
    )
    bursts = plan_line_bursts(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    )
    core = [b for b in bursts if b["kind"] == "lightning"]
    glow = [b for b in bursts if b["kind"] == "lightning_glow"]
    # 每字 3 套 bolt 预设 × 2 色变体：入/退各 18、唱字 12（单颗组不拆色）。
    assert len(core) == len(glow) == 48
    assert all(b["front"] for b in core)
    assert all(not b["front"] for b in glow)
    assert {b["color"] for b in core} == {"#FFF7D6", "#FFD24A"}  # 黄白默认
    assert {b["sprite"] for b in core} == {"bolt", "bolt_b", "bolt_c"}

    entry_core = [
        b for b in core
        if b["end_ms"] - b["start_ms"] == 520 and b["start_ms"] < 3000
    ]
    # 逐字起点 = 350ms 行级相位（FALL_LINE_PHASES）× 350 + 逐字抖动。
    assert {b["start_ms"] for b in entry_core} == {971, 1134, 1188}
    assert {b["end_ms"] for b in entry_core} == {1491, 1654, 1708}
    assert {
        round(float(b["size_px"]), 2) for b in entry_core
    } == {104.96, 128.0, 156.16}  # 三套 bolt 的三档尺寸
    # 7 次重击拆 3 套预设（3/2/2），再各拆双色 → 每字 6 条、合计 7 颗。
    for start in {b["start_ms"] for b in entry_core}:
        at = [b for b in entry_core if b["start_ms"] == start]
        assert len(at) == 6
        assert sum(b["count"] for b in at) == 7
        assert {b["sprite"] for b in at} == {"bolt", "bolt_b", "bolt_c"}

    glow_by_seed = {
        b["seed"]: b
        for b in glow
        if b["end_ms"] - b["start_ms"] == 520 and b["start_ms"] < 3000
    }
    for burst in entry_core:
        twin = glow_by_seed[burst["seed"]]
        assert twin["size_px"] == pytest.approx(burst["size_px"] * 1.35)
        assert twin["count"] == burst["count"]
        assert twin["start_ms"] == burst["start_ms"]
        assert twin["end_ms"] == burst["end_ms"]
        assert twin["sprite"] == burst["sprite"]

    exit_core = [
        b for b in core
        if b["end_ms"] - b["start_ms"] == 520 and b["start_ms"] >= 3000
    ]
    assert {b["start_ms"] for b in exit_core} == {4071, 4234, 4288}
    assert {b["end_ms"] for b in exit_core} == {4591, 4754, 4808}

    sing_core = [b for b in core if b["end_ms"] - b["start_ms"] != 520]
    assert all("sing_energy_layer" not in b for b in entry_core + exit_core)
    assert {b["sing_energy_layer"] for b in sing_core} == {0, 1, 2, 4}
    assert [b.get("sing_energy_layer") for b in core] == [b.get("sing_energy_layer") for b in glow]
    assert {b["start_ms"] for b in sing_core} == {1200, 1600, 2000}
    lifetimes = {
        b["start_ms"]: b["end_ms"] - b["start_ms"] for b in sing_core
    }
    assert lifetimes == {1200: 400, 1600: 400, 2000: 1000}
    for start in {b["start_ms"] for b in sing_core}:
        at = [b for b in sing_core if b["start_ms"] == start]
        assert len(at) == 4  # 4 颗拆 3 套预设；单颗组不拆双色
        assert sum(b["count"] for b in at) == 4

    # 出入场落雷冲击：每字一次白闪/冲击环，火花拆双色。
    flash = [b for b in bursts if b["kind"] == "flash"]
    wave = [b for b in bursts if b["kind"] == "shockwave"]
    spark = [b for b in bursts if b["kind"] == "spark"]
    assert len(flash) == len(wave) == 6  # 入/退 × 3 字
    assert len(spark) == 12  # 入/退 × 3 字 × 2 色
    assert all(b["front"] for b in flash)
    assert all(not b["front"] for b in wave)
    assert all(b["front"] for b in spark)
    assert {b["color"] for b in flash} == {"#FFF7D6"}
    assert {b["color"] for b in wave} == {"#FFD24A"}
    assert {b["color"] for b in spark} == {"#FFF7D6", "#FFB300"}
    assert line_particle_tail_end_ms(
        style, 0, 1000, 4200, 4100,
        [(1200, 1600), (1600, 2000), (2000, 3000)],
    ) == max(b["end_ms"] for b in bursts)


def test_feather_trajectory_bounds_and_flutter():
    """羽毛轨迹：窗口外空、确定性；入场单调下落到底（≥字底），横向
    钟摆 + 羽片压扁（stretch_x ∈ [0.55,1]），前 80% 不透明度保持。"""
    burst = {
        "kind": "feather", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1700, "count": 6, "seed": 24680,
        "size_px": 40.0, "travel_px": 0.0, "front": True, "sweep": 1,
    }
    assert burst_particles_at(burst, -1, 0.0, 0.0, 120.0, 100.0) == []
    assert burst_particles_at(burst, 1701, 0.0, 0.0, 120.0, 100.0) == []
    early = burst_particles_at(burst, 850, 0.0, 0.0, 120.0, 100.0)
    assert early == burst_particles_at(burst, 850, 0.0, 0.0, 120.0, 100.0)
    late = burst_particles_at(burst, 1300, 0.0, 0.0, 120.0, 100.0)
    assert len(early) == len(late) == 6
    for before, after in zip(early, late):
        assert after.y > before.y  # 入场单调下落
        assert 0.55 <= before.stretch_x <= 1.0
        assert 0.55 <= after.stretch_x <= 1.0
    assert max(s.y for s in late) > 30.0  # 已有一部分接近字底
    hold = burst_particles_at(burst, 1300, 0.0, 0.0, 120.0, 100.0)
    inside = [s for s in hold if s.y < 40.0]
    assert inside and min(s.alpha for s in inside) > 0.5
    for state in early + late:
        assert 0.0 < state.alpha <= 1.0
        assert state.size_px > 0.0


def test_lightning_core_and_glow_share_trajectory():
    """核心 bolt 与辉光副本：同 seed/时间下位置、旋转、尺寸比例逐颗
    重合；辉光透明度 = 核心 × 0.22（只差亮度，不会错位）。"""
    core_burst = {
        "kind": "lightning", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 520, "count": 6, "seed": 13579,
        "size_px": 128.0, "travel_px": 0.0, "front": True, "sweep": 0,
    }
    glow_burst = {
        **core_burst, "kind": "lightning_glow", "size_px": 172.8,
        "front": False,
    }
    assert burst_particles_at(core_burst, 521, 0.0, 0.0, 120.0, 100.0) == []
    sampled = False
    for t_ms in (80, 160, 240, 320, 400):
        core = burst_particles_at(core_burst, t_ms, 0.0, 0.0, 120.0, 100.0)
        glow = burst_particles_at(glow_burst, t_ms, 0.0, 0.0, 120.0, 100.0)
        assert len(core) == len(glow)
        for one, two in zip(core, glow):
            assert two.x == pytest.approx(one.x)
            assert two.y == pytest.approx(one.y)
            assert two.rotation_deg == pytest.approx(one.rotation_deg)
            assert two.size_px == pytest.approx(one.size_px * 1.35)
            assert two.alpha == pytest.approx(one.alpha * 0.22)
            assert 0.0 < one.alpha <= 1.0
            sampled = True
    assert sampled


def test_falling_effects_drift_right_all_phases():
    """走字风（2026-10-21 用户口径）：雪花/花瓣/羽毛在飘入、飘散、唱字
    三档都必须整体向右后方漂移，而不是绕中心点对称来回摆。"""
    cases = (
        ("petal", 900, 500, 850),
        ("snow", 1800, 900, 1700),
        ("feather", 1700, 850, 1600),
    )
    for kind, life, early_ms, late_ms in cases:
        for sweep in (1, -1, 0):
            burst = {
                "kind": kind, "anchor": "char", "char_index": 0,
                "start_ms": 0, "end_ms": life, "count": 6,
                "seed": 2468, "size_px": 30.0, "travel_px": 0.0,
                "front": True, "sweep": sweep,
            }
            early = burst_particles_at(
                burst, early_ms, 0.0, 0.0, 120.0, 100.0
            )
            late = burst_particles_at(
                burst, late_ms, 0.0, 0.0, 120.0, 100.0
            )
            assert early and late, (kind, sweep)
            assert sum(s.x for s in late) > sum(s.x for s in early) + 10.0, (
                kind,
                sweep,
            )
            # AE 景深：随机尺寸要拉开到约 2.5~3×，形成远小近大的层次。
            sizes = [s.size_px for s in late]
            assert max(sizes) / min(sizes) > 2.0, (kind, sweep)


def test_falling_particles_move_from_birth_and_exit_spawns_upper():
    """下落粒子从出生到死亡都在运动（无静止起手）；退场主要从字的中
    上部生成（不再大部分从字底）；雪花最大尺寸收敛。"""
    cases = (("petal", 900), ("snow", 1500), ("feather", 1700))
    for kind, life in cases:
        for sweep in (1, -1, 0):
            burst = {
                "kind": kind, "anchor": "char", "char_index": 0,
                "start_ms": 0, "end_ms": life, "count": 1,
                "seed": 1234, "size_px": 40.0, "travel_px": 0.0,
                "front": True, "sweep": sweep,
            }
            first = None
            for t_ms in range(0, life, 10):
                states = burst_particles_at(
                    burst, t_ms, 0.0, 0.0, 120.0, 100.0
                )
                if states:
                    first = (t_ms, states[0])
                    break
            assert first is not None, (kind, sweep)
            t0, state0 = first
            later = burst_particles_at(
                burst, min(t0 + 40, life - 1), 0.0, 0.0, 120.0, 100.0
            )
            assert later, (kind, sweep)
            state1 = later[0]
            moved = abs(state1.x - state0.x) + abs(state1.y - state0.y)
            assert moved > 1.5, (kind, sweep, moved)

    # 退场起始高度：大部分在字的中上部（y<0），最高不超过 +0.4 box_h。
    for kind in ("petal", "snow", "feather"):
        burst = {
            "kind": kind, "anchor": "char", "char_index": 0,
            "start_ms": 0, "end_ms": 1800, "count": 40, "seed": 98765,
            "size_px": 40.0, "travel_px": 0.0, "front": True, "sweep": -1,
        }
        states = burst_particles_at(burst, 80, 0.0, 0.0, 120.0, 100.0)
        assert states
        assert sum(1 for s in states if s.y < 0.0) >= sum(
            1 for s in states if s.y >= 0.0
        ), kind
        assert max(s.y for s in states) < 40.0, kind

    # 雪花尺寸收敛：最大档不超过 base 的 ~1.2×（用户口径：默认/最大
    # 雪花的尺寸有点过大）。
    snow = {
        "kind": "snow", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 1500, "count": 30, "seed": 24680,
        "size_px": 40.0, "travel_px": 0.0, "front": True, "sweep": 1,
    }
    states = burst_particles_at(snow, 500, 0.0, 0.0, 120.0, 100.0)
    assert states
    assert max(s.size_px for s in states) <= 55.0


def test_falling_entry_particles_start_at_spawn_height():
    """入场粒子不做轨迹预滚：burst 起点仍在各自的生成高度（文字上方），
    不会一出生就出现在轨迹 20% 处。提前量由「文字渐显延后」实现，见
    test_falling_entry_text_fade_starts_after_particles。"""
    for kind, life in (("petal", 1500), ("snow", 1500), ("feather", 1700)):
        entry = {
            "kind": kind, "anchor": "char", "char_index": 0,
            "start_ms": 0, "end_ms": life, "count": 20, "seed": 2468,
            "size_px": 30.0, "travel_px": 0.0, "front": True, "sweep": 1,
        }
        born = burst_particles_at(entry, 30, 0.0, 0.0, 120.0, 100.0)
        assert born, kind
        # 出生 30ms 时最早一批粒子刚从生成高度出发，仍在字框上方。
        assert max(s.y for s in born) < 0.0, kind
        later = burst_particles_at(entry, 900, 0.0, 0.0, 120.0, 100.0)
        assert later and max(s.y for s in later) > max(s.y for s in born), kind


def test_falling_velocity_converges_to_zero_at_landing():
    """汇聚式下落曲线：初速 0.2、先加速，接近落点减速到 0；落点速度
    为 0，便于按速度渐隐。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        _fall_progress,
    )

    def speed(p: float) -> float:
        step = 0.002
        return (_fall_progress(p + step) - _fall_progress(p)) / step

    v_start = speed(0.0)
    v_mid = speed(0.5)
    v_end = speed(0.998)
    assert v_start == pytest.approx(0.2, abs=0.02)
    assert v_mid > v_start
    assert v_end < v_mid
    assert v_end < 0.05
    assert _fall_progress(0.0) == pytest.approx(0.0)
    assert _fall_progress(1.0) == pytest.approx(1.0)


def test_falling_speed_fade_follows_velocity():
    """末段透明度随速度衰减：速度越低越透明，落点速度 0 → α=0。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        _fall_speed_fade,
    )

    assert _fall_speed_fade(0.3) == pytest.approx(1.0)
    assert _fall_speed_fade(0.55) == pytest.approx(1.0)
    values = [_fall_speed_fade(p) for p in (0.65, 0.75, 0.85, 0.95, 1.0)]
    assert all(b <= a + 1e-9 for a, b in zip(values, values[1:]))
    assert values[-1] == pytest.approx(0.0)
    assert values[-2] < 0.5
    # 真实 burst 到寿命末端全部透明，不会在字底堆出可见粒子。
    for kind, life in (("petal", 1500), ("snow", 1500), ("feather", 1700)):
        burst = {
            "kind": kind, "anchor": "char", "char_index": 0,
            "start_ms": 0, "end_ms": life, "count": 40, "seed": 98765,
            "size_px": 30.0, "travel_px": 0.0, "front": True, "sweep": 1,
        }
        states = burst_particles_at(
            burst, life - 1, 0.0, 0.0, 120.0, 100.0
        )
        assert states
        assert max(s.alpha for s in states) <= 0.05, kind


def test_falling_converges_to_bottom_but_fades_out():
    """恢复向字底汇聚的旧观感，但落点速度趋近 0 时透明度也趋近 0，
    不会在底部堆着；末期位置在字底附近、alpha 已接近 0。"""
    for kind, life in (("petal", 1500), ("snow", 1500), ("feather", 1700)):
        burst = {
            "kind": kind, "anchor": "char", "char_index": 0,
            "start_ms": 0, "end_ms": life, "count": 40, "seed": 54321,
            "size_px": 30.0, "travel_px": 0.0, "front": True, "sweep": 1,
        }
        states = burst_particles_at(
            burst, life - 1, 0.0, 0.0, 120.0, 100.0
        )
        assert states
        ys = [s.y for s in states]
        assert min(ys) > 25.0, kind  # 已汇聚到字底附近
        assert max(ys) < 90.0, kind
        assert max(s.alpha for s in states) <= 0.05, kind


def test_falling_sing_speed_is_independent_of_wipe_speed():
    """2026-10-23 用户口径：唱字下落速度必须是常量，不受 wipe 字速影响。

    快/慢字窗下，同一字、同一 seed 的粒子寿命与轨迹逐位一致；快速字窗
    只收敛逐字颗数（保持每秒粒子量，避免快速段落变成密集下砸），不改变
    下落速度。唱字档寿命同步放慢到入场级（花瓣 1500 / 雪花 1600 /
    羽毛 1700）。
    """
    from krok_helper.subtitle_render.engine.fx.particles import (
        FEATHER_LIFE_MS,
        PETAL_LIFE_MS,
        SNOW_LIFE_MS,
        fall_sing_per_char,
    )

    assert PETAL_LIFE_MS >= 1500
    assert SNOW_LIFE_MS >= 1500
    assert FEATHER_LIFE_MS >= 1500
    assert fall_sing_per_char(14, 0) == 0
    assert fall_sing_per_char(14, 80) < fall_sing_per_char(14, 600)

    fast_windows = [(0, 80), (80, 160), (160, 900)]
    slow_windows = [(0, 600), (600, 1200), (1200, 2400)]
    for kind, life in (
        ("petal", PETAL_LIFE_MS),
        ("snow", SNOW_LIFE_MS),
        ("feather", FEATHER_LIFE_MS),
    ):
        def plan(windows):
            return [
                b for b in plan_line_bursts(
                    Style(
                        sing_fx=kind, fx_particle_count=14,
                        font_size_px=100, karaoke_anim="none",
                    ),
                    0, 0, 3000, 2900, windows,
                )
                if b["kind"] == kind and b["char_index"] == 0
            ]

        fast = sorted(plan(fast_windows), key=lambda b: b["start_ms"])
        slow = sorted(plan(slow_windows), key=lambda b: b["start_ms"])
        assert fast and slow
        f0, s0 = fast[0], slow[0]
        assert f0["start_ms"] == s0["start_ms"] == 0
        assert f0["end_ms"] - f0["start_ms"] == life
        assert s0["end_ms"] - s0["start_ms"] == life
        # 快速字窗颗数更少（每秒密度收敛），但速度不变。
        assert f0["count"] < s0["count"], kind

        def first_fast(t_ms):
            states = burst_particles_at(
                f0, t_ms, 0.0, 0.0, 120.0, 100.0
            )
            assert states
            return states[0]

        def first_slow(t_ms):
            states = burst_particles_at(
                s0, t_ms, 0.0, 0.0, 120.0, 100.0
            )
            assert states
            return states[0]

        t1, t2 = int(life * 0.40), int(life * 0.50)
        f1, f2 = first_fast(t1), first_fast(t2)
        s1, s2 = first_slow(t1), first_slow(t2)
        assert f1.y == pytest.approx(s1.y, abs=1e-9)
        assert f2.y == pytest.approx(s2.y, abs=1e-9)
        # 同一时间差内的位移（下落速度）一致。
        assert (f2.y - f1.y) == pytest.approx(s2.y - s1.y, abs=1e-9)


def test_falling_depth_slot_varies_across_chars():
    """序列扰动：每字最大尺寸粒子的横向位置不能固定在同一点。"""
    for kind in ("petal", "snow", "feather"):
        style = Style(
            entry_anim=kind, entry_lead_ms=600, sing_fx="none",
            font_size_px=100, karaoke_anim="none",
            fx_particle_color_mode="sakura",
        )
        bursts = plan_line_bursts(
            style, 0, 1000, 4200, 4100,
            [(1200, 1600), (1600, 2000), (2000, 3000)],
        )
        xs = []
        for char_index in range(3):
            states = []
            for burst in bursts:
                if burst["char_index"] == char_index and burst["sweep"] == 1:
                    states += burst_particles_at(
                        burst, 2000, 0.0, 0.0, 120.0, 100.0
                    )
            if states:
                xs.append(max(states, key=lambda s: s.size_px).x)
        assert len(xs) >= 2, kind
        assert max(xs) - min(xs) > 5.0, (kind, xs)


def test_lightning_growth_anchors_top_or_bottom():
    """闪电生长（AE Trim Paths / Direction 关键帧）：单次放电内 stretch_y
    从 0.18 拉到 1.10，且顶端（向下劈）或底端（向上劈）在生长过程中
    固定不动，读作 bolt 逐段劈出而不是整根闪现。"""
    burst = {
        "kind": "lightning", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 520, "count": 1, "seed": 13579,
        "size_px": 128.0, "travel_px": 0.0, "front": True, "sweep": 0,
        "sprite": "bolt",
    }
    samples = []
    for t_ms in range(0, 521, 10):
        states = burst_particles_at(burst, t_ms, 0.0, 0.0, 120.0, 100.0)
        if states:
            samples.append(states[0])
    assert len(samples) >= 4
    stretches = [s.stretch_y for s in samples]
    assert min(stretches) < 0.35
    assert max(stretches) > 1.05
    assert all(b >= a - 1e-9 for a, b in zip(stretches, stretches[1:]))
    assert all(s.stretch_x == pytest.approx(1.15) for s in samples)
    # 顶端/底端锚定：两种方向之一必须全程不动（容差 1e-6）。
    tops = [s.y - s.size_px * s.stretch_y / 2.0 for s in samples]
    bottoms = [s.y + s.size_px * s.stretch_y / 2.0 for s in samples]
    top_fixed = max(tops) - min(tops) < 1e-6
    bottom_fixed = max(bottoms) - min(bottoms) < 1e-6
    assert top_fixed or bottom_fixed


# ---------------------------------------------------------------------------
# 2026-10-22「粒子特效实现经验」落地：多 sprite 预设 / 尺寸与出生点解耦 /
# 首颗立即出生 / 落雷簇状重击 / 火簇抖动。
# ---------------------------------------------------------------------------


def _flatten_sprite_points(commands, samples=14):
    """把 M/L/C/Q 命令离散成多边形顶点（每个 M 起一段，Z 结束）。"""
    loops = []
    current = (0.0, 0.0)

    def push(point):
        if not loops:
            return
        if not loops[-1] or (
            abs(point[0] - loops[-1][-1][0]) > 1e-6
            or abs(point[1] - loops[-1][-1][1]) > 1e-6
        ):
            loops[-1].append(point)

    for command in commands:
        kind = command[0]
        if kind == "M":
            loops.append([])
            current = (float(command[1]), float(command[2]))
            push(current)
        elif kind == "L":
            current = (float(command[1]), float(command[2]))
            push(current)
        elif kind == "C":
            p0 = current
            p1 = (float(command[1]), float(command[2]))
            p2 = (float(command[3]), float(command[4]))
            p3 = (float(command[5]), float(command[6]))
            for step in range(1, samples + 1):
                t = step / samples
                mt = 1.0 - t
                push((
                    mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0]
                    + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
                    mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1]
                    + 3 * mt * t * t * p2[1] + t ** 3 * p3[1],
                ))
            current = p3
        elif kind == "Q":
            p0 = current
            p1 = (float(command[1]), float(command[2]))
            p2 = (float(command[3]), float(command[4]))
            for step in range(1, samples + 1):
                t = step / samples
                mt = 1.0 - t
                push((
                    mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
                    mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1],
                ))
            current = p2
    for loop in loops:
        if (
            len(loop) > 1
            and abs(loop[0][0] - loop[-1][0]) <= 1e-6
            and abs(loop[0][1] - loop[-1][1]) <= 1e-6
        ):
            loop.pop()
    return loops


def test_note_shape_weights_one_to_two_and_single_heart():
    """用户口径：音符只留八分/附点、按 1:2 出现；爱心只保留原始心形。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        HEART_SHAPE_PRESETS,
        NOTE_SHAPE_PRESETS,
        NOTE_SHAPE_WEIGHTS,
    )

    assert NOTE_SHAPE_PRESETS == ("note", "note_dot")
    assert NOTE_SHAPE_WEIGHTS == (1, 2)
    assert HEART_SHAPE_PRESETS == ("heart",)

    windows = [(100 * index, 100 * index + 80) for index in range(12)]

    def plan(kind: str):
        return [
            b for b in plan_line_bursts(
                Style(
                    sing_fx=kind,
                    fx_particle_color_mode="color",
                    font_size_px=100,
                    karaoke_anim="none",
                ),
                0, 0, 2000, 1900, windows,
            )
            if b["kind"] == kind
        ]

    notes = plan("note")
    # 每个字 1 颗八分 + 2 颗附点；整行累计 1:2。
    for char_index in range(12):
        counts = sorted(
            b["count"] for b in notes if b["char_index"] == char_index
        )
        assert counts == [1, 2], char_index
    assert sum(
        b["count"] for b in notes if b["sprite"] == "note"
    ) * 2 == sum(
        b["count"] for b in notes if b["sprite"] == "note_dot"
    )

    hearts = plan("heart")
    assert {b["sprite"] for b in hearts} == {"heart"}
    for char_index in range(12):
        assert sum(
            b["count"] for b in hearts if b["char_index"] == char_index
        ) == 3


def test_flame_sing_adds_smoke_sparks_and_wipes_across_char():
    """走字火焰按 AE 多系统方案加厚：烟层 + 飞散火星 + 逐簇横向扫描；
    出入场火焰保持原样（无烟/无火星、无 emit_x、sweep 仍为 0）。
    走字火焰整体比原长火焰小 40%（用户口径：不能遮住走字）。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        FLAME_SING_SIZE_SCALE,
    )

    assert FLAME_SING_SIZE_SCALE == 0.6
    windows = [(1200, 1600), (1600, 2000), (2000, 3000)]
    sing_bursts = plan_line_bursts(
        Style(
            sing_fx="flame", fx_particle_count=14,
            font_size_px=100, karaoke_anim="none",
        ),
        0, 1000, 4200, 4100, windows,
    )
    entry_bursts = plan_line_bursts(
        Style(
            entry_anim="flame", entry_lead_ms=600, font_size_px=100,
            karaoke_anim="none",
        ),
        0, 1000, 4200, 4100, windows,
    )

    smoke = [b for b in sing_bursts if b["kind"] == "smoke"]
    sparks = [b for b in sing_bursts if b["kind"] == "spark"]
    flames = [
        b for b in sing_bursts if b["kind"] in ("flame", "flame_alt")
    ]
    assert smoke and sparks and flames
    assert all("sing_energy_layer" not in b for b in entry_bursts)
    assert all("sing_energy_layer" in b for b in sing_bursts)
    assert {b["sing_energy_layer"] for b in flames} == {0, 1, 2, 3}
    # 烟只在唱字档出现；出入场的 spark 仍是原有冲击火星（count=10）。
    assert not [b for b in entry_bursts if b["kind"] == "smoke"]
    entry_sparks = [b for b in entry_bursts if b["kind"] == "spark"]
    assert entry_sparks
    assert all(b["count"] == 5 for b in entry_sparks)
    assert all("emit_x" not in b for b in entry_sparks)
    assert sorted({b["count"] for b in sparks}) == [2, 3]
    assert all(b["front"] is False for b in smoke)
    assert all(b["front"] is True for b in sparks)

    # 唱字火粒标 sweep=2（求值器切唱字运动学）；出入场仍为 0。
    assert all(b["sweep"] == 2 for b in flames)
    assert all(
        b["sweep"] == 0
        for b in entry_bursts if b["kind"] in ("flame", "flame_alt")
    )

    # 同一字的 emit_x 随簇左→右扫过；出入场不带 emit_x。
    for char_index in range(3):
        emit_x = [
            b["emit_x"] for b in flames
            if b["char_index"] == char_index
        ]
        assert len(set(emit_x)) > 1
        assert min(emit_x) < 0.0 < max(emit_x)
        assert all(-0.5 <= value <= 0.5 for value in emit_x)
    assert all(
        "emit_x" not in b or b["emit_x"] == 0.0
        for b in entry_bursts
    )

    # 唱字火焰比之前更密（48 上限、每簇至少 8 颗的预算）。
    per_char = {
        char_index: sum(
            b["count"] for b in flames if b["char_index"] == char_index
        )
        for char_index in range(3)
    }
    assert per_char == {0: 16, 1: 16, 2: 32}


def test_note_heart_first_particle_immediate_and_size_decoupled():
    """首颗粒子立即出生（AE Box emitter 口径）；尺寸档与横向出生点
    解耦——最大那颗不再永远偏向同一侧。"""
    burst = {
        "kind": "note", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 800, "count": 3, "seed": 12345,
        "size_px": 40.0, "travel_px": 72.0, "front": True, "sweep": 0,
    }
    first = burst_particles_at(burst, 1, 0.0, 0.0, 120.0, 100.0)
    assert len(first) == 1  # i == 0 立即出生（start+1ms 已有粒子）
    heart_first = burst_particles_at(
        {**burst, "kind": "heart"}, 1, 0.0, 0.0, 120.0, 100.0
    )
    assert len(heart_first) == 1

    # 逐颗行程/出生高度有差异：末段三颗粒子的纵坐标不全相同。
    late = burst_particles_at(burst, 640, 0.0, 0.0, 120.0, 100.0)
    assert len(late) == 3
    assert len({round(state.y, 2) for state in late}) >= 2

    # 尺寸与横向出生点解耦：扫 80 个 seed，最大尺寸粒子的 x 两侧都出现。
    sides = set()
    for seed in range(80):
        two = {
            **burst, "count": 2, "seed": seed,
        }
        states = burst_particles_at(two, 400, 0.0, 0.0, 120.0, 100.0)
        assert states
        biggest = max(states, key=lambda state: state.size_px)
        sides.add(biggest.x >= 0.0)
    assert sides == {True, False}


def test_lightning_restrikes_cluster_like_real_lightning():
    """落雷重击走簇状时刻表：两三连击 + 停顿 + 补击，而不是均匀撒点。"""
    burst = {
        "kind": "lightning", "anchor": "char", "char_index": 0,
        "start_ms": 0, "end_ms": 520, "count": 9, "seed": 13579,
        "size_px": 128.0, "travel_px": 0.0, "front": True, "sweep": 0,
    }
    counts = [
        len(burst_particles_at(burst, t, 0.0, 0.0, 120.0, 100.0))
        for t in range(0, 521)
    ]
    births = [
        t for t in range(1, 521) if counts[t] > counts[t - 1]
    ]
    assert len(births) == 9
    gaps = [b - a for a, b in zip(births, births[1:])]
    assert sum(1 for gap in gaps if gap <= 30) >= 3  # 连击
    assert max(gaps) >= 100  # 中间的停顿
    # 确定性：同一 burst 重放一致。
    again = [
        len(burst_particles_at(burst, t, 0.0, 0.0, 120.0, 100.0))
        for t in range(0, 521)
    ]
    assert counts == again


def test_flame_puff_starts_are_jittered_deterministically():
    """火簇起点按固定表抖动：不再是 280ms 节拍器，且可复现。"""
    from krok_helper.subtitle_render.engine.fx.particles import (
        flame_puff_start_ms,
    )

    starts = [
        flame_puff_start_ms(1000, 0, puff, 200, 16) for puff in range(8)
    ]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(gap != 200 for gap in gaps)  # 非等间隔
    assert all(80 <= gap <= 320 for gap in gaps)
    assert starts == [
        flame_puff_start_ms(1000, 0, puff, 200, 16) for puff in range(8)
    ]


# ---------------------------------------------------------------------------
# 粒子速度调整（2026-10）：百分比 → 对数轴倍率；三类目标各自缩放 burst 时长
# ---------------------------------------------------------------------------

_SPEED_WINDOWS = [(1200, 1600), (1600, 2000), (2000, 3000)]


def _speed_style(**changes) -> Style:
    """三类粒子同时启用、但各自可独立调速的样式。"""

    return Style(
        entry_anim="sparkle",
        entry_lead_ms=600,
        exit_anim="ripple",
        exit_fade_ms=600,
        sing_fx="twinkle",
        scanline_enabled=True,
        scanline_effect="sakura",
        fx_particle_count=10,
        font_size_px=100,
        karaoke_anim="none",
        **changes,
    )


def _speed_scope(burst: dict[str, object]) -> str:
    kind = str(burst.get("kind"))
    if kind == "scanline":
        return "scanline"
    if kind in {"twinkle", "twinkle_classic"}:
        return "sing"
    return "anim"


def _expected_scaled_duration(duration_ms: int, speed_pct: int) -> int:
    """独立于实现的期望式：新时长 = round(旧时长 / 10**(pct/1000))。"""

    return max(1, round(duration_ms / (10 ** (speed_pct / 1000.0))))


def test_particle_speed_factor_is_log_axis_and_clamped():
    assert particle_speed_factor(0) == pytest.approx(1.0)
    assert particle_speed_factor(1000) == pytest.approx(10.0)
    assert particle_speed_factor(-1000) == pytest.approx(0.1)
    assert particle_speed_factor(500) == pytest.approx(10 ** 0.5)
    assert particle_speed_factor(-500) == pytest.approx(10 ** -0.5)
    # 对数轴以 0 为中点：正负同幅度的倍率互为倒数。
    for pct in (1, 100, 250, 333, 750, 999):
        assert particle_speed_factor(pct) * particle_speed_factor(-pct) == (
            pytest.approx(1.0)
        )
    # 越界钳到端点，非法值回落原速。
    assert particle_speed_factor(5000) == pytest.approx(10.0)
    assert particle_speed_factor(-5000) == pytest.approx(0.1)
    assert particle_speed_factor("bad") == pytest.approx(1.0)
    # 时长缩放：0 = 原速；±1000% = 0.1×/10× 倍率对应 10 倍长/短。
    assert scaled_particle_duration_ms(700, 0) == 700
    assert scaled_particle_duration_ms(700, 1000) == 70
    assert scaled_particle_duration_ms(700, -1000) == 7000
    assert scaled_particle_duration_ms(0, 500) == 0
    # 1ms 的边界窗口同样按倍率缩放（生产路径与公开 helper 同一实现）。
    assert scaled_particle_duration_ms(1, -1000) == 10
    assert scaled_particle_duration_ms(1, 0) == 1


def test_particle_speed_scales_only_its_own_target_windows():
    base = plan_line_bursts(
        _speed_style(), 0, 1000, 4200, 4100, _SPEED_WINDOWS
    )
    scopes = {_speed_scope(burst) for burst in base}
    assert scopes == {"anim", "sing", "scanline"}
    # 规划期的 scope 标记是内部字段，不能泄漏进渲染 IR；原速不写 time_scale。
    assert all("scope" not in burst for burst in base)
    assert all("time_scale" not in burst for burst in base)

    for field, target in (
        ("anim_fx_speed_pct", "anim"),
        ("fx_particle_speed_pct", "sing"),
        ("scanline_effect_speed_pct", "scanline"),
    ):
        changed = plan_line_bursts(
            _speed_style(**{field: -500}), 0, 1000, 4200, 4100, _SPEED_WINDOWS
        )
        assert len(changed) == len(base)
        for before, after in zip(base, changed):
            # 发射时刻 / 逐字错峰 / 提前量不受速度影响：所有目标起点不变。
            assert after["start_ms"] == before["start_ms"]
            if _speed_scope(before) != target:
                # 未选中的目标逐字段完全不变。
                assert after == before, (field, before["kind"])
                continue
            duration = before["end_ms"] - before["start_ms"]
            if target == "scanline":
                # 扫字线只缩拖尾寿命，锋面出生窗口 emit_ms 与真实时间不动。
                assert after["emit_ms"] == before["emit_ms"]
                assert "time_scale" not in after
                tail = duration - int(before["emit_ms"])
                assert after["end_ms"] == (
                    before["start_ms"]
                    + int(before["emit_ms"])
                    + _expected_scaled_duration(tail, -500)
                )
            else:
                assert after["end_ms"] == (
                    before["start_ms"]
                    + _expected_scaled_duration(duration, -500)
                )
                # 局部时间缩放 = 1/倍率：求值器据此把内部绝对发射间隔
                # 与寿命同比缩放（扫字线除外）。
                assert after["time_scale"] == pytest.approx(
                    1.0 / (10 ** (-500 / 1000.0))
                )


def test_particle_speed_retimes_particle_motion():
    """同一时间戳：减速后的粒子仍在播（轨迹进度更小），原速已播完。"""

    base_burst = next(
        burst
        for burst in plan_line_bursts(
            _speed_style(), 0, 1000, 4200, 4100, _SPEED_WINDOWS
        )
        if burst["kind"] == "sparkle"
    )
    slow_burst = next(
        burst
        for burst in plan_line_bursts(
            _speed_style(anim_fx_speed_pct=-500),
            0, 1000, 4200, 4100, _SPEED_WINDOWS,
        )
        if burst["kind"] == "sparkle"
    )
    assert slow_burst["start_ms"] == base_burst["start_ms"]
    after_base_window = int(base_burst["start_ms"]) + 900
    assert burst_particles_at(
        base_burst, after_base_window, 0.0, 0.0, 120.0, 100.0
    ) == []
    assert burst_particles_at(
        slow_burst, after_base_window, 0.0, 0.0, 120.0, 100.0
    )


def test_particle_speed_scales_internal_emission_intervals():
    """涟漪三圈环的 150ms 绝对错峰必须随时长同比缩放（密度观感恒定）。

    旧实现只拉长 burst 窗口、环间隔固定 150ms：减速时三环挤在开头（密度
    突增），加速时后两环落在窗口外（粒子缺失）。改为局部时间映射后，
    三环按 150ms × time_scale 的真实间隔出现。
    """

    def ripple_burst(speed_pct: int) -> dict[str, object]:
        style = Style(
            sing_fx="ripple",
            karaoke_anim="none",
            fx_particle_count=14,
            font_size_px=100,
            fx_particle_speed_pct=speed_pct,
        )
        bursts = plan_line_bursts(
            style, 0, 1000, 2000, 1900, [(1200, 1600)]
        )
        return next(b for b in bursts if b["kind"] == "ripple")

    def rings(burst: dict[str, object], real_ms: int) -> int:
        return len(
            burst_particles_at(burst, real_ms, 0.0, 0.0, 120.0, 100.0)
        )

    base = ripple_burst(0)
    slow = ripple_burst(-500)
    fast = ripple_burst(1000)
    start = int(base["start_ms"])
    assert int(slow["start_ms"]) == start
    assert int(fast["start_ms"]) == start
    # 原速：200ms 时第 2 圈已在播。
    assert rings(base, start + 200) == 2
    # 减速 3.16×：环间隔同步变成 ~474ms——200ms 时只有第 1 圈。
    assert rings(slow, start + 200) == 1
    assert rings(slow, start + 600) == 2
    assert rings(slow, start + 1200) == 3
    # 加速 10×：三圈压缩在 60ms 窗口内全部出现（旧实现后两环会被截断）。
    assert rings(fast, start + 50) == 3


def test_particle_speed_remaps_local_time_exactly():
    """减速 10×：真实时间 start+10·x 的粒子状态 == 原速 start+x 逐字段一致。"""

    base_bursts = plan_line_bursts(
        _speed_style(), 0, 1000, 4200, 4100, _SPEED_WINDOWS
    )
    slow_style = _speed_style(
        anim_fx_speed_pct=-1000,
        fx_particle_speed_pct=-1000,
    )
    slow_bursts = plan_line_bursts(
        slow_style, 0, 1000, 4200, 4100, _SPEED_WINDOWS
    )
    assert len(base_bursts) == len(slow_bursts)
    tested = 0
    for before, after in zip(base_bursts, slow_bursts):
        if _speed_scope(before) == "scanline":
            # 扫字线出生时刻绑定真实锋面，不做局部时间映射。
            continue
        assert after["time_scale"] == pytest.approx(10.0)
        start = int(before["start_ms"])
        assert after["start_ms"] == start
        duration = before["end_ms"] - start
        for local_ms in (1, 50, 150, max(duration // 2, 1), max(duration - 1, 1)):
            real_ms = start + 10 * local_ms
            assert burst_particles_at(
                after, real_ms, 0.0, 0.0, 120.0, 100.0
            ) == burst_particles_at(
                before, start + local_ms, 0.0, 0.0, 120.0, 100.0
            ), (before["kind"], local_ms)
        tested += 1
    assert tested > 0


def test_particle_tail_end_follows_speed_adjustment():
    """退场尾奏淘汰界与规划同源：减速把尾奏界一起推后。"""

    base_end = line_particle_tail_end_ms(
        _speed_style(), 0, 1000, 4200, 4100, _SPEED_WINDOWS
    )
    slow_style = _speed_style(
        anim_fx_speed_pct=-1000,
        fx_particle_speed_pct=-1000,
        scanline_effect_speed_pct=-1000,
    )
    slow_end = line_particle_tail_end_ms(
        slow_style, 0, 1000, 4200, 4100, _SPEED_WINDOWS
    )
    assert base_end is not None and slow_end is not None
    assert slow_end > base_end
    assert slow_end == max(
        burst["end_ms"]
        for burst in plan_line_bursts(
            slow_style, 0, 1000, 4200, 4100, _SPEED_WINDOWS
        )
    )
    # 非粒子退场档不进入尾奏通道。
    assert line_particle_tail_end_ms(
        Style(exit_anim="fade", karaoke_anim="none"), 0, 1000, 4200, 4100,
        _SPEED_WINDOWS,
    ) is None


def test_particle_tail_end_matches_paint_plan_with_leading_spaces():
    """尾奏淘汰界必须与绘制路径同掩码（前导空格会改变逐字错峰的 max 起点）。"""

    texts = [" "] * 9 + ["A", "B", "C"]
    style = Style(
        exit_anim="sparkle",
        exit_fade_ms=600,
        font_size_px=80,
        karaoke_anim="none",
    )
    windows = [(1200 + index * 50, 1600 + index * 50) for index in range(12)]
    visible = [text != " " for text in texts]
    paint_end = max(
        burst["end_ms"]
        for burst in plan_line_bursts(
            style, 0, 1200, 4200, 3600, windows, char_visible=visible
        )
    )
    masked_end = line_particle_tail_end_ms(
        style, 0, 1200, 4200, 3600, windows, char_visible=visible
    )
    unmasked_end = line_particle_tail_end_ms(
        style, 0, 1200, 4200, 3600, windows
    )
    # 与绘制同掩码时精确相等；漏传掩码会低估（CPU 会提前裁掉最后一组星光）。
    assert masked_end == paint_end
    assert unmasked_end is not None and unmasked_end < paint_end


def test_line_has_fx_particles_matches_particle_sources():
    assert not line_has_fx_particles(
        Style(entry_anim="fade", exit_anim="fade", karaoke_anim="none")
    )
    assert line_has_fx_particles(Style(entry_anim="sparkle"))
    assert line_has_fx_particles(Style(entry_anim="assemble_in"))
    assert line_has_fx_particles(Style(exit_anim="dissolve_out"))
    assert line_has_fx_particles(Style(sing_fx="twinkle"))
    assert line_has_fx_particles(
        Style(scanline_enabled=True, scanline_effect="sakura")
    )
    assert not line_has_fx_particles(
        Style(scanline_enabled=False, scanline_effect="sakura")
    )


def test_particle_speed_persists_and_clamps():
    from krok_helper.subtitle_render.domain.models import (
        style_from_dict,
        style_to_dict,
    )

    style = Style(
        anim_fx_speed_pct=250,
        fx_particle_speed_pct=-1000,
        scanline_effect_speed_pct=1000,
    )
    payload = style_to_dict(style)
    assert payload["anim_fx_speed_pct"] == 250
    assert payload["fx_particle_speed_pct"] == -1000
    assert payload["scanline_effect_speed_pct"] == 1000
    restored = style_from_dict(payload)
    assert restored.anim_fx_speed_pct == 250
    assert restored.fx_particle_speed_pct == -1000
    assert restored.scanline_effect_speed_pct == 1000

    clamped = style_from_dict(
        {
            "anim_fx_speed_pct": 5000,
            "fx_particle_speed_pct": -5000,
            "scanline_effect_speed_pct": "oops",
        }
    )
    assert clamped.anim_fx_speed_pct == 1000
    assert clamped.fx_particle_speed_pct == -1000
    assert clamped.scanline_effect_speed_pct == 0

