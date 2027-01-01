"""字幕动画选择目录：标签与样式可合并，项目字段始终使用原有渲染 ID。"""
from dataclasses import dataclass

from .timing import (
    CHARACTER_MOTION_ANIMS, ENTRY_CHARACTER_MOTION_LABELS, EXIT_CHARACTER_MOTION_LABELS,
    ENTRY_GEO_ANIMS, EXIT_GEO_ANIMS, ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS,
    ENTRY_STRETCH_ANIMS, EXIT_STRETCH_ANIMS, VISUAL_EXIT_LABELS,
)


# 逐字动作既可用于整行，也可限制在某个角色的字上。
CELL_ENTRY_OPTIONS = (("弹性下落", "drop"), ("轻盈上浮", "float"), ("弹性放大", "pop"))
CELL_EXIT_OPTIONS = (("下坠", "drop"), ("上浮", "float"), ("弹性收缩", "pop"))
CELL_SING_OPTIONS = (("回弹", "bounce"), ("上跳", "lift"), ("摇摆", "swing"))
CELL_TRANSITIONS = frozenset(key for _, key in (*CELL_ENTRY_OPTIONS, *CELL_EXIT_OPTIONS))
CELL_SINGING = frozenset(key for _, key in CELL_SING_OPTIONS)

_LONG_ANIMATIONS = frozenset((
    "text_scramble", "feather_burst", "petal_burst",
    "butterfly_flight", "dandelion_drift", "bubble_pop",
    "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
    "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
    "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
))

_SWORD_DURATIONS_MS = {
    "iai_slash": 300,
    "swallow_return": 450,
    "twin_blades": 500,
    "crescent_slash": 600,
    "sword_rain": 700,
    "rift_slash": 650,
    "ink_slash": 550,
    "lightning_cut": 400,
    "piercing_arrow": 550,
    "blade_storm": 750,
    "snow_moon_flower": 1000,
}


def animation_selection(field: str, value: str, duration_field: str, current_ms: int) -> dict[str, str | int]:
    """手动选中时为需要完整动作的动画留出时间。加载工程时不改写时长。"""
    changes: dict[str, str | int] = {field: value}
    if current_ms == 300:
        suggested = _SWORD_DURATIONS_MS.get(value, 1000 if value in _LONG_ANIMATIONS else current_ms)
        if suggested != current_ms:
            changes[duration_field] = suggested
    return changes


@dataclass(frozen=True)
class AnimationGroupSpec:
    """动画列表中的分类页，包括分组标题和原始效果 ID。"""

    key: str
    tab_label: str
    header_label: str
    values: tuple[str, ...]


# 同族变体只在弹出菜单占一行。这里按用户看到的动作归类，底层渲染 ID 和存档顺序保持独立。
def _animation_groups(entering: bool) -> tuple[AnimationGroupSpec, ...]:
    simple = CELL_ENTRY_OPTIONS if entering else CELL_EXIT_OPTIONS
    motions = ENTRY_CHARACTER_MOTION_LABELS if entering else EXIT_CHARACTER_MOTION_LABELS
    return (
        AnimationGroupSpec("basic", "基础", "基础动画", (
            "fade", "slide_in" if entering else "slide_out", "rise", "pudding_bounce", "char_fade",
            "glow_in" if entering else "glow_out", *(key for _, key in simple),
        )),
        AnimationGroupSpec("char", "逐字", "逐字动态", (
            "char_drip", "utopia", "tracking_in" if entering else "scatter_out",
            "wave_in" if entering else "converge_out", "chime_sway", "tidal_wave", "string_pluck", *motions,
        )),
        AnimationGroupSpec("shape", "变形", "几何变形", (
            "spin_flip", "stretch_in" if entering else "stretch_out", "random_zoom",
            "black_hole", "space_fold", "water_refraction", "mirror_flip",
        )),
        AnimationGroupSpec("sword", "剑技", "剑技", ("dimension_slash", *_SWORD_DURATIONS_MS)),
        AnimationGroupSpec("dissolve", "消散", "消散破碎", (
            "noise", "assemble_in" if entering else "dissolve_out", "wind_dissolve", "burn_erosion",
            "crystal_shatter", "paper_tear", "ink_bleed", "sumi_flow", "water_mist",
        )),
        AnimationGroupSpec("morph", "幻化", "笔画幻化", (
            "feather_burst", "petal_burst", "butterfly_flight", "dandelion_drift", "bubble_pop",
            "firefly_dance", "paper_crane", "gold_leaf", "light_threads", "senko_hanabi", "glass_chime",
        )),
        AnimationGroupSpec("signal", "信号", "数字信号", (
            "crt", "signal_glitch", "vhs_rewind", "tape_warp", "hologram",
            "split_flap", "data_decode", "text_scramble", "digital_dissolve", "pixel_rebuild",
        )),
        AnimationGroupSpec("light", "光影", "光影特效", (
            "komorebi", "train_windows", "moonbeam", "lens_focus", "long_exposure", "backlight",
            "prism_dispersion", "film_burn", "eclipse", "neon_tube", "bell_echo",
        )),
        AnimationGroupSpec("particle", "粒子", "装饰粒子", (
            "sparkle", "ripple", "note", "heart", "flame", "feather", "lightning", "petal", "snow", "snow_solid",
            "stardust", "iridescent_dust",
        )),
    )


