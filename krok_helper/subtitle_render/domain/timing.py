"""Backend-neutral subtitle timing, ruby, guide, page, and source models."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field, fields, replace
from typing import Literal, Optional, get_args


LineBreakKind = Literal["none", "page", "paragraph"]
SwordAnimation = Literal[
    "iai_slash", "swallow_return", "twin_blades", "crescent_slash", "sword_rain", "rift_slash",
    "ink_slash", "lightning_cut", "piercing_arrow", "blade_storm", "snow_moon_flower",
]
EntryAnimation = Literal[
    SwordAnimation,
    "drop", "float", "pop",
    "none", "fade", "slide_in", "rise", "pudding_bounce", "char_fade", "char_drip", "spin_flip", "utopia", "noise",
    "tracking_in", "wave_in", "stretch_in", "glow_in", "assemble_in", "star_drop",
    "wind_dissolve", "burn_erosion", "digital_dissolve", "crystal_shatter", "crt",
    "signal_glitch", "vhs_rewind", "hologram", "data_decode", "text_scramble", "pixel_rebuild", "dimension_slash", "black_hole",
    "space_fold", "water_refraction", "mirror_flip",
    "lens_focus", "long_exposure", "backlight", "prism_dispersion", "film_burn", "eclipse",
    "ink_bleed", "paper_tear", "neon_tube", "water_mist", "stardust", "iridescent_dust", "bell_echo", "feather_burst",
    "petal_burst", "butterfly_flight", "dandelion_drift", "bubble_pop",
    "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
    "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
    "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
    "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
    "flame", "feather", "lightning", "random_zoom",
]
ExitAnimation = Literal[
    SwordAnimation,
    "drop", "float", "pop",
    "none", "fade", "slide_out", "rise", "pudding_bounce", "char_fade", "char_drip", "spin_flip", "utopia", "noise",
    "scatter_out", "converge_out", "stretch_out", "glow_out", "dissolve_out", "candle_out", "star_return",
    "wind_dissolve", "burn_erosion", "digital_dissolve", "crystal_shatter", "crt",
    "signal_glitch", "vhs_rewind", "hologram", "data_decode", "text_scramble", "pixel_rebuild", "dimension_slash", "black_hole",
    "space_fold", "water_refraction", "mirror_flip",
    "lens_focus", "long_exposure", "backlight", "prism_dispersion", "film_burn", "eclipse",
    "ink_bleed", "paper_tear", "neon_tube", "water_mist", "stardust", "iridescent_dust", "bell_echo", "feather_burst",
    "petal_burst", "butterfly_flight", "dandelion_drift", "bubble_pop",
    "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
    "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
    "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
    "sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid",
    "flame", "feather", "lightning", "random_zoom",
]

# ---- 2026-09 新增线性特效注册表（增删特效只改这里 + transitions.py 求值器） ----
# 整行入退场共享 ID 和绘制算法，入场按相反进度还原正文、描边与注音。
VISUAL_EXIT_LABELS = {
    "wind_dissolve": "风化消散",
    "burn_erosion": "燃烧侵蚀",
    "digital_dissolve": "数字解体",
    "crystal_shatter": "冰晶破碎",
    "crt": "CRT 开关机",
    "signal_glitch": "信号劫持",
    "vhs_rewind": "VHS 倒带",
    "hologram": "全息投影",
    "data_decode": "数据解码",
    "text_scramble": "乱码重组",
    "pixel_rebuild": "像素重构",
    "dimension_slash": "次元斩",
    "black_hole": "黑洞引力",
    "space_fold": "空间折叠",
    "water_refraction": "水面折射",
    "mirror_flip": "镜面翻转",
    "lens_focus": "镜头对焦",
    "long_exposure": "长曝光",
    "backlight": "逆光显影",
    "prism_dispersion": "棱镜色散",
    "film_burn": "胶片烧录",
    "eclipse": "月食",
    "ink_bleed": "墨水晕染",
    "paper_tear": "撕纸",
    "neon_tube": "霓虹灯管",
    "water_mist": "水波凝聚",
    "stardust": "星尘消散",
    "iridescent_dust": "幻彩星尘",
    "bell_echo": "平安夜钟声",
    "feather_burst": "羽毛爆散",
    "petal_burst": "花瓣爆散",
    "butterfly_flight": "蝶群纷飞",
    "dandelion_drift": "蒲公英飘散",
    "bubble_pop": "泡沫幻灭",
    "firefly_dance": "流萤夜舞",
    "paper_crane": "千纸鹤",
    "gold_leaf": "金箔飞散",
    "light_threads": "光丝抽离",
    "komorebi": "树隙光",
    "train_windows": "列车掠影",
    "moonbeam": "月光显影",
    "senko_hanabi": "线香花火",
    "sumi_flow": "水中墨流",
    "glass_chime": "玻璃风铃",
    "chime_sway": "风铃轻摇",
    "tidal_wave": "潮汐起落",
    "string_pluck": "琴弦拨动",
    "split_flap": "车站翻牌",
    "tape_warp": "磁带失真",
    "iai_slash": "居合斩",
    "swallow_return": "燕返",
    "twin_blades": "二刀流",
    "crescent_slash": "弦月斩",
    "sword_rain": "剑雨",
    "rift_slash": "断空斩",
    "ink_slash": "墨斩",
    "lightning_cut": "雷切",
    "piercing_arrow": "穿云箭",
    "blade_storm": "剑刃风暴",
    "snow_moon_flower": "雪月花",
}
WIND_DIRECTION_LABELS = {
    "writing": "沿书写方向", "left": "向左", "right": "向右", "up": "向上", "down": "向下",
}


# 工程按实际屏幕运动方向存储入场和退场，缺键时复现旧版：入场向右，退场随书写方向。
VISUAL_DIRECTION_DEFAULTS = {
    "wind_entry_direction": "right",
    "wind_exit_direction": "writing",
    "burn_entry_direction": "right",
    "burn_exit_direction": "writing",
}


def visual_direction_field(kind: str, is_entry: bool) -> str | None:
    """返回此效果在工程中的方向字段名；无方向选项的效果返回空值。"""
    if kind == "wind_dissolve":
        return "wind_entry_direction" if is_entry else "wind_exit_direction"
    if kind == "burn_erosion":
        return "burn_entry_direction" if is_entry else "burn_exit_direction"
    return None


def normalized_wind_direction(value: object, default: str = "writing") -> str:
    """坏值回退到该阶段的兼容方向，旧调用继续沿书写轴。"""
    return value if isinstance(value, str) and value in WIND_DIRECTION_LABELS else default


def resolved_wind_direction(value: object, vertical: bool) -> str:
    """把随书写方向的选项转换成渲染或样片需要的屏幕方向。"""
    direction = normalized_wind_direction(value)
    return ("down" if vertical else "right") if direction == "writing" else direction

# 逐字运动按设置的入退场时长编排。
ENTRY_CHARACTER_MOTION_LABELS = {"star_drop": "星光垂落"}
EXIT_CHARACTER_MOTION_LABELS = {"candle_out": "吹熄烛光", "star_return": "星光回掠"}
CHARACTER_MOTION_ANIMS: frozenset[str] = frozenset(ENTRY_CHARACTER_MOTION_LABELS | EXIT_CHARACTER_MOTION_LABELS)

# 逐字几何变换类入场：进入 _paint_line_with_character_transition 的通用变换分支
# （dx/dy/rotation/scale 七元组），N3 语义之外的自研档位。
ENTRY_GEO_ANIMS: frozenset[str] = frozenset({"tracking_in", "wave_in", "random_zoom"})
# 逐字几何变换类退场。
EXIT_GEO_ANIMS: frozenset[str] = frozenset({"scatter_out", "converge_out", "random_zoom"})
# 逐字拉伸（横向光条凝聚/弥散，\fscx+\blur 语言）。
ENTRY_STRETCH_ANIMS: frozenset[str] = frozenset({"stretch_in"})
EXIT_STRETCH_ANIMS: frozenset[str] = frozenset({"stretch_out"})
# 辉光浮现/消散：整行同步的强辉光出入场（无逐字错峰）。
ENTRY_GLOW_ANIMS: frozenset[str] = frozenset({"glow_in"})
EXIT_GLOW_ANIMS: frozenset[str] = frozenset({"glow_out"})
# 粒子拼接/消散：粒子汇聚成字形 / 字形散成粒子（Trapcode Particular 语言）。
ENTRY_ASSEMBLE_ANIMS: frozenset[str] = frozenset({"assemble_in"})
EXIT_ASSEMBLE_ANIMS: frozenset[str] = frozenset({"dissolve_out"})
# 粒子类出入场动画（星光闪烁 / 涟漪光环 / 音符飘出 / 花瓣飘入·飘散）：
# 文字逐字显形/淡出（粒子拼接同款编排）+ 固定默认档粒子叠加。
ENTRY_PARTICLE_ANIMS: frozenset[str] = frozenset(
    {"sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid", "flame",
     "feather", "lightning"}
)
EXIT_PARTICLE_ANIMS: frozenset[str] = frozenset(
    {"sparkle", "ripple", "note", "heart", "petal", "snow", "snow_solid", "flame",
     "feather", "lightning"}
)
# 全部逐字过渡类（含 N3 既有 char_fade 家族 + utopia）：参与
# line_char_transition_context 的入场/退场窗口判定。
CHAR_TRANSITION_ANIMS: frozenset[str] = frozenset(
    {"char_fade", "char_drip", "spin_flip"}
    | ENTRY_GEO_ANIMS | EXIT_GEO_ANIMS
    | ENTRY_STRETCH_ANIMS | EXIT_STRETCH_ANIMS
    | ENTRY_GLOW_ANIMS | EXIT_GLOW_ANIMS
    | ENTRY_ASSEMBLE_ANIMS | EXIT_ASSEMBLE_ANIMS
    | ENTRY_PARTICLE_ANIMS | EXIT_PARTICLE_ANIMS
)
# 新增逐字特效的编排与 char_fade 完全同构：「入场/退场动画时长」旋钮仅作
# >0 的播放门（专门的播放时间），固定 350ms 错峰 + 250ms 行程（窗口 600ms）。
# 入场/退场装饰粒子（星光闪烁 / 涟漪光环）与唱字粒子（星光闪烁 / 音符飘出）。
EntryFx = Literal["none", "sparkle", "ripple"]
ExitFx = Literal["none", "sparkle", "ripple"]
# ``twinkle_classic`` = 2026-10 运动学改造前的旧版唱字星光（原地 sin 包络
# 闪烁、对称铺满字框），与新版扫过+漂移运动学并存供用户选择。
SingFx = Literal[
    "none", "twinkle", "twinkle_classic", "note", "heart", "paw_stamp", "ripple", "petal", "snow",
    "snow_solid", "flame", "feather", "lightning", "bubble", "sprinkle", "drip", "moon_jump"
]
# 逐行唱字装饰粒子覆盖比全局多一档「跟随全局」，语义与 KaraokeAnimation 的 inherit 对齐。
LineSingFx = Literal["inherit", SingFx]
# 入退场 fx 字段保留作工程兼容（UI 已并入入退场动画档，规划器不再消费）。
ENTRY_FX_KINDS: frozenset[str] = frozenset({"none", "sparkle", "ripple"})
EXIT_FX_KINDS: frozenset[str] = frozenset({"none", "sparkle", "ripple"})
SING_FX_KINDS: frozenset[str] = frozenset(get_args(SingFx))
KaraokeAnimation = Literal[
    "bounce", "lift", "swing",
    "inherit", "none", "no_wipe", "utopia", "scanline", "utopia_scanline",
    "zoom_pulse", "zoom_pulse_scanline", "pudding_sing"
]
"""扫字线（``scanline`` / ``utopia_scanline`` / ``zoom_pulse_scanline``）是在基础
Wipe / Utopia / 整字放大之上叠加的锋面高亮：唱字动画本体仍按 ``none`` /
``utopia`` 的基础模式渲染，扫字线层按
``Style.scanline_*`` 参数在走字锋面处附加高亮发光。整字放大（``zoom_pulse``）
按 ``utopia`` 本体渲染，但缩放曲线换成「唱字期间缓出放大、唱字结束后缓入缩回」
并改用字符中心原点。布丁弹字（``pudding_sing``）以字底中心为支点，压扁后回弹。"""


PARTICLE_SPEED_PCT_MIN = -1000
PARTICLE_SPEED_PCT_MAX = 1000
PARTICLE_SPEED_PCT_DEFAULT = 0
"""「粒子速度调整」百分比的输入范围与默认值（0 = 原速）。