ENTRY_ANIMATION_GROUPS = _animation_groups(True)
EXIT_ANIMATION_GROUPS = _animation_groups(False)


ENTRY_ANIMATION_OPTIONS = (
    ("无", "none"),
    ("淡入", "fade"),
    ("滑入", "slide_in"),
    ("布丁回弹", "pudding_bounce"),
    ("上移", "rise"),
    ("逐文字渐显", "char_fade"),
    ("文字垂下", "char_drip"),
    ("旋转翻转", "spin_flip"),
    ("Utopia", "utopia"),
    ("噪点溶解", "noise"),
    ("字距收拢", "tracking_in"),
    ("波浪上浮", "wave_in"),
    ("逐字拉伸入场", "stretch_in"),
    ("辉光浮现", "glow_in"),
    ("粒子拼接", "assemble_in"),
    ("星光闪烁", "sparkle"),
    ("涟漪光环", "ripple"),
    ("音符飘出", "note"),
    ("爱心飘出", "heart"),
    ("火焰燃起", "flame"),
    ("羽毛飘入", "feather"),
    ("闪电劈落", "lightning"),
    ("花瓣飘入", "petal"),
    ("雪花飘入·镂空", "snow"),
    ("雪花飘入·实心", "snow_solid"),
    ("随机缩放", "random_zoom"),
    *((label, key) for key, label in VISUAL_EXIT_LABELS.items()),
    *((label, key) for key, label in ENTRY_CHARACTER_MOTION_LABELS.items()),
    *CELL_ENTRY_OPTIONS,
)

EXIT_ANIMATION_OPTIONS = (
    ("无", "none"),
    ("淡出", "fade"),
    ("滑出", "slide_out"),
    ("布丁回弹", "pudding_bounce"),
    ("上移", "rise"),
    ("逐文字渐隐", "char_fade"),
    ("文字垂出", "char_drip"),
    ("旋转翻转", "spin_flip"),
    ("Utopia", "utopia"),
    ("噪点溶解", "noise"),
    ("碎散爆开", "scatter_out"),
    ("收拢消散", "converge_out"),
    ("逐字拉伸退场", "stretch_out"),
    ("辉光消散", "glow_out"),
    ("粒子消散", "dissolve_out"),
    ("星光闪烁", "sparkle"),
    ("涟漪光环", "ripple"),
    ("音符飘出", "note"),
    ("爱心飘出", "heart"),
    ("火焰烧尽", "flame"),
    ("羽毛飘散", "feather"),
    ("闪电消散", "lightning"),
    ("花瓣飘散", "petal"),
    ("雪花飘出·镂空", "snow"),
    ("雪花飘出·实心", "snow_solid"),
    ("随机缩放", "random_zoom"),
    *((label, key) for key, label in VISUAL_EXIT_LABELS.items()),
    *((label, key) for key, label in EXIT_CHARACTER_MOTION_LABELS.items()),
    *CELL_EXIT_OPTIONS,
)

FX_SING_OPTIONS = (
    ("无", "none"),
    ("星光闪烁", "twinkle"),
    ("星光闪烁（旧版）", "twinkle_classic"),
    ("音符飘出", "note"),
    ("爱心飘出", "heart"),
    ("火焰燃烧", "flame"),
    ("涟漪光环", "ripple"),
    ("花瓣飘动", "petal"),
    ("羽毛飘动", "feather"),
    ("闪电闪烁", "lightning"),
    ("雪花飘动·镂空", "snow"),
    ("雪花飘动·实心", "snow_solid"),
    ("猫爪点拍", "paw_stamp"),
    ("液滴", "drip"),
    ("气泡", "bubble"),
    ("糖粒", "sprinkle"),
    ("月牙跃起", "moon_jump"),
)

SCANLINE_EFFECT_OPTIONS = (
    ("无", "none"),
    ("樱花飘散", "sakura"),
    ("羽毛飘散", "feather"),
    ("雪花飘散·镂空", "snow"),
    ("雪花飘散·实心", "snow_solid"),
    ("星光飞散", "star"),
    ("音符飘散", "note"),
)


@dataclass(frozen=True)
class EffectFamily:
    """一个可见动画及其参数，首个样式是首次选中该项时使用的默认效果。"""

    title: str
    parameter: str
    variants: tuple[tuple[str, str], ...]


_SYMBOL = EffectFamily("符号飘出", "图案", (("note", "音符"), ("heart", "爱心")))
_FLOAT = EffectFamily("飘舞", "款式", (
    ("petal", "花瓣"), ("feather", "羽毛"), ("snow", "雪花（镂空）"), ("snow_solid", "雪花（实心）"),
))
_SNOW = EffectFamily("雪花", "款式", (("snow", "镂空"), ("snow_solid", "实心")))
_TWINKLE = EffectFamily("星光闪烁", "款式", (("twinkle", "上飘"), ("twinkle_classic", "原地闪烁（旧版）")))
_FAMILIES = {
    "entry": (EffectFamily("整行移动", "方向", (("slide_in", "横向滑动"), ("rise", "向上移动"))), _SYMBOL, _FLOAT),
    "exit": (EffectFamily("整行移动", "方向", (("slide_out", "横向滑动"), ("rise", "向上移动"))), _SYMBOL, _FLOAT),
    "sing_fx": (_TWINKLE, _SYMBOL, _SNOW),
    "scanline_effect": (_SNOW,),
}

_OPTIONS = {
    "entry": ENTRY_ANIMATION_OPTIONS, "exit": EXIT_ANIMATION_OPTIONS,
    "sing_fx": FX_SING_OPTIONS, "scanline_effect": SCANLINE_EFFECT_OPTIONS,
}


def _build_catalog(scope: str) -> dict[str, tuple[str, EffectFamily | None]]:
    """在原有 ID 的位置更新显示名。同一 ID 在入场、唱字等阶段可以属于不同组。"""
    entries: dict[str, tuple[str, EffectFamily | None]] = {
        key: (label, None) for label, key in _OPTIONS[scope]
    }
    for family in _FAMILIES[scope]:
        for key, label in family.variants:
            entries[key] = (f"{family.title} · {label}", family)
    return entries


_CATALOG = {scope: _build_catalog(scope) for scope in _OPTIONS}


def effect_family(scope: str, key: str) -> EffectFamily | None:
    """按作用阶段及原 ID 查询二级参数；单项动画没有额外参数。"""
    return _CATALOG[scope].get(key, ("", None))[1]


def effect_label(scope: str, key: str) -> str:
    """主控件、逐行摘要和时间轴使用相同的具体样式名。"""
    return _CATALOG[scope].get(key, (key, None))[0]


def effect_options(scope: str) -> tuple[tuple[str, str], ...]:
    """保留历史底层索引及效果 ID；下拉展开时才把同族变体折叠。"""
    return tuple((label, key) for key, (label, _family) in _CATALOG[scope].items())


# 能按角色独立绘制的动作取决于渲染能力。菜单中的「逐字」和「粒子」也包含整行合成的效果。
_ROLE_ACTIONS = CELL_TRANSITIONS | CHARACTER_MOTION_ANIMS | {"fade", "char_fade", "char_drip", "spin_flip", "utopia"}


def _role_transitions(scope: str, extra: frozenset[str]) -> tuple[tuple[str, str], ...]:
    keys = _ROLE_ACTIONS | extra
    return tuple(option for option in effect_options(scope) if option[1] in keys)


ROLE_ENTRY_OPTIONS = _role_transitions("entry", ENTRY_GEO_ANIMS | ENTRY_STRETCH_ANIMS | ENTRY_PARTICLE_ANIMS)
ROLE_EXIT_OPTIONS = _role_transitions("exit", EXIT_GEO_ANIMS | EXIT_STRETCH_ANIMS | EXIT_PARTICLE_ANIMS)
# 三处使用同一批唱字动画。角色用「关」还原普通走字，反向菜单保留既有的 Wipe 名称。
ROLE_SING_OPTIONS = (
    ("无 Wipe", "no_wipe"), ("Utopia", "utopia"), ("整字放大", "zoom_pulse"),
    ("布丁弹字", "pudding_sing"), *CELL_SING_OPTIONS,
)
SING_OPTIONS = (("无", "none"), *(
    ("utopia" if key == "utopia" else label, key) for label, key in ROLE_SING_OPTIONS
))
REVERSE_SING_OPTIONS = (("跟随唱字特效", "inherit"), ("Wipe", "none"), *ROLE_SING_OPTIONS)


# 当一部分文字改用自己的动作时，这些整行变换可以分发给仍在跟随的文字。
SPLIT_TRANSITIONS = frozenset((
    "fade", "slide_in", "slide_out", "rise", "pudding_bounce", "star_drop", "star_return", "candle_out",
))
_ROLE_TRANSITIONS = {
    "entry": frozenset(key for _, key in ROLE_ENTRY_OPTIONS) | SPLIT_TRANSITIONS,
    "exit": frozenset(key for _, key in ROLE_EXIT_OPTIONS) | SPLIT_TRANSITIONS,
}


def supports_role_override(phase: str, effect: str) -> bool:
    """角色可以替换或关闭的入退场。整行后期合成仍同时作用于所有角色。"""
    return effect in ("none", "inherit") or effect in _ROLE_TRANSITIONS[phase]