速度倍率走**对数轴**：``factor = 10 ** (pct / 1000)``——0% = 1×，负值减速
（-1000% = 0.1×），正值加速（+1000% = 10×）。滑块等距移动即速度等比变化，
0% 恰在滑条正中。三类粒子设置对象各自独立：``anim_fx_speed_pct`` /
``fx_particle_speed_pct`` / ``scanline_effect_speed_pct``。
"""

def clamp_particle_speed_pct(value: object) -> int:
    """把粒子速度百分比钳成 [-1000, 1000] 的整数（非法值回落 0 = 原速）。"""

    try:
        pct = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return PARTICLE_SPEED_PCT_DEFAULT
    return max(PARTICLE_SPEED_PCT_MIN, min(PARTICLE_SPEED_PCT_MAX, pct))


def extra_singing_particles(values: object, primary: str) -> tuple[str, ...]:
    """附加种类沿用唱字粒子目录，按选择次序绘制，每种只画一次。"""
    if primary in ("none", "inherit") or not isinstance(values, (tuple, list)):
        return ()
    return tuple(dict.fromkeys(
        kind for kind in values
        if isinstance(kind, str) and kind in SING_FX_KINDS and kind not in ("none", primary)
    ))


@dataclass(frozen=True)
class ParticleSettings:
    """角色和逐行可独立设置的唱字粒子参数，字段与全局样式共用。"""

    fx_particle_above_text: bool = field(default=False, kw_only=True)
    fx_particle_size_em: float = 0.40
    fx_particle_count: int = 14
    fx_particle_speed_pct: int = 0
    fx_particle_life_mode: str = "auto"
    fx_particle_life_min_ms: int = 600
    fx_particle_life_max_ms: int = 1200
    fx_particle_color: str = "#FFFFFF"
    fx_particle_color2: str = "#FFFFFF"
    fx_particle_color_mode: str = "color"
    fx_particle_role_name: Optional[str] = None
    fx_particle_color_layers: str = "solid"

    @classmethod
    def from_style(cls, style) -> ParticleSettings:
        return cls(**{name: getattr(style, name) for name in PARTICLE_FIELDS})

    def apply(self, style, **changes):
        return replace(style, **vars(self), **changes)

    def remap_role(self, mapping: dict[str, Optional[str]]) -> ParticleSettings:
        name = self.fx_particle_role_name
        if not name or name not in mapping:
            return self
        if mapping[name] is None:
            return replace(self, fx_particle_role_name=None, fx_particle_color_mode="color")
        return replace(self, fx_particle_role_name=mapping[name])

    @classmethod
    def from_dict(cls, payload: object) -> Optional[ParticleSettings]:
        if not isinstance(payload, dict):
            return None
        return cls(**{key: particle_setting(key, value) for key, value in payload.items()
                      if key in PARTICLE_FIELDS})


PARTICLE_FIELDS = frozenset(item.name for item in fields(ParticleSettings))
_PARTICLE_CHOICES = {
    "fx_particle_life_mode": ("auto", "fixed", "range"),
    "fx_particle_color_mode": ("color", "sakura", "follow_mix", "follow_before", "follow_after", "role"),
    "fx_particle_color_layers": ("solid", "stroke", "decor", "all"),
}


def particle_setting(key: str, value: object):
    """三个编辑范围共用数值上下限、填充和颜色校验。"""
    default = getattr(ParticleSettings, key)
    if key == "fx_particle_above_text":
        return value if isinstance(value, bool) else default
    if key in _PARTICLE_CHOICES:
        return value if value in _PARTICLE_CHOICES[key] else default
    if key in ("fx_particle_color", "fx_particle_color2"):
        return value if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value) else default
    if key == "fx_particle_role_name":
        return (value.strip() or None) if isinstance(value, str) else None
    if key == "fx_particle_speed_pct":
        return clamp_particle_speed_pct(value)
    try:
        if key == "fx_particle_size_em":
            number = float(value)
            return max(0.05, min(2.0, number)) if math.isfinite(number) else default
        if key == "fx_particle_count":
            return max(2, min(64, int(value)))
        return max(50, min(10000, int(value)))
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class GuideSymbol:
    """嵌入工程的行前导唱符轮廓及其逐行显示设置。

    ``path_commands`` 使用 QPainterPath 等价的 M/L/C/Z 命令，坐标位于
    ``units_per_em`` 字形坐标系内，基线为 y=0。它是渲染层的行内虚拟字符，
    不进入歌词正文，也不占用 ``TimingLine.chars`` 的用户可见索引。
    """

    name: str = "导唱符"
    path_commands: tuple[tuple[object, ...], ...] = ()
    units_per_em: int = 1000
    advance_width: float = 1000.0
    duration_ms: int = 1000
    count: int = 1
    role_label: Optional[str] = None
    role_labels: tuple[Optional[str], ...] = ()
    replacement_prefix: tuple[str, ...] = ()
    """被导唱符替代的原始行首打轴单元；空元组表示在正文前额外插入。"""
    replacement_anchor: tuple[str, ...] = ()
    """替换应用时行首前缀之后的可见字符（截取前几个）。

    行首标记（如 ``hh``）在合唱段几乎行行都有，仅凭前缀无法区分「同一行」
    与「恰好也以 hh 开头的另一行」。源结构变化（SUG 换行重排）时按行号迁移
    导唱符会用这个锚点复核：后续可见文字对不上即视为错位，丢弃并提示，
    而不是静默替换到错误歌词上。空元组为旧数据，保持旧的宽松行为。
    """
    kind: Literal["vector", "bitmap"] = "vector"
    bitmap_before_path: Optional[str] = None
    bitmap_after_path: Optional[str] = None
    # 图片与 SVG 共用缩放百分比和三侧像素余白，沿用工程已有的 bitmap_ 字段名。
    # Fix、NoDecor 和走字后图片相关选项仅用于位图。
    bitmap_zoom_percent: int = 100
    bitmap_fix_size: bool = False
    bitmap_no_decor: bool = False
    bitmap_force_wipe_decor: bool = False
    bitmap_after_transparent: bool = False
    """走字后图片留空时，唱过后变透明；默认一直显示走字前图片（与 N3 Emoji 一致）。"""
    bitmap_margin_left_px: int = 0
    bitmap_margin_right_px: int = 0
    bitmap_margin_bottom_px: int = 0
    prefix_timing: Literal["pre_roll", "anchored"] = "pre_roll"


def guide_symbol_role_labels(symbol: GuideSymbol) -> tuple[Optional[str], ...]:
    """Return one role label per inline guide glyph, preserving V1 fallback."""
    count = max(int(symbol.count), 1)
    labels = [label or None for label in symbol.role_labels[:count]]
    labels.extend([symbol.role_label or None] * (count - len(labels)))
    return tuple(labels)


def guide_symbol_with_role_labels(
    symbol: GuideSymbol, labels: list[Optional[str]] | tuple[Optional[str], ...]
) -> GuideSymbol:
    count = max(int(symbol.count), 1)
    normalized = tuple(
        (labels[index] or None) if index < len(labels) else None
        for index in range(count)
    )
    shared = normalized[0] if normalized and len(set(normalized)) == 1 else None
    return replace(symbol, role_label=shared, role_labels=normalized)


@dataclass
class TimingChar:
    """单个字符 + 它在歌曲时间轴上的起点 / 行内停顿释放点。"""

    text: str
    """渲染字符。通常单个 codepoint；偶尔可能是被合在同一 [ts] 下的多个字符。"""

    start_ms: int
    """该字符的演唱起点（毫秒），来自前导 ``[MM:SS:CC]``。"""

    pause_release_ms: Optional[int] = None
    """行内"呼吸/演唱停顿"释放点，仅当该字符后立即有一个 ``[MM:SS:CC]`` 且后面还有
    另一个起始 ``[MM:SS:CC]`` 时存在。语义对应导出器里的 ``ch.is_sentence_end``。"""

    role_label: Optional[str] = None
    """该字符所属「角色 / 配色」标签（来自行内 ``【N配色】`` 等标签）。同一行内可多次
    切换，标签会跨行延续到下次切换为止。``None`` = 未指定（用全局/默认样式）。"""

    source_span_start_ms: Optional[int] = None
    """原始 LRC ``[start]多字[next]`` 共享时间块的起点。仅多字块设置。"""

    source_span_end_ms: Optional[int] = None
    """共享时间块的终点。Painter 用当前字体的字符宽度在该区间内重新分时。"""

    source_span_index: int = 0
    """当前字符在共享时间块内的零基索引。"""

    source_span_count: int = 1
    """共享时间块内的字符总数；1 表示普通独立字符。"""

    explicit_start: bool = False
    """源字幕是否在本字符前显式写了时间戳。

    未勾选按注音字符切分时，ruby 覆盖的正文若有显式边界便保留逐字时钟；因此不能
    只保留归一化后的 ``start_ms``，还必须保留这个来源信息。手工构造的兼容数据默认
    为 ``False``，继续走旧的 ruby 推导路径。
    """

    explicit_end: bool = False
    """源字幕是否在本字符后显式写了结束/释放时间戳。"""

    checkpoint_ms: Optional[list[int]] = None
    """源数据里该字符的全部演唱时间戳（毫秒，含 ``start_ms``）。

    仅多 checkpoint 字符（SUG 打到 mora 级的轴）非空。``.sug`` 直读来自
    ``Character.timestamps``；Nicokara LRC 正文只保留每字第一个时间戳，由
    ``@Ruby`` 的 mora 时间戳回填。共享时间块重切时，leader 的最后一个
    checkpoint 用来给切点保底——否则块尾字符会把最后一个假名的时间窗口
    压成零时长（扫光瞬跳）。
    """

    vector_glyph: Optional[GuideSymbol] = None
    """仅供渲染层生成的行内虚拟字符使用；字幕源解析出的真实字符恒为 None。"""


@dataclass(frozen=True)
class LineAnimationOverride:
    """一行歌词对全局入场/退场/唱字动画的覆盖，各项可以分别沿用全局。"""

    entry_anim: Literal[EntryAnimation, "inherit"] = "none"
    """入场动画。``inherit`` 沿用全局（含段首规则），此时本行的入场时长和方向不起作用。"""
    entry_duration_ms: int = 300
    exit_anim: Literal[ExitAnimation, "inherit"] = "none"
    """退场动画，``inherit`` 同上。"""
    exit_duration_ms: int = 300
    karaoke_anim: KaraokeAnimation = "inherit"
    """唱字动画。``inherit`` 沿用全局推导（与 Style 同义），让次字幕这类行能单独
    关掉或打开唱字特效，而不必跟着主字幕走。"""
    sing_fx: LineSingFx = "inherit"
    """显式指定时覆盖全局和角色；未设置独立参数时沿用全局参数。"""
    sing_fx_extra: tuple[str, ...] = field(default=(), kw_only=True)
    particle_settings: Optional[ParticleSettings] = field(default=None, kw_only=True)

    karaoke_stroke_flash: Optional[bool] = None
    """唱字闪光：``None`` 跟随全局，布尔值仅覆盖本行。"""

    scanline_enabled: Optional[bool] = None
    """逐行扫字线覆盖：``None`` 跟随全局，``True`` 本行强制开启，
    ``False`` 本行强制关闭。"""

    scanline_legacy: bool = field(default=False, repr=False, compare=False)
    """解析期迁移标记：项目加载结合行方向与全局设置消解后清除，不参与渲染。"""
    # 逐行只保存手动指定的方向；单项留空就沿用该效果对应阶段的全局值。
    wind_exit_direction: Optional[str] = None
    wind_entry_direction: Optional[str] = None
    burn_entry_direction: Optional[str] = None
    burn_exit_direction: Optional[str] = None

    entry_scope: str = "cell"
    entry_strength_pct: int = 100
    sing_scope: str = "cell"
    sing_strength_pct: int = 100
    run_accent_pct: int = 0
    exit_scope: str = "cell"
    exit_strength_pct: int = 100
    wave_pct: int | None = None
    wipe_shine_pct: int | None = None
    image_path: str | None = None
    image_motion: str = "float"
    image_position: str = "before"
    image_size_pct: int = 85
    image_strength_pct: int = 100
    image_scope: str = "run"


# 与逐行滤镜一起定义目录，让工程读取器和界面使用同一套稳定 ID。
# 两个滤镜菜单共用此顺序。分组和中文名只用于展示，工程始终保存组内的稳定 ID。
_POST_FILTER_CATALOG = (
    ("光学与模糊", "光学", {
        "chromatic": "棱镜色散",
        "bloom": "高光柔焦",
        "directional_blur": "方向性模糊",
        "radial_blur": "径向模糊",
        "starburst": "星芒衍射",
        "afterimage": "光学残像",
        "anamorphic_flare": "变形宽银幕光晕",
    }),
    ("空间形变", "形变", {
        "wave": "水波微震",
        "turbulence": "湍流扭曲",
        "liquid_edge": "液化边缘",
        "fluted_glass": "百叶玻璃",
    }),
    ("屏幕与信号", "信号", {
        "glitch": "CRT 故障",
        "tape_distortion": "磁带失真",
        "pixel_smear": "像素拖拽",
        "pixel_sort": "像素排序",
    }),
    ("色彩与影调", "调色", {
        "gradient_map": "渐变映射",
        "posterize": "色调分离",
    }),
    ("纹理与介质", "纹理", {
        "oil_paint": "油画笔触",
        "film_grain": "胶片颗粒",
        "sand_diffusion": "砂粒扩散",
        "microlens": "微透镜折射",
        "grain_clumping": "感光结块",
        "film_wear": "胶片损耗",
        "photocopy_loss": "复印损耗",
        "line_boil": "手绘跳线",
        "ink_bleed": "油墨洇边",
    }),
)
# 列表标题使用全名，固定导航使用短名，让两个菜单在窄窗口中也能放下全部分类。
POST_FILTER_GROUPS = tuple((title, members) for title, _, members in _POST_FILTER_CATALOG)
POST_FILTER_CATEGORY_TABS = tuple((title, short) for title, short, _ in _POST_FILTER_CATALOG)
POST_FILTER_LABELS = {
    kind: label for _, members in POST_FILTER_GROUPS for kind, label in members.items()
}
# 预设与滤镜种类分别保存，切换滤镜时可保留此前的选择。
POST_FILTER_GRADIENT_COLORS = ("#151337", "#B73C82", "#FFDE96")
POST_FILTER_SAMPLING_MODES = {"static": "静态", "dynamic": "动态"}
POST_FILTER_SAMPLING_DEFAULTS = {
    "sand_diffusion": "static",
    "microlens": "static",
    "grain_clumping": "dynamic",
    "film_wear": "dynamic",
    "photocopy_loss": "static",
}
POST_FILTER_STARBURST_MODES = {"static": "静态", "twinkle": "闪烁"}
POST_FILTER_TURBULENCE_PRESETS = {"standard": "标准湍流", "heat_haze": "热浪扰动"}


POST_FILTER_TRIGGERS: tuple[str, ...] = ("always", "singing", "transition")

POST_FILTER_PIPELINE_ORDER: tuple[str, ...] = (
    "line_boil",
    "wave",
    "turbulence",
    "fluted_glass",
    "liquid_edge",
    "ink_bleed",
    "oil_paint",
    "microlens",
    "sand_diffusion",
    "photocopy_loss",
    "grain_clumping",
    "film_wear",
    "film_grain",
    "gradient_map",
    "posterize",
    "afterimage",
    "bloom",
    "starburst",
    "chromatic",
    "directional_blur",
    "radial_blur",
    "anamorphic_flare",
    "pixel_smear",
    "pixel_sort",
    "glitch",
    "tape_distortion",
)
"""新增滤镜的建议处理位置：形变 → 纹理 → 调色 → 光学 → 信号。

手绘跳线只作用于正文和音量柱的外缘、不参与链式组合，固定排在最前。"""

PINNED_POST_FILTER = "line_boil"


@dataclass(frozen=True)
class PostFilterEntry:
    """画面后期叠加链中的一个滤镜。"""

    kind: str = "chromatic"
    enabled: bool = True
    """单个滤镜的停用开关：停用时保留参数，便于对比开关前后的效果。"""
    trigger: str = "always"
    strength_pct: int = 50
    param_pct: int = 50
    starburst_mode: str = "static"
    turbulence_preset: str = "standard"
    gradient_colors: tuple[str, str, str] = POST_FILTER_GRADIENT_COLORS
    sampling_mode: str = "static"


def post_filter_entry_to_dict(entry: PostFilterEntry) -> dict:
    data = {
        "kind": entry.kind,
        "enabled": entry.enabled,
        "trigger": entry.trigger,
        "strength_pct": entry.strength_pct,
        "param_pct": entry.param_pct,
        "starburst_mode": entry.starburst_mode,
        "turbulence_preset": entry.turbulence_preset,
    }
    if entry.kind in POST_FILTER_SAMPLING_DEFAULTS:
        data["sampling_mode"] = entry.sampling_mode
    if entry.kind == "gradient_map" or entry.gradient_colors != POST_FILTER_GRADIENT_COLORS:
        data["gradient_colors"] = list(entry.gradient_colors)
    return data


def _percent(value: object, default: int = 50) -> int:
    try:
        return max(0, min(100, int(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def post_filter_entry_from_dict(value: object) -> Optional[PostFilterEntry]:
    """校验一个滤镜；未知或已移除的滤镜返回 ``None``，不会意外换成别的效果。"""
    if not isinstance(value, dict):
        return None
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in POST_FILTER_LABELS:
        return None
    trigger = value.get("trigger")
    mode = value.get("starburst_mode")
    preset = value.get("turbulence_preset")
    enabled = value.get("enabled", True)
    colors = value.get("gradient_colors")
    if not (isinstance(colors, (list, tuple)) and len(colors) == 3
            and all(isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in colors)):
        colors = POST_FILTER_GRADIENT_COLORS
    return PostFilterEntry(
        kind=kind,
        sampling_mode="dynamic" if value.get("sampling_mode") == "dynamic" else "static",
        gradient_colors=tuple(colors),
        enabled=enabled if isinstance(enabled, bool) else True,
        trigger=trigger if isinstance(trigger, str) and trigger in POST_FILTER_TRIGGERS else "always",
        strength_pct=_percent(value.get("strength_pct", 50)),
        param_pct=_percent(value.get("param_pct", 50)),
        starburst_mode=mode if isinstance(mode, str) and mode in POST_FILTER_STARBURST_MODES else "static",
        turbulence_preset=(preset if isinstance(preset, str) and preset in POST_FILTER_TURBULENCE_PRESETS
                           else "standard"),
    )


def normalize_post_filters(entries) -> tuple[PostFilterEntry, ...]:
    """保留每种已知滤镜的第一项，手绘跳线排在最前。"""
    result: list[PostFilterEntry] = []
    seen: set[str] = set()
    for entry in entries or ():
        if not isinstance(entry, PostFilterEntry) or entry.kind in seen:
            continue
        if entry.kind not in POST_FILTER_LABELS:
            continue
        seen.add(entry.kind)
        result.append(entry)
    pinned = [entry for entry in result if entry.kind == PINNED_POST_FILTER]
    rest = [entry for entry in result if entry.kind != PINNED_POST_FILTER]
    return tuple(pinned + rest)


def post_filters_from_payload(value: object) -> tuple[PostFilterEntry, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return normalize_post_filters(
        entry for entry in (post_filter_entry_from_dict(item) for item in value) if entry is not None
    )


def post_filters_to_payload(entries) -> list[dict]:
    return [post_filter_entry_to_dict(entry) for entry in entries]


def _pipeline_rank(kind: str) -> int:
    try:
        return POST_FILTER_PIPELINE_ORDER.index(kind)
    except ValueError:
        return len(POST_FILTER_PIPELINE_ORDER)


def insert_post_filter(
    entries, entry: PostFilterEntry
) -> tuple[tuple[PostFilterEntry, ...], int]:
    """按建议处理顺序插入新滤镜；未知或重复类型原样返回，位置为 -1。"""
    current = tuple(entries)
    if entry.kind not in POST_FILTER_LABELS or any(item.kind == entry.kind for item in current):
        return current, -1
    rank = _pipeline_rank(entry.kind)
    index = len(current)
    for position, item in enumerate(current):
        if item.kind != PINNED_POST_FILTER and _pipeline_rank(item.kind) > rank:
            index = position
            break
    if entry.kind == PINNED_POST_FILTER:
        index = 0
    result = current[:index] + (entry,) + current[index:]
    return result, index


def post_filter_kind_selection(previous_kind: str, kind: str) -> dict[str, str]:
    """切换到方向性或径向模糊时默认在入退场生效；回填已有设置时保留保存的触发时机。"""
    changes = {"kind": kind}
    if kind != previous_kind:
        changes["sampling_mode"] = POST_FILTER_SAMPLING_DEFAULTS.get(kind, "static")
    if kind in ("directional_blur", "radial_blur") and kind != previous_kind:
        changes["trigger"] = "transition"
    return changes


def default_post_filter(kind: str = "chromatic") -> PostFilterEntry:
    return replace(PostFilterEntry(kind=kind), **post_filter_kind_selection("", kind))


def quick_post_filter_stack(entries, kind: str) -> tuple[PostFilterEntry, ...]:
    """播放器快捷菜单只管第一个滤镜：已在列表中就启用它，否则替换第一个滤镜的类型。"""
    current = tuple(entries)
    if any(entry.kind == kind for entry in current):
        return normalize_post_filters(
            replace(entry, enabled=True) if entry.kind == kind else entry for entry in current
        )
    if not current:
        return (default_post_filter(kind),)
    first = current[0]
    changed = replace(first, enabled=True, **post_filter_kind_selection(first.kind, kind))
    return normalize_post_filters((changed, *current[1:]))


def active_post_filters(enabled: bool, entries) -> tuple[PostFilterEntry, ...]:
    """实际参与渲染的滤镜：总开关打开、单个滤镜启用且强度大于 0。"""
    if not enabled:
        return ()
    return tuple(entry for entry in entries if entry.enabled and entry.strength_pct > 0)


@dataclass(frozen=True)
class LinePostFilterOverride:
    """逐行覆盖整组画面后期。行上无此对象时继承全局；``filters`` 为空表示本行明确关闭。"""

    filters: tuple[PostFilterEntry, ...] = ()

    @property
    def is_off(self) -> bool:
        return not any(entry.enabled for entry in self.filters)


@dataclass(frozen=True)
class DecorationContext:
    """渲染和单行试播使用的原轨上下文，不写入工程。空角色名代表未分色的正文。"""

    section_head: bool
    previous_role: str | None

@dataclass
class TimingLine:
    """一行歌词（可能为空行——保留用户排版意图）。"""

    chars: list[TimingChar] = field(default_factory=list)
    end_ms: Optional[int] = None
    """行末 ``[MM:SS:CC]``（最后一个字符的演唱终点）。空行 / 仅有标签的行可能为 None。"""
    singer_label: Optional[str] = None
    """行首 ``【演唱者名】`` 标签。NicokaraExporter 在演唱者切换处插入。"""
    singer_id: Optional[int] = None
    """解析阶段分配的稳定歌手序号。仅用于配色覆盖，不参与布局。"""
    is_blank: bool = False
    """是否是用户主动留的空行（无任何字符 / 时间戳 / 标签）。"""
    track_line_index: Optional[int] = None
    """本行在 ``TimingTrack.lines`` 中的下标，由加载器写入。

    只用于把 ``RubyAnnotation.target_line_index`` 对回来：多轨时间重叠时，仅靠
    注音的 ``pos_*`` 无法判定它属于哪一行。手工构造的 track 留 ``None``，此时
    不做行归属否决，行为与历史一致。
    """
    sug_line_id: tuple[str, str, str] | None = field(default=None, compare=False, kw_only=True)
    """运行时定位用的 SUG 工程、编辑轴、原句 ID，分组过滤后仍指向原句。"""
    hidden: bool = field(default=False, kw_only=True)
    """工程内隐藏整句。保留原有分页、行位、时间和布局，只在绘制时跳过。"""
    layout_index: int = 0
    """该行使用的布局（N3 ``LayoutIndex``）：0 = 默认布局（``Style`` 自身字段），
    k >= 1 = ``Style.layouts[k-1]``。由 UI 按页联动写入，随项目文件持久化
    （LRC 本身不含布局信息）。"""
    break_before: LineBreakKind = "none"
    """本行前的 N3 分隔类型。

    ``page`` / ``paragraph`` 都会开启新页；区别用于 N3 的跨页衔接与段落语义。
    裸 LRC 不包含该信息；导入 N3 项目时由其 ``LineInfos`` 精确恢复，
    schema v2 项目则把它作为 ``page_plan`` 的兼容投影。
    """
    display_start_override_ms: Optional[int] = None
    """本行「上屏时刻」手动覆盖（毫秒）。None = 按全局提前入场自动计算。
    由字幕轨道拖动写入，随项目文件持久化；覆盖值优先于自动布局。"""
    display_end_override_ms: Optional[int] = None
    """本行「消失时刻」手动覆盖（毫秒）。None = 按全局延迟退场自动计算。"""
    animation_override: Optional[LineAnimationOverride] = None
    """逐行动画覆盖；None = 继承全局 ``Style`` 的入场/退场设置。"""
    guide_symbol: Optional[GuideSymbol] = None
    """可选导唱符；可插在正文前或替代行首标记，但不改变源 ``chars`` 索引。"""
    inline_guide_symbols: dict[int, GuideSymbol] = field(default_factory=dict)
    """按源 ``chars`` 索引保存的行内 SVG 字形替换；原字符与打轴时间保持不变。"""
    wipe_reverse: bool = False
    """整行时间戳原本严格逆序；加载时已镜像理顺为顺序，仅走字反向。

    由 :func:`normalize_reversed_wipe_lines` 在源入口写入——源文件
    （.sug / LRC / N3）保持原始逆序数据，每次加载重新理顺；用户在项目
    UI 右键写入的 :attr:`wipe_reverse_override` 会在项目加载与源重载入口
    回放并改写本标记。出入场 / 显示窗口 / 分页等一切时间计算按理顺后的
    普通行处理，只有 wipe（横排从右往左、竖排从下往上）消费本标记。"""
    wipe_reverse_override: Optional[bool] = None
    """手动反向走字覆盖：``None`` = 按源文件逆序检测自动判定，``True``/``False``
    = 手动指定。由项目 UI（字幕轨道 / 歌词列表右键）写入，随 ``.yurika``
    持久化并跨源重载保留；渲染消费的仍是 :attr:`wipe_reverse` 有效值。"""
    volume_head_override: Optional[bool] = None
    """音量柱挂载行覆盖（特效行开关）：``None`` = 默认段首模式（只挂每段
    首行），``True`` = 本行强制挂柱组（非段首也可），``False`` = 本行强制
    不挂（段首也不挂）。与 :attr:`wipe_reverse_override` 同款三态单字段
    ——挂载判定没有源数据自动检测层，不需要拆有效值/意图两个字段。"""
    volume_duration_override_ms: Optional[int] = None
    """音量柱逐行有效倒数时长覆盖（毫秒）：``None`` = 跟随全局音量柱
    ``duration - waiting``；非 ``None`` 时覆盖本行音量柱的倒数长度（拖动
    或双击轨道音量柱块写入），保持最后逐柱填充速度不变、优先缩短或延长
    闪烁阶段，且保留该行倒数前的前置等待时间与入场把手。"""
    lit_head_override: Optional[bool] = None
    """指示灯挂载行覆盖（特效行开关）：语义同 :attr:`volume_head_override`，
    独立控制形状灯组（两模块可在同一行分别覆盖）。"""
    post_filter_override: Optional[LinePostFilterOverride] = None
    """本行的画面后期；未指定时随全局滤镜和参数实时变化。"""
    decoration_context: DecorationContext | None = field(default=None, kw_only=True, repr=False)


@dataclass(frozen=True)
class SubtitleLoadingSettings:
    """Rules used to turn one subtitle source into explicit sections and pages."""

    time_gap_section_enabled: bool = True
    section_gap_ms: int = 3100
    blank_line_section_enabled: bool = False
    """空行默认只翻页、不切段（与「空行识别为分页」二选一，也可都不开）。"""
    blank_line_page_enabled: bool = True
    rows_per_page: int = 2
    allocate_layout_by_actual_rows: bool = False
    apply_sug_export_compensation: bool = True
    """读取 ``.sug`` 时是否应用打轴模块（SUG）「设置 → 导出 → 软件导出补偿」
    （``export.software_compensation_ms``）。补偿叠加在 ``.sug`` 自带的导出
    偏移之上，与 SUG 导出 LRC 的口径一致；不影响 LRC ``@Offset`` 元数据与
    ``style.timing_offset_ms``。仅在重新解析 ``.sug`` 文件时生效。"""

    keep_singer_label_text: bool = False
    """加载 ``.lrc`` 时，带 ``@Emoji`` 触发的 ``【演唱者名】`` 标签是否也
    保留文本（不再替换为头像）。

    ``【…】`` 标签始终被识别为角色切换；没有 ``@Emoji`` 触发的标签无论
    开关如何都按可见文本保留在歌词里。开启后连 ``@Emoji`` 触发的标签也
    保留原文，头像不再替换该标签。对 ``.sug`` 无影响（其歌手是逐字数据，
    本就没有 ``【…】`` 文本）。"""

    sug_singer_guide_each_line: bool = False
    """读取 .sug 时，同一演唱者连唱多行也在每行开头插入对应的 @Emoji 导唱符。"""


@dataclass
class TrackPage:
    """One persisted subtitle page.

    ``line_count`` counts renderable lyric lines, not source blank lines and not
    the capacity of the selected layout.
    """

    line_count: int
    layout_id: str = "default"


@dataclass
class TrackSection:
    pages: list[TrackPage] = field(default_factory=list)


@dataclass
class TrackPagePlan:
    sections: list[TrackSection] = field(default_factory=list)


def sug_lyric_cells(cells: tuple[str, ...]) -> tuple[str, ...]:
    """匹配 SUG 歌词时忽略可选的行首头像，保留句中换人的标记。"""
    if cells and cells[0].startswith("【") and cells[0].endswith("】"):
        return cells[1:]
    return cells


def sug_singer_guide_shift(previous: tuple[str, ...], line: TimingLine) -> int:
    """同一句 .sug 歌词仅增删行首的【演唱者】单元时，返回原有字符的下标变化。"""
    offset = len(line.chars) - len(previous)
    if line.sug_line_id is None or abs(offset) != 1 or not previous or not line.chars:
        return 0
    current = tuple(char.text for char in line.chars)
    longer, shorter = (current, previous) if offset > 0 else (previous, current)
    return offset if sug_lyric_cells(longer) == shorter else 0


def guide_symbol_has_visual(symbol: object) -> bool:
    """是否是能真正画出东西的导唱符：SVG 轮廓，或 ``@Emoji`` 这类位图小头像。

    位图导唱符没有 ``path_commands``，早期只按轮廓判断的校验会把它当成非法值
    整条丢弃（行内小头像因此在保存/撤销/逐字符编辑里消失）。位图两侧（走字
    前/后）任一有图片即视为可见；两侧都留空则整侧透明，不占视觉。
    """
    if not isinstance(symbol, GuideSymbol):
        return False
    return bool(symbol.path_commands) or (
        symbol.kind == "bitmap"
        and bool(symbol.bitmap_before_path or symbol.bitmap_after_path)
    )


def guide_symbol_replaces_prefix(symbol: Optional[GuideSymbol]) -> bool:
    """该行级导唱符是否占用行首打轴单元（而不是额外插在正文之前）。

    ``@Emoji`` 小头像与「行前导唱符」都属于后者：它们不替代任何真实字符，因此
    行首标记替换必须绕开 ``TimingLine.guide_symbol`` 这个唯一槽位，改用行内替换，
    否则会把小头像顶掉。
    """
    return isinstance(symbol, GuideSymbol) and bool(symbol.replacement_prefix)


def guide_symbol_replacement_count(
    line: TimingLine, symbol: Optional[GuideSymbol] = None
) -> int:
    """返回可安全替换的行首打轴单元数；源歌词变化时返回 0。"""
    guide = symbol if symbol is not None else line.guide_symbol
    if guide is None or not guide.replacement_prefix:
        return 0
    prefix = tuple(guide.replacement_prefix)
    if max(int(guide.count), 1) != len(prefix):
        return 0
    if len(line.chars) <= len(prefix):
        return 0
    if tuple(char.text for char in line.chars[: len(prefix)]) != prefix:
        return 0
    return len(prefix)


REPLACEMENT_ANCHOR_CHARS = 4


def guide_symbol_replacement_anchor(line: TimingLine, count: int) -> tuple[str, ...]:
    """取替换点之后的可见字符锚点（用于结构变化后的错位复核）。"""
    return tuple(
        char.text
        for char in line.chars[count : count + REPLACEMENT_ANCHOR_CHARS]
    )


def guide_symbol_replacement_anchored(
    line: TimingLine, symbol: Optional[GuideSymbol] = None
) -> bool:
    """前缀替换是否仍锚定在原歌词内容上（而非仅行首标记巧合匹配）。

    无锚点的旧符号返回 True，保持既有宽松行为；有锚点时要求替换点之后
    的可见文字仍以锚点开头（换行可截短/续长行尾，按短侧逐字比较），
    SUG 换行把导唱符挪到另一句歌词时即失配。
    """
    guide = symbol if symbol is not None else line.guide_symbol
    count = guide_symbol_replacement_count(line, guide)
    if count == 0:
        return False
    anchor = guide.replacement_anchor if guide is not None else ()
    if not anchor:
        return True
    visible = tuple(char.text for char in line.chars[count:])
    compare_len = min(len(anchor), len(visible))
    return compare_len > 0 and visible[:compare_len] == anchor[:compare_len]


def line_visible_chars(line: TimingLine) -> list[TimingChar]:
    """歌词预览/角色编辑中可见的真实字符（排除已被导唱符替代的前缀）。"""
    return line.chars[guide_symbol_replacement_count(line) :]


@dataclass
class RubyAnnotation:
    """单个 ``@RubyN`` 注音条目。

    对应导出器的格式 ``@RubyN=漢字,読み[t1][t2]...,pos1,pos2``：

    - ``kanji``：基底字（汉字 / 假名）
    - ``reading``：读音去掉 mora 时间戳后的纯文本
    - ``reading_part_ms``：mora 时间戳序列（毫秒，与原始 ``[t]`` 数量相同）
    - ``reading_parts``：被内嵌时间戳分开的原始读音 part；连续时间戳会保留空 part
    - ``pos_start_ms`` / ``pos_end_ms``：本条注音在歌曲时间轴上的生效区间
    - ``target_line_index``：目标所在行在 ``TimingTrack.lines`` 中的下标
    - ``target_char_start`` / ``target_char_end``：目标正文字符的**行内**半开区间

    ``target_*`` 是加载时定死的权威目标。``.sug`` 的逐字注音本来就带精确索引，
    RL / nicokara 的 ``@RubyN`` 则在解析时按 N3 的位置驱动算法解析一次。两者都填
    这两个字段后，渲染侧不再需要按 ``kanji`` 回头做文本搜索——那套搜索只能返回
    一个出现，同一基字在一行内重复时（``ケロケロケロ…``）会把全部注音叠到第一个
    出现上，长短基字重叠时（``呼`` 与 ``呼吸``）又会两条都画出来。

    ``target_line_index`` 解决另一半问题：多轨（主唱 / 和声）时间重叠时，只靠
    ``pos_*`` 时间窗无法判定注音属于哪一行；若两行恰好在同一下标是同一个字，
    另一行的注音就会被一起画上去。有了行下标就是事实而非推断。

    三者均为 ``None`` 表示旧数据，此时回落到历史的文本 + 时间匹配。
    """

    kanji: str
    reading: str
    reading_part_ms: list[int] = field(default_factory=list)
    pos_start_ms: int = 0
    pos_end_ms: int = 0
    reading_parts: list[str] = field(default_factory=list)
    target_line_index: Optional[int] = None
    target_char_start: Optional[int] = None
    target_char_end: Optional[int] = None


@dataclass
class TimingTrackMeta:
    """歌曲元数据（来自文件尾部 ``@Title`` / ``@Artist`` 等标签）。"""

    title: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None
    tagging_by: Optional[str] = None
    silence_ms: int = 0
    """``@SilencemSec``：曲首静音长度（毫秒）。"""
    offset_ms: int = 0
    """``@Offset``：全局时间偏移（毫秒，有符号）。"""
    head_offset_ms: int = 0
    """``@HeadOffset``：行首时间戳偏移（毫秒，有符号）。

    加载入口已按 N3 语义把它烘焙进每行行首共享时间戳（正值延后、负值提前，
    见 :func:`apply_head_offset`），本字段承载原值供追溯。LRC 与 ``.sug``
    直读同口径——SUG 的 nicokara 标签本就是给下游渲染软件消费的。
    """
    custom: list[str] = field(default_factory=list)
    """无法识别的自定义尾部行（原样保留，便于 round-trip）。"""


@dataclass
class TrackDisplayTiming:
    """副字幕轴的显示时间策略（主轨不使用，恒用全局 Style）。

    ``follow_main=True``（默认，含全部旧工程）时该轴 effective style 就是
    全局 Style——主轴改时间该轴即时跟随；``overrides`` 被忽略。关闭跟随后
    ``overrides`` 以绝对值记录该轴自己的时间卡片字段（含防重叠开关与残余
    冲突策略，键为 ``_STYLE_TIMING_FIELDS`` 中 ``TRACK_TIMING_FIELDS``
    收录的字段名），通过 ``Style.with_timing`` 叠加出该轴的 effective
    style。重新开启跟随时 ``overrides`` 整体清空，回到推送语义。
    """

    follow_main: bool = True
    overrides: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceLineGroup:
    """Explicit, persisted selection from a file with separate time sequences."""

    start: int
    end: int
    structure_digest: str


@dataclass
class TimingTrack:
    """解析 SUG 项目或 Nicokara LRC 后的完整中间表示。"""

    meta: TimingTrackMeta = field(default_factory=TimingTrackMeta)
    lines: list[TimingLine] = field(default_factory=list)
    rubies: list[RubyAnnotation] = field(default_factory=list)
    page_plan: Optional[TrackPagePlan] = None
    """Authoritative section/page structure used by preview and export.

    ``None`` keeps the legacy path available for bare parser callers and old
    unit tests.  A render project normalizes this field before presentation.
    """
    display_timing: TrackDisplayTiming = field(default_factory=TrackDisplayTiming)
    """按轴显示时间策略：主轨恒跟随全局；副轴默认跟随，可单独覆盖。"""
    loading_settings_mode: Literal["global", "custom"] = "global"
    loading_settings: Optional[SubtitleLoadingSettings] = None
    loading_settings_snapshot: SubtitleLoadingSettings = field(
        default_factory=SubtitleLoadingSettings
    )
    """Settings that most recently produced the persisted page plan."""
    source_line_group: Optional[SourceLineGroup] = None
    """Opt-in source slice; ordinary sources keep the whole-file contract."""
    sug_source_id: tuple[str, str, str | None] | None = field(default=None, compare=False)
    """Stable SUG project, editing track and optional group IDs, independent of content."""

    @property
    def char_count(self) -> int:
        return sum(len(line.chars) for line in self.lines)

    @property
    def non_blank_line_count(self) -> int:
        return sum(1 for line in self.lines if not line.is_blank)

    @property
    def singer_options(self) -> list[tuple[int, str]]:
        seen: set[int] = set()
        options: list[tuple[int, str]] = []
        for line in self.lines:
            if line.singer_id is None or line.singer_label is None:
                continue
            if line.singer_id in seen:
                continue
            seen.add(line.singer_id)
            options.append((line.singer_id, line.singer_label))
        return options

    @property
    def sole_role(self) -> Optional[str]:
        """全部可见歌词都属于同一个角色时返回它；有未标角色的字就返回 ``None``。"""
        labels = {
            ch.role_label or None
            for line in self.lines
            for ch in line_visible_chars(line)
            if ch.text.strip()
        }
        return labels.pop() if len(labels) == 1 and len(self.role_options) == 1 else None

    @property
    def role_options(self) -> list[str]:
        """字幕里出现过的「角色 / 配色」标签，按首次出现顺序去重。

        覆盖面与 :func:`remap_track_role_labels` 对齐：行前导唱符、行内
        导唱符与可见字符的标签都算「出现过」，否则只挂在行内导唱符上的
        角色对角色清单统计不可见。
        """
        seen: set[str] = set()
        options: list[str] = []
        for line in self.lines:
            if line.guide_symbol is not None:
                for label in guide_symbol_role_labels(line.guide_symbol):
                    if label and label not in seen:
                        seen.add(label)
                        options.append(label)
            for inline in line.inline_guide_symbols.values():
                for label in guide_symbol_role_labels(inline):
                    if label and label not in seen:
                        seen.add(label)
                        options.append(label)
            for ch in line_visible_chars(line):
                label = ch.role_label
                if label and label not in seen:
                    seen.add(label)
                    options.append(label)
        return options


@dataclass(frozen=True)
class TrackRoleRowsAssignment:
    """Undo-ready result of assigning one role to multiple timing rows."""

    role_label: Optional[str]
    rows: tuple[int, ...]
    old_values: tuple[object, ...]
    new_values: tuple[object, ...]
    includes_guide_symbols: bool


def assign_role_to_track_rows(
    track: TimingTrack,
    rows: list[int],
    role_name: str,
) -> Optional[TrackRoleRowsAssignment]:
    """Assign a role to valid lyric rows and return stable history values."""

    valid_rows = tuple(
        sorted(
            {
                int(row)
                for row in rows
                if 0 <= int(row) < len(track.lines)
                and track.lines[int(row)].chars
                and not track.lines[int(row)].is_blank
            }
        )
    )
    if not valid_rows:
        return None
    label = role_name.strip() if role_name else None
    includes_guide_symbols = any(
        track.lines[row].guide_symbol is not None for row in valid_rows
    )
    if includes_guide_symbols:
        old_values = tuple(
            (
                track.lines[row].guide_symbol,
                tuple(char.role_label for char in track.lines[row].chars),
            )
            for row in valid_rows
        )
        new_values = tuple(
            (
                guide_symbol_with_role_labels(
                    track.lines[row].guide_symbol,
                    [label] * max(int(track.lines[row].guide_symbol.count), 1),
                )
                if track.lines[row].guide_symbol is not None
                else None,
                tuple(label for _char in track.lines[row].chars),
            )
            for row in valid_rows
        )
        if old_values == new_values:
            return None
        for row, (symbol, labels) in zip(valid_rows, new_values):
            track.lines[row].guide_symbol = symbol
            for char, value in zip(track.lines[row].chars, labels):
                char.role_label = value
    else:
        old_values = tuple(
            tuple(char.role_label for char in track.lines[row].chars)
            for row in valid_rows
        )
        new_values = tuple(
            tuple(label for _char in track.lines[row].chars) for row in valid_rows
        )
        if old_values == new_values:
            return None
        for row, labels in zip(valid_rows, new_values):
            for char, value in zip(track.lines[row].chars, labels):
                char.role_label = value
    return TrackRoleRowsAssignment(
        role_label=label,
        rows=valid_rows,
        old_values=old_values,
        new_values=new_values,
        includes_guide_symbols=includes_guide_symbols,
    )


def remap_track_role_labels(
    track: TimingTrack, mapping: dict[str, Optional[str]]
) -> bool:
    """把轨道里对角色的**引用**整体改名或清空，返回是否真的改动过。

    角色在数据模型里是按名字字符串存在每个可着色元素上的，方案表只是"名字 →
    样式"的查表。重命名角色如果只换方案表的键，这些引用就变成悬空名——渲染时
    查不到方案、回落全局默认，但名字还留在内容里，于是又会被
    ``TimingTrack.role_options`` 反推出来，表现为界面上同时存在新旧两个角色。

    ``mapping`` 的值为新名表示改名，为 ``None`` 表示清空（该元素回到默认样式）。
    """

    changed = False
    for line in track.lines:
        override = line.animation_override
        if override and override.particle_settings is not None:
            settings = override.particle_settings.remap_role(mapping)
            if settings != override.particle_settings:
                line.animation_override = replace(override, particle_settings=settings)
                changed = True
        for char in line.chars:
            label = char.role_label
            if label in mapping:
                char.role_label = mapping[label]
                changed = True
        symbol = line.guide_symbol
        if symbol is not None:
            labels = list(guide_symbol_role_labels(symbol))
            if any(label in mapping for label in labels):
                line.guide_symbol = guide_symbol_with_role_labels(
                    symbol,
                    [
                        mapping[label] if label in mapping else label
                        for label in labels
                    ],
                )
                changed = True
        for index, inline in list(line.inline_guide_symbols.items()):
            labels = list(guide_symbol_role_labels(inline))
            if any(label in mapping for label in labels):
                line.inline_guide_symbols[index] = guide_symbol_with_role_labels(
                    inline,
                    [
                        mapping[label] if label in mapping else label
                        for label in labels
                    ],
                )
                changed = True
    return changed


def line_time_reversed(line: "TimingLine") -> bool:
    """字符起点到行末的完整边界序列是否全部严格逆序。

    行末时间戳必须存在，且 ``[*char_starts, end_ms]`` 的每个相邻对都严格
    递减；缺行末、等值、局部乱序，或字符逆序但行末回到更晚时刻，均属于
    非法/非反向 wipe 数据，不触发兼容。单字符行只要行末早于字符起点也成立。
    """
    if not line.chars or line.end_ms is None:
        return False
    boundaries = [*(int(ch.start_ms) for ch in line.chars), int(line.end_ms)]
    return all(
        boundaries[index + 1] < boundaries[index]
        for index in range(len(boundaries) - 1)
    )


def normalize_reversed_wipe_lines(track: "TimingTrack") -> None:
    """把整行时间戳严格逆序的行在加载入口镜像理顺为顺序，并打逆序标记。

    仅接受包含行末时间戳在内的完整边界序列严格递减，例如
    ``[5]A[3]B[2]C[1]``；字符 ``[3, 2, 1]`` 但行末为 ``4`` 属于非法输入，
    不触发本兼容。合法序列以首、末边界为轴整体镜像，间隙集合不变，理顺后
    所有时间计算（出入场、显示窗口、分页、注音归属）与普通顺序行一致；
    仅 ``wipe_reverse`` 标记让走字反向消费。

    例：``[5]A[3]B[2]C[>1]`` → ``[1]A[3]B[4]C[>5]``。

    理顺是幂等的：顺序行（含已理顺行）不满足严格逆序，直接跳过。
    """
    for line in track.lines:
        if line.is_blank or not line_time_reversed(line):
            continue
        chars = line.chars
        starts = [int(ch.start_ms) for ch in chars]
        axis_low = int(line.end_ms)
        axis_high = starts[0]

        def mirror(value: int) -> int:
            return axis_low + axis_high - value

        for ch in chars:
            ch.start_ms = mirror(int(ch.start_ms))
            if ch.pause_release_ms is not None:
                ch.pause_release_ms = mirror(int(ch.pause_release_ms))
        line.end_ms = axis_high
        line.wipe_reverse = True


def _is_combining_lead(text: str) -> bool:
    """文本是否以组合记号开头（需要并入前一个字符单元格）。"""
    return bool(text) and unicodedata.category(text[0]) in {"Mn", "Mc", "Me"}


def normalize_ruby_annotation_text(ruby: RubyAnnotation) -> None:
    """对注音字段做 NFC 组合，与正文组合后的单元格保持同一书写形式。

    ``reading_parts`` 的时间戳边界不可移动：逐 part 组合后按拼接结果重写
    ``reading``，跨边界的分解序列（part 尾基字 + part 首浊点）在拼接串里
    保持分解，``len(parts) == len(reading_part_ms) + 1`` 与
    ``"".join(parts) == reading`` 两条一致性校验仍然成立。
    """
    kanji = unicodedata.normalize("NFC", ruby.kanji)
    if ruby.reading_parts:
        parts = [unicodedata.normalize("NFC", part) for part in ruby.reading_parts]
        # reading 一律取拼接结果：NFC(reading) 会跨 part 边界组合而拼接不会，
        # 只有拼接口径能保住 ``"".join(parts) == reading`` 的一致性校验。
        reading = "".join(parts)
    else:
        parts = list(ruby.reading_parts)
        reading = unicodedata.normalize("NFC", ruby.reading)
    if (kanji, reading, parts) != (ruby.kanji, ruby.reading, ruby.reading_parts):
        ruby.kanji = kanji
        ruby.reading = reading
        ruby.reading_parts = parts


def _normalize_line_combining_chars(line: TimingLine) -> tuple[list[int], set[int]]:
    """行内把组合记号单元格并入基字并做 NFC，返回 ``(旧下标→新单元格, 被吸收集)``。

    日文歌词常见「テ + U+3099」分解形浊点：逐字排版把组合浊点当独立
    单元格测量，孤立浊点的墨迹盒按自身极小 advance 放大后比全角假名还
    宽，产生大片空隙还吃一份字间距（issue #14）。合并到基字单元格后，
    对合并文本做 NFC 规范组合（テ+゙→デ、は+゚→ぱ），与直接输入合成形的
    排版完全一致；无合成形的组合（な+゙ 等）保持分解但同格渲染。

    被并入的单元格携带的行末语义（pause_release / explicit_end）与
    checkpoint 移交基字（仅填补基字没有的部分）；起始时间以基字为准。
    """
    original = list(line.chars)
    cell_of: list[int] = []
    removed: set[int] = set()
    kept: list[TimingChar] = []
    for old_index, ch in enumerate(original):
        text = unicodedata.normalize("NFC", ch.text)
        if kept and _is_combining_lead(text):
            base = kept[-1]
            base.text = unicodedata.normalize("NFC", base.text + text)
            if base.pause_release_ms is None and ch.pause_release_ms is not None:
                base.pause_release_ms = ch.pause_release_ms
            if not base.explicit_end and ch.explicit_end:
                base.explicit_end = ch.explicit_end
            if ch.checkpoint_ms:
                merged_checkpoints = sorted(
                    set((base.checkpoint_ms or [])) | set(ch.checkpoint_ms)
                )
                base.checkpoint_ms = merged_checkpoints or None
            removed.add(old_index)
            cell_of.append(len(kept) - 1)
            continue
        if text != ch.text:
            ch.text = text
        kept.append(ch)
        cell_of.append(len(kept) - 1)
    if removed:
        line.chars[:] = kept
        line.inline_guide_symbols = {
            cell_of[index]: symbol
            for index, symbol in sorted(line.inline_guide_symbols.items())
            if 0 <= index < len(cell_of)
        }
        _shift_span_fields_after_merge(original, removed)
    return cell_of, removed


def _shift_span_fields_after_merge(original: list[TimingChar], removed: set[int]) -> None:
    """共享时间块的 ``span_index`` / ``span_count`` 随合并收缩同步平移。"""
    span_members: dict[tuple[Optional[int], Optional[int]], list[int]] = {}
    for old_index, ch in enumerate(original):
        if ch.source_span_start_ms is None or ch.source_span_end_ms is None:
            continue
        key = (ch.source_span_start_ms, ch.source_span_end_ms)
        span_members.setdefault(key, []).append(old_index)
    for members in span_members.values():
        dropped = sorted(index for index in members if index in removed)
        if not dropped:
            continue
        for index in members:
            if index in removed:
                continue
            ch = original[index]
            ch.source_span_index -= sum(1 for d in dropped if d < index)
            ch.source_span_count -= len(dropped)


def normalize_combining_chars_in_lines(lines: list[TimingLine]) -> None:
    """逐行合并组合记号（调用方尚未构建注音，无 target 下标需要平移）。"""
    for line in lines:
        if line.chars:
            _normalize_line_combining_chars(line)


def normalize_combining_chars(track: TimingTrack) -> None:
    """合并组合记号并平移注音目标下标，注音字段一并 NFC（见行级函数文档）。"""
    for line_index, line in enumerate(track.lines):
        if not line.chars:
            continue
        cell_of, removed = _normalize_line_combining_chars(line)
        if not removed:
            continue
        for ruby in track.rubies:
            if ruby.target_line_index != line_index:
                continue
            if ruby.target_char_start is None or ruby.target_char_end is None:
                continue
            start = int(ruby.target_char_start)
            end = int(ruby.target_char_end)
            if not (0 <= start < len(cell_of) and start < end <= len(cell_of)):
                continue
            ruby.target_char_start = cell_of[start]
            ruby.target_char_end = cell_of[end - 1] + 1
    for ruby in track.rubies:
        normalize_ruby_annotation_text(ruby)


def apply_head_offset(track: "TimingTrack") -> None:
    """把 ``@HeadOffset`` 烘焙进每行行首共享时间戳（N3 语义，就地修改）。

    每行第一个带时间戳的字——连同与它共享该时间戳的行首继承字 / 同刻空格
    ——整体平移 ``meta.head_offset_ms``，行内其余时间戳不动（正值延后、负值
    提前）。负值不早于 0；正值不越过行内下一个不同时间戳（或行尾），保持
    走字区间单调。行的上屏窗口由行首时间戳派生，随之一同移动；挂在行首组
    上的 ruby ``pos_start_ms``（及同刻 ``pos_end_ms``）同步平移。空行不参与。

    LRC 与 ``.sug`` 两个加载入口都在逆序行理顺（
    :func:`normalize_reversed_wipe_lines`）之后调用本函数——SUG 的 nicokara
    标签本就是导出给下游渲染软件消费的，本渲染模块同为下游，``.sug`` 直读
    与 LRC 交换走同一语义。
    """
    delta = int(getattr(track.meta, "head_offset_ms", 0) or 0)
    if delta == 0:
        return
    for line_index, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            continue
        head = int(line.chars[0].start_ms)
        # 行首共享同一时间戳的最大前缀：继承字 + 首个带时间戳字 + 同刻空格
        count = 1
        while (
            count < len(line.chars)
            and int(line.chars[count].start_ms) == head
        ):
            count += 1
        new_head = max(0, head + delta)
        if delta > 0:
            if count < len(line.chars):
                limit = int(line.chars[count].start_ms)
            elif line.end_ms is not None:
                limit = int(line.end_ms)
            else:
                limit = None
            if limit is not None:
                new_head = min(new_head, limit)
        if new_head == head:
            continue
        for ch in line.chars[:count]:
            ch.start_ms = new_head
        for ruby in track.rubies:
            if ruby.target_line_index != line_index:
                continue
            if ruby.target_char_start is None or ruby.target_char_start >= count:
                continue
            if ruby.pos_start_ms == head:
                ruby.pos_start_ms = new_head
            if ruby.pos_end_ms == head:
                ruby.pos_end_ms = new_head


def timing_line_start_ms(line: TimingLine) -> int:
    """行内首个可唱元素的时刻；导唱符存在时它就是虚拟首字符。"""
    if not line.chars:
        return 0
    start = int(line.chars[0].start_ms)
    if line.guide_symbol is not None:
        if (
            line.guide_symbol.replacement_prefix
            or line.guide_symbol.prefix_timing == "anchored"
        ):
            return start
        start -= (
            max(int(line.guide_symbol.duration_ms), 0)
            * max(int(line.guide_symbol.count), 1)
        )
    return start


# ---------------------------------------------------------------------------
# 渲染项目持久化模型（``.yurika``）
# ---------------------------------------------------------------------------


@dataclass
class SubtitleSource:
    """字幕源引用（优先 SUG 项目，也兼容 Nicokara 逐字 LRC）。"""

    path: str = ""
    singer_filter: Optional[list[int]] = None
