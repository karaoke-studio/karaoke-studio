"""Animated hover previews for core visual effects on the Effects property page.

Covers:
- Karaoke singing animations (``karaoke_anim``) & reverse singing animations
  (``reverse_karaoke_anim``)
- Singing stroke flash (``stroke_flash`` checkbox hover)
- Scanline shapes (``scanline_shape``) & scanline trailing particle effects
  (``scanline_effect``)
- Singing decorative particles (``sing_fx``)
- Countdown lit indicator shapes (``lit_style``) & extinguish transitions
  (``lit_transition_mode``)

All singing previews share the timed sample lyric ``ANIMATION_PREVIEW_SING_CHARS``
(``渇いた 心で駆け抜ける``) and apply the user's current global default color
scheme via ``style_provider``.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QRectF,
    Qt,
    QTimer,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget

from krok_helper.subtitle_render.domain.models import POST_FILTER_TURBULENCE_PRESETS, Style
from krok_helper.subtitle_render.domain.paint import MATERIAL_KIND_LABELS
from krok_helper.subtitle_render.engine.fx.char_scale import (
    utopia_wipe_scale,
    zoom_pulse_curve_level,
    zoom_pulse_peak_ratio,
    shape_active_index_and_phase,
    zoom_pulse_wipe_scale,
)
from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
    ANIMATION_PREVIEW_SING_CHARS,
    ANIMATION_PREVIEW_SING_DURATION_MS,
    AnimationPreviewMeta,
    EffectPreviewCanvas,
    HoverPreviewComboBox,
    PreviewPopoverFrame,
    WidgetPreviewHoverFilter,
    _FLUENT_TOOLTIP_FILTER_ATTR,
    _WIDGET_PREVIEW_HOVER_ATTR,
    _clamp01,
    _resolve_preview_text_appearance,
    _ui_font,
    build_preview_ruby_layouts,
    install_widget_preview_hover,
    preview_char_spacing,
    resolve_preview_ruby_appearance,
)
from ..text import t
from .skia_thumbnail_clips import SINGING_CATEGORIES, lit_clip, lit_time_at, sing_time_at, singing_clip
from .skia_thumbnail_service import SkiaThumbnailSlot
from krok_helper.subtitle_render.frontend.widgets.theme import palette


# ------------------------------------------------------------------ metadata

_CELL_SING_META = {
    "bounce": AnimationPreviewMeta("回弹", "唱到时文字轻轻弹起，落回原位。"),
    "lift": AnimationPreviewMeta("上跳", "唱到时文字向上跳起，放大后回落。"),
    "swing": AnimationPreviewMeta("摇摆", "唱到时文字向上弹起，交替向左右倾斜。"),
}

_PUDDING_SING = AnimationPreviewMeta(
    "布丁弹字",
    "唱到的字先压扁再回弹，快句轻弹，长音弹一下就停稳。",
)

KARAOKE_ANIM_META: dict[str, AnimationPreviewMeta] = {
    **_CELL_SING_META,
    "pudding_sing": _PUDDING_SING,
    "none": AnimationPreviewMeta(
        "无（标准 Wipe）",
        "按打轴时间从左到右平滑扫色着色，是最经典的卡拉 OK 走字方式。",
    ),
    "no_wipe": AnimationPreviewMeta(
        "无 Wipe",
        "唱到每个字起唱瞬间整字直接切换为已唱配色，不做平滑扫色过渡。",
    ),
    "utopia": AnimationPreviewMeta(
        "utopia",
        "走字同时当前字快速放大弹出至 1.3×，并在唱字窗口内弹回原大小。",
    ),
    "zoom_pulse": AnimationPreviewMeta(
        "整字放大",
        "唱字期间沿设定曲线持续放大至峰值，唱完后 300ms 内平滑缩回原大。",
    ),
}

REVERSE_KARAOKE_ANIM_META: dict[str, AnimationPreviewMeta] = {
    **_CELL_SING_META,
    "pudding_sing": _PUDDING_SING,
    "inherit": AnimationPreviewMeta(
        "跟随唱字特效",
        "反向唱字行直接沿用上方「唱字特效」的当前选择，从右向左反向走字。",
    ),
    "none": AnimationPreviewMeta(
        "Wipe",
        "反向唱字行按从右到左的顺序逐字平滑扫色着色。",
    ),
    "no_wipe": AnimationPreviewMeta(
        "无 Wipe",
        "反向唱字行从右到左逐字在起唱瞬间整字切色，不做扫色过渡。",
    ),
    "utopia": AnimationPreviewMeta(
        "Utopia",
        "反向唱字行从右到左走字，同时当前字弹出放大至 1.3× 并回落。",
    ),
    "zoom_pulse": AnimationPreviewMeta(
        "整字放大",
        "反向唱字行从右到左走字，唱字期间放大至峰值、唱完后 300ms 缩回。",
    ),
}

STROKE_FLASH_META = AnimationPreviewMeta(
    "唱字闪光",
    "正文和注音会在各自起唱时以所选颜色闪光，约 240 毫秒后淡出",
)

SCANLINE_BLEND_MODE_META: dict[str, AnimationPreviewMeta] = {
    "normal": AnimationPreviewMeta(
        "正常",
        "普通覆盖：光带按设定色直接盖住底层文字，会遮挡原有渐变或纹理。",
    ),
    "screen": AnimationPreviewMeta(
        "滤色",
        "柔和提亮：保留底层渐变与纹理并自然提亮，柔和通透不易过曝。",
    ),
    "add": AnimationPreviewMeta(
        "叠加",
        "线性相加：将光带亮度直接叠加到底色上，呈现更强烈的高光发光质感。",
    ),
}

POST_FILTER_META: dict[str, AnimationPreviewMeta] = {
    "pixel_sort": AnimationPreviewMeta(
        "像素排序", "沿水平方向分段按亮度重排像素，排序范围越大，拉出的横纹越长。",
    ),
    "fluted_glass": AnimationPreviewMeta(
        "百叶玻璃", "竖向玻璃条折射字幕，调节条宽可以改变笔画弯折的间距。",
    ),
    "radial_blur": AnimationPreviewMeta(
        "径向模糊", "从每行字幕中心向外拉出放射状拖尾，默认在入退场时生效。",
    ),
    "anamorphic_flare": AnimationPreviewMeta(
        "变形宽银幕光晕", "从字幕高光处向左右延伸蓝色光带，调节长度可控制光带覆盖的范围。",
    ),
    "gradient_map": AnimationPreviewMeta(
        "渐变映射", "按亮度将字幕映射到三色渐变。移动中间调位置可改变暗部和高光的配色比例。",
    ),
    "posterize": AnimationPreviewMeta(
        "色调分离", "减少每个颜色通道的色阶，让平滑渐变呈现分明的色块，保留原有透明度。",
    ),
    "turbulence": AnimationPreviewMeta(
        "湍流扭曲", "相邻笔画沿不同方向缓慢漂移；可选热浪扰动，让上升的热流掠过歌词。"
        "扰动范围越大，一起移动的区域越宽。",
    ),
    "directional_blur": AnimationPreviewMeta(
        "方向性模糊", "沿选定角度拉开笔画，强度控制拖尾长度；默认在入退场生效，演唱中段恢复清晰。",
    ),
    "starburst": AnimationPreviewMeta(
        "星芒衍射", "从字幕局部亮点向横纵方向伸出四芒；星芒长度控制光束延伸距离，实心笔画保留原色。",
    ),
    "oil_paint": AnimationPreviewMeta(
        "油画笔触", "将相近的颜色归并成笔触，保留描边和扫色边界。笔触越大，色块越明显。",
    ),
    "pixel_smear": AnimationPreviewMeta(
        "像素拖拽", "沿指定方向拉出长短不一的细丝。强度控制长度和浓度，0° 向右，90° 向下。",
    ),
    "liquid_edge": AnimationPreviewMeta(
        "液化边缘", "让尖角变圆、相邻笔画像液滴一样相连。增大融合半径可跨过更宽的缝隙。",
    ),
    "afterimage": AnimationPreviewMeta(
        "光学残像", "叠加本行先前三个时刻的画面，越早的影像越淡。扫色、高光和笔画移动时可见残像。",
    ),
    "film_grain": AnimationPreviewMeta(
        "胶片颗粒", "细腻明暗颗粒配合轻微暖调和曝光呼吸，呈现复古电影感；保留笔画轮廓和透明背景。",
    ),
    "sand_diffusion": AnimationPreviewMeta(
        "砂粒扩散", "将相邻像素随机打散，让笔画和描边呈现细沙般的边缘。",
    ),
    "microlens": AnimationPreviewMeta(
        "微透镜折射", "用密集的小透镜局部放大笔画，轻微折弯轮廓和扫色边界。",
    ),
    "grain_clumping": AnimationPreviewMeta(
        "感光结块", "让细颗粒聚成疏密不一的明暗斑块，保留字幕原有配色和透明度。",
    ),
    "film_wear": AnimationPreviewMeta(
        "胶片损耗", "在字幕上留下零星尘点和断续的纵向划痕，密度越高，痕迹越多。",
    ),
    "photocopy_loss": AnimationPreviewMeta(
        "复印损耗", "模拟反复复印后的缺墨，在笔画内部和边缘留下不规则的细小缺口。",
    ),
    "tape_distortion": AnimationPreviewMeta(
        "磁带失真", "柔和水平晃动、短拖影与稀疏掉磁条纹，呈现旧磁带放映质感；保持歌词清晰，不覆盖透明背景。",
    ),
    "line_boil": AnimationPreviewMeta(
        "手绘跳线", "正文和音量柱的轮廓在三种手绘线条间轻轻切换，字心、注音和逐字扫色保持清晰。",
    ),
    "ink_bleed": AnimationPreviewMeta(
        "油墨洇边", "字边向外渗出细小、不规则的墨迹并局部积墨，中心笔画保持清晰；适合水墨、旧书与手写歌词。",
    ),
    "chromatic": AnimationPreviewMeta(
        "棱镜色散",
        "红蓝通道沿角度微错位散发光学棱镜彩边，适合重音冲击与赛博/流行歌词。",
    ),
    "wave": AnimationPreviewMeta(
        "水波微震",
        "字形与外发光整体隔水柔和摇曳波动，适合古风、雨景或回忆桥段。",
    ),
    "glitch": AnimationPreviewMeta(
        "CRT 故障",
        "按节奏随机横向错位撕裂并叠加细微色偏与扫描线，强化电音/摇滚爆发感。",
    ),
    "bloom": AnimationPreviewMeta(
        "高光柔焦",
        "抽取高光字芯做柔和镜头辉光溢出，呈现温润梦幻的胶片柔光质感。",
    ),
}


def directional_blur_angle_label(percent: int) -> str:
    """百分比供工程存储，面板与悬浮样片用同一换算显示实际拖尾方向。"""
    return t("拖尾角度 {angle:g}°", angle=percent * 1.8)


MATERIAL_META: dict[str, AnimationPreviewMeta] = {
    "chrome": AnimationPreviewMeta(
        "流光镀铬",
        "金属拉丝与流动镜面高光带，换主色调即出银/金/玫瑰金/赛博金属字。",
    ),
    "iridescent": AnimationPreviewMeta(
        "全息镭射",
        "细腻多彩偏光干涉波纹柔和流动，适合偶像曲与轻快梦幻主文字。",
    ),
    "halftone": AnimationPreviewMeta(
        "半调网点",
        "斜向点阵纹理与抗锯齿圆点层次，透明导出边缘锐利干净。",
    ),
    "sparkle": AnimationPreviewMeta(
        "星尘闪粉",
        "笔画内部微粒星点明暗闪烁呼吸，绝不外溢字形边界。",
    ),
    "inverse_grunge": AnimationPreviewMeta(
        "反相斑驳",
        "固定斑点与短划痕默认自动反色，也可独立选色；纹理大小控制尺寸，纹理密度控制数量。",
    ),
    "liquid_glass": AnimationPreviewMeta(
        "液态玻璃",
        "按字形自动生成圆润倒角，通透字身透出背后画面，边缘折射高光随液面缓缓流动。",
    ),
    "frosted_glass": AnimationPreviewMeta(
        "磨砂玻璃",
        "半透明雾面字身带细腻颗粒与柔和倒角高光，背景隐约可见、字形依旧清晰。",
    ),
    "crumpled_foil": AnimationPreviewMeta(
        "褶皱箔面",
        "固定光照下的不规则折面与细密折痕；底色选金黄呈现金箔，选灰白呈现银箔，纹理始终静止。",
    ),
    "satin": AnimationPreviewMeta(
        "丝绸缎面",
        "柔和反光沿起伏缎面流动，细密经纬纹保留织物触感；纹理密度调整褶纹疏密，速度为 0 时静止。",
    ),
    "flowing_ice": AnimationPreviewMeta(
        "冰透流光",
        "层叠冰片、乳白微裂隙、霜雾和细碎冰芯构成通透冰层；主色调决定冰色，光泽缓缓变化，速度为 0 时静止。",
    ),
    "water_surface": AnimationPreviewMeta(
        "水面波光",
        "横向长波映出偏冷的天空反光，波峰有细碎闪点，笔画边缘有轻微折射。主色调决定水色，速度为 0 时静止。",
    ),
    "lava_embers": AnimationPreviewMeta(
        "熔岩余烬",
        "暗色岩壳的裂隙透出熔光与余烬；裂隙色相遵循主色调，高光只向白色提亮。速度控制明暗，0 时静止。",
    ),
}

SCANLINE_SHAPE_META: dict[str, AnimationPreviewMeta] = {
    "energy_pulse": AnimationPreviewMeta(
        "能量脉冲", "走字边界附近的笔画短暂鼓起并提亮；波峰扫过后恢复原字形。",
    ),
    "band": AnimationPreviewMeta(
        "普通高亮",
        "走字锋面叠加一条柔和亮光带，随歌词着色边界平滑扫过字形。",
    ),
    "flame": AnimationPreviewMeta(
        "烈焰棒",
        "走字锋面化作发光火棒，火舌围绕柱体旋转摇曳并迸出火星。",
    ),
    "guiding_star": AnimationPreviewMeta(
        "引路星", "星星拖着光尾跟随走字，横排在歌词和注音下方，竖排在左侧。",
    ),
    "bubble": AnimationPreviewMeta(
        "水泡",
        "走字锋面亮起浅蓝光柱，从底部持续冒出前后双层镂空水泡。",
    ),
    "image": AnimationPreviewMeta(
        "自定义图片",
        "在走字锋面锚点叠加自定义图片或动图素材，随走字实时移动。",
    ),
}

SCANLINE_EFFECT_META: dict[str, AnimationPreviewMeta] = {
    "none": AnimationPreviewMeta(
        "无",
        "仅保留扫字线本体，不沿锋面发射额外的拖尾装饰粒子。",
    ),
    "sakura": AnimationPreviewMeta(
        "樱花飘散",
        "沿走字锋面向后上方飞散旋转樱花花瓣，换字后继续拖尾消散。",
    ),
    "feather": AnimationPreviewMeta(
        "羽毛飘散",
        "沿走字锋面向后上方轻柔摇曳飘散洁白羽毛，富有流动速度感。",
    ),
    "snow": AnimationPreviewMeta(
        "雪花飘散·镂空",
        "沿走字锋面向后上方旋飞镂空雪花，换字后保留轻盈雪尾。",
    ),
    "snow_solid": AnimationPreviewMeta(
        "雪花飘散·实心",
        "沿走字锋面向后上方旋飞实心雪花，在浅色背景下更清晰醒目。",
    ),
    "star": AnimationPreviewMeta(
        "星光飞散",
        "沿走字锋面向后上方飞散闪烁的四角星光，勾勒明亮走字轨迹。",
    ),
    "note": AnimationPreviewMeta(
        "音符飘散",
        "沿走字锋面向后上方轻盈摇曳飘散小音符，增强律动氛围。",
    ),
}

SING_FX_META: dict[str, AnimationPreviewMeta] = {
    "moon_jump": AnimationPreviewMeta("月牙跃起", "月牙从歌词或注音上方跳起，向两侧散开，在落回文字前淡出。"),
    "bubble": AnimationPreviewMeta("气泡", "气泡从文字或注音上方升起，轻轻摇摆后消失。"),
    "sprinkle": AnimationPreviewMeta("糖粒", "细长的糖粒向两侧散开，旋转后落下。"),
    "drip": AnimationPreviewMeta("液滴", "液滴沿字形下缘垂下，跟随文字移动。"),
    "paw_stamp": AnimationPreviewMeta(
        "猫爪点拍", "唱过的字旁留下短暂的爪印，快句自动减少落点。",
    ),
    "none": AnimationPreviewMeta(
        "无",
        "走字时不触发额外的逐字装饰粒子。",
    ),
    "twinkle": AnimationPreviewMeta(
        "星光闪烁",
        "唱到字时在字框偏上位置错峰冒出四角星光，向上漂移并逐步缩小淡出。",
    ),
    "twinkle_classic": AnimationPreviewMeta(
        "星光闪烁（旧版）",
        "旧版原地闪烁样式：字框内随机位置出生，原位放大再熄灭、不漂移。",
    ),
    "note": AnimationPreviewMeta(
        "音符飘出",
        "唱到每个字时自字框升起轻盈摇曳的音符并渐隐。",
    ),
    "heart": AnimationPreviewMeta(
        "爱心飘出",
        "唱到每个字时自字框飘起粉红爱心，轻柔摆动上升。",
    ),
    "flame": AnimationPreviewMeta(
        "火焰燃烧",
        "火焰沿唱到的字缘升起，火星飘散后渐渐熄灭。",
    ),
    "ripple": AnimationPreviewMeta(
        "涟漪光环",
        "唱到每个字时向外荡开双圈细腻水波圆环并扩散淡出。",
    ),
    "petal": AnimationPreviewMeta(
        "花瓣飘动",
        "唱到每个字时有樱花花瓣迎风旋落飘过字形。",
    ),
    "feather": AnimationPreviewMeta(
        "羽毛飘动",
        "唱到每个字时有洁白羽毛随风斜飘滑落。",
    ),
    "lightning": AnimationPreviewMeta(
        "闪电闪烁",
        "分叉电弧在唱到的字边错落闪现，留下短暂的余光。",
    ),
    "snow": AnimationPreviewMeta(
        "雪花飘动·镂空",
        "唱到每个字时有镂空雪花旋转斜飘降落。",
    ),
    "snow_solid": AnimationPreviewMeta(
        "雪花飘动·实心",
        "唱到每个字时有实心雪花旋转斜飘降落。",
    ),
}

LIT_STYLE_META: dict[str, AnimationPreviewMeta] = {
    "circle": AnimationPreviewMeta(
        "圆形",
        "经典圆形指示灯，开唱前按节拍逐盏熄灭倒计时。",
    ),
    "square": AnimationPreviewMeta(
        "方形",
        "利落方形指示灯，带立体高光与描边，按节拍逐盏熄灭。",
    ),
    "rounded": AnimationPreviewMeta(
        "圆角",
        "柔和圆角方形指示灯，兼顾规整轮廓与温润观感。",
    ),
    "star": AnimationPreviewMeta(
        "星型",
        "五角星造型指示灯，按节拍逐颗熄灭提示进唱。",
    ),
    "note8": AnimationPreviewMeta(
        "八分音符",
        "单枚八分音符造型指示灯，呼应歌曲节拍倒计时。",
    ),
    "note16": AnimationPreviewMeta(
        "十六分音符",
        "双旗十六分音符造型指示灯，层次更灵动。",
    ),
    "notepair": AnimationPreviewMeta(
        "组合八分音符",
        "横梁相连的双音符造型指示灯，辨识度更强。",
    ),
    "image": AnimationPreviewMeta(
        "图片",
        "使用自定义图片素材作为每盏指示灯，按节拍逐盏熄灭。",
    ),
}

LIT_TRANSITION_META: dict[str, AnimationPreviewMeta] = {
    "none": AnimationPreviewMeta(
        "无",
        "到达节拍点时当前指示灯直接瞬间熄灭，干脆利落。",
    ),
    "fade": AnimationPreviewMeta(
        "淡入淡出",
        "当前指示灯在任期尾段平滑降低透明度淡出熄灭。",
    ),
    "slide": AnimationPreviewMeta(
        "滑动",
        "当前指示灯在任期尾段沿设定角度平滑滑出并渐隐熄灭。",
    ),
}


_CATEGORY_PREFIX: dict[str, str] = {
    "karaoke_anim": "唱字特效 · ",
    "reverse_karaoke_anim": "反向唱字 · ",
    "stroke_flash": "",
    "scanline_blend_mode": "混合模式 · ",
    "post_filter": "画面后期 · ",
    "material": "表面材质 · ",
    "scanline_shape": "扫字线形态 · ",
    "scanline_effect": "扫字线特效 · ",
    "sing_fx": "唱字粒子 · ",
    "lit_style": "指示灯形状 · ",
    "lit_transition_mode": "指示灯转场 · ",
}

_CATEGORY_META_MAP: dict[str, dict[str, AnimationPreviewMeta]] = {
    "karaoke_anim": KARAOKE_ANIM_META,
    "reverse_karaoke_anim": REVERSE_KARAOKE_ANIM_META,
    "scanline_blend_mode": SCANLINE_BLEND_MODE_META,
    "post_filter": POST_FILTER_META,
    "material": MATERIAL_META,
    "scanline_shape": SCANLINE_SHAPE_META,
    "scanline_effect": SCANLINE_EFFECT_META,
    "sing_fx": SING_FX_META,
    "lit_style": LIT_STYLE_META,
    "lit_transition_mode": LIT_TRANSITION_META,
}


def effect_preview_meta(
    category: str,
    effect_key: str,
    fallback_title: str = "",
) -> AnimationPreviewMeta:
    if category == "stroke_flash":
        return STROKE_FLASH_META
    table = _CATEGORY_META_MAP.get(category, {})
    meta = table.get(str(effect_key))
    if meta is not None:
        return meta
    return AnimationPreviewMeta(
        title=fallback_title or str(effect_key),
        summary="特效演示预览。",
    )


# ------------------------------------------------------------------ singing canvas


class SingingEffectPreviewCanvas(EffectPreviewCanvas):
    """Live QPainter mini-stage for singing, scanline, particle & stroke-flash effects."""

    _CANVAS_W = 368
    _CANVAS_H = 126
    _FRAME_INTERVAL_MS = 28
    _LEAD_MS = 220
    _TAIL_MS = 640
    _STROKE_FLASH_MS = 240.0

    def __init__(
        self,
        category: str = "karaoke_anim",
        effect_key: str = "none",
        parent: Optional[QWidget] = None,
        *,
        style: Any = None,
        on_status_change: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._category = category
        self._effect_key = str(effect_key)
        self._resolved_inherit_key = "none"
        self._style = style
        self._appearance = _resolve_preview_text_appearance(style, preview_font_px=23.0)
        self._ruby_appearance = resolve_preview_ruby_appearance(style, ruby_font_px=10.0)
        self._phase = 0.0
        self._on_status_change = on_status_change
        self._last_status: tuple[str, bool] = ("", False)
        self._scanline_image_cache_path = ""
        self._scanline_image_cache: Optional[QImage] = None
        self._material_clock: Optional[float] = None

        self._timer = QTimer(self)
        self._timer.setInterval(self._FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self.setFixedSize(self._CANVAS_W, self._CANVAS_H)

        self._font = QFont("Microsoft YaHei UI")
        self._font.setPixelSize(23)
        self._font.setWeight(QFont.Weight.Bold)
        fm = QFontMetricsF(self._font)
        self._ascent = fm.ascent()
        self._descent = fm.descent()

        self._sing_chars = ANIMATION_PREVIEW_SING_CHARS
        self._chars = [spec.char for spec in self._sing_chars]
        self._char_widths = [max(fm.horizontalAdvance(ch), 7.0) for ch in self._chars]
        self._char_spacing = preview_char_spacing(appearance=self._appearance)
        self._line_width = (
            sum(self._char_widths)
            + self._char_spacing * max(len(self._char_widths) - 1, 0)
        )
        self._glyph_paths: list[QPainterPath] = []
        for spec in self._sing_chars:
            gp = QPainterPath()
            if spec.char.strip():
                gp.addText(0.0, 0.0, self._font, spec.char)
            self._glyph_paths.append(gp)

        # Forward schedule directly follows ANIMATION_PREVIEW_SING_CHARS;
        # reverse schedule maps the same musical intervals onto visual chars right-to-left.
        self._sung_indices = [i for i, spec in enumerate(self._sing_chars) if spec.is_sung]
        self._sung_specs = [self._sing_chars[i] for i in self._sung_indices]
        self._total_ms = self._LEAD_MS + ANIMATION_PREVIEW_SING_DURATION_MS + self._TAIL_MS
        self._ruby_layouts = build_preview_ruby_layouts(23.0, self._ascent, self._char_widths)
        self._skia = SkiaThumbnailSlot(self)

    @property
    def category(self) -> str:
        return self._category

    @property
    def effect_key(self) -> str:
        return self._effect_key

    @property
    def cycle_ms(self) -> int:
        """合并项的每个样式都展示一轮完整的示例歌词。"""
        return self._total_ms

    @property
    def phase(self) -> float:
        return self._phase

    def set_status_callback(self, callback: Optional[Callable[[str, bool], None]]) -> None:
        self._on_status_change = callback

    def set_effect(
        self,
        category: str,
        effect_key: str,
        *,
        style: Any = None,
        resolved_inherit_key: str = "none",
    ) -> None:
        self._category = category
        self._effect_key = str(effect_key)
        self._resolved_inherit_key = str(resolved_inherit_key or "none")
        if style is not None:
            self._style = style
            self._appearance = _resolve_preview_text_appearance(style, preview_font_px=23.0)
            self._ruby_appearance = resolve_preview_ruby_appearance(style, ruby_font_px=10.0)
            self._char_spacing = preview_char_spacing(appearance=self._appearance)
            self._line_width = (
                sum(self._char_widths)
                + self._char_spacing * max(len(self._char_widths) - 1, 0)
            )
        self._phase = 0.0
        self._last_status = ("", False)
        self._sync_skia()
        self.update()

    def _sync_skia(self) -> None:
        """Render this singing effect with Skia when it is the active backend."""
        from krok_helper.subtitle_render.engine.value_signature import value_signature

        category, key = self._category, self._effect_key
        if category not in SINGING_CATEGORIES:
            self._skia.clear()
            return
        style = self._style if isinstance(self._style, Style) else self._skia.service.project_style()
        dpr = max(self.devicePixelRatioF(), 1.0)
        pixel_size = (round(self._CANVAS_W * dpr), round(self._CANVAS_H * dpr))
        clip_key = ("singing", category, key, pixel_size, value_signature(style))
        self._skia.show(clip_key, lambda: singing_clip(style, category, key, pixel_size))

    def set_phase(self, phase: float) -> None:
        self._phase = float(phase) % 1.0
        self.update()

    def start_animation(self) -> None:
        self._phase = 0.0
        self._material_clock = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def stop_animation(self) -> None:
        self._material_clock = None
        if self._timer.isActive():
            self._timer.stop()

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def _on_tick(self) -> None:
        self._advance_phase(self._total_ms)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.stop_animation()
        super().hideEvent(event)

    # ------------------------------------------------------------------ helpers

    def _effective_karaoke_mode(self) -> str:
        if self._category == "karaoke_anim":
            return self._effect_key
        if self._category == "reverse_karaoke_anim":
            if self._effect_key == "inherit":
                return self._resolved_inherit_key
            return self._effect_key
        return "none"

    def _zoom_params(self) -> tuple[int, float]:
        if isinstance(self._style, Style):
            level = zoom_pulse_curve_level(self._style)
            peak = zoom_pulse_peak_ratio(self._style)
            if peak <= 1.0:
                peak = 1.25
            return level, peak
        return 1, 1.25

    def _spec_for_visual_index(self, visual_idx: int, *, reverse: bool):
        if not reverse:
            spec = self._sing_chars[visual_idx]
            return spec if spec.is_sung else None
        if visual_idx not in self._sung_indices:
            return None
        pos = self._sung_indices.index(visual_idx)
        mirrored_pos = len(self._sung_specs) - 1 - pos
        return self._sung_specs[mirrored_pos]

    # ------------------------------------------------------------------ painting

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = palette()
        accent = QColor(p.accent_primary)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        canvas = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(QPen(QColor(p.preview_border), 1.0))
        painter.setBrush(QColor("#11141B"))
        painter.drawRoundedRect(canvas, 7.0, 7.0)
        if self._paint_placeholder(painter, canvas):
            return

        painter.save()
        clip_path = QPainterPath()
        clip_path.addRoundedRect(canvas.adjusted(0.5, 0.5, -0.5, -0.5), 6.5, 6.5)
        painter.setClipPath(clip_path)

        t_ms = float(self._phase * self._total_ms)
        t_int = int(round(t_ms))
        reverse = self._category == "reverse_karaoke_anim"
        karaoke_mode = self._effective_karaoke_mode()
        zoom_level, zoom_peak = self._zoom_params()

        # Subtle direction cue for reverse karaoke.
        if reverse:
            painter.setFont(_ui_font(7.0, bold=True))
            painter.setPen(QColor(accent.red(), accent.green(), accent.blue(), 170))
            painter.drawText(
                QRectF(12.0, 6.0, self.width() - 24.0, 14.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                t("← 反向走字方向"),
            )

        # Per-char singing, scale and flash drive the status badge.
        any_singing = False
        max_flash = 0.0
        max_scale = 1.0

        for idx, path in enumerate(self._glyph_paths):
            if path.isEmpty():
                continue
            spec = self._spec_for_visual_index(idx, reverse=reverse)
            if spec is None or spec.start_ms is None or spec.end_ms is None:
                continue
            c_start = self._LEAD_MS + spec.start_ms
            c_end = self._LEAD_MS + spec.end_ms

            if c_start <= t_ms <= c_end:
                any_singing = True

            scale = 1.0
            if karaoke_mode == "utopia":
                scale = utopia_wipe_scale(t_int, c_start, c_end)
            elif karaoke_mode == "zoom_pulse":
                scale = zoom_pulse_wipe_scale(
                    t_int,
                    c_start,
                    c_end,
                    curve_level=zoom_level,
                    peak_ratio=zoom_peak,
                )
            max_scale = max(max_scale, scale)

            flash = 0.0
            if self._category == "stroke_flash":
                dt = t_ms - c_start
                if 0.0 <= dt <= self._STROKE_FLASH_MS:
                    flash = (1.0 - dt / self._STROKE_FLASH_MS) * getattr(self._style, "stroke_flash_strength_pct", 100) / 100
                    max_flash = max(max_flash, flash)

        if self._skia.ready:
            # Skia draws the sung line, scanline and particles as the video will.
            self._skia.paint(painter, QRectF(0.0, 0.0, self.width(), self.height()), sing_time_at(self._phase))

        # Bottom timeline progress rail.
        bar_x = 12.0
        bar_w = self.width() - 24.0
        bar_y = self.height() - 8.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 26))
        painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 3.0), 1.5, 1.5)

        win_start = self._LEAD_MS / float(self._total_ms)
        win_end = (self._LEAD_MS + ANIMATION_PREVIEW_SING_DURATION_MS) / float(self._total_ms)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 80))
        painter.drawRoundedRect(
            QRectF(bar_x + bar_w * win_start, bar_y, bar_w * (win_end - win_start), 3.0),
            1.5,
            1.5,
        )
        painter.setBrush(accent if any_singing else QColor(255, 255, 255, 130))
        painter.drawRoundedRect(
            QRectF(bar_x, bar_y, max(3.0, bar_w * self._phase), 3.0),
            1.5,
            1.5,
        )

        # Status badge text.
        status = self._compute_status(any_singing, max_flash, max_scale, karaoke_mode)
        if status != self._last_status:
            self._last_status = status
            if self._on_status_change is not None:
                self._on_status_change(status[0], status[1])

        painter.restore()
        painter.end()

    def _compute_status(
        self,
        any_singing: bool,
        max_flash: float,
        max_scale: float,
        karaoke_mode: str,
    ) -> tuple[str, bool]:
        if self._category == "stroke_flash":
            if max_flash > 0.12:
                return ("描边闪光中", True)
            return ("走字演示", any_singing)
        if self._category == "karaoke_anim":
            if karaoke_mode in {"utopia", "zoom_pulse"} and max_scale > 1.02:
                return (t("当前 {scale:.2f}×", scale=max_scale), True)
            if karaoke_mode == "no_wipe":
                return ("整字瞬切" if any_singing else "准备唱字", any_singing)
            return ("平滑走字中" if any_singing else "准备唱字", any_singing)
        if self._category == "reverse_karaoke_anim":
            if self._effect_key == "inherit":
                follow_label = KARAOKE_ANIM_META.get(
                    karaoke_mode, AnimationPreviewMeta("Wipe", "")
                ).title
                short = follow_label.split("（")[0]
                return (t("跟随：{mode}", mode=t(short)), any_singing)
            if karaoke_mode in {"utopia", "zoom_pulse"} and max_scale > 1.02:
                return (t("反向 {scale:.2f}×", scale=max_scale), True)
            return ("反向走字中" if any_singing else "准备唱字", any_singing)
        if self._category == "scanline_blend_mode":
            labels = {
                "normal": "直接覆盖",
                "screen": "滤色提亮",
                "add": "高光叠加",
            }
            return (
                labels.get(self._effect_key, "混合演示") if any_singing else "准备唱字",
                any_singing,
            )
        if self._category == "post_filter":
            # 与小图一致：取工程中同类滤镜的参数，没有时取第一个滤镜的参数。
            entries = tuple(self._style.post_filters) if isinstance(self._style, Style) else ()
            sample = next((entry for entry in entries if entry.kind == self._effect_key),
                          entries[0] if entries else None)
            if self._effect_key == "turbulence":
                preset = sample.turbulence_preset if sample is not None else "standard"
                return POST_FILTER_TURBULENCE_PRESETS.get(preset, POST_FILTER_TURBULENCE_PRESETS["standard"]), any_singing
            if self._effect_key == "directional_blur":
                # 和小图无样式时的默认参数 35% 一致。
                percent = sample.param_pct if sample is not None else 35
                return directional_blur_angle_label(percent), any_singing
            labels = {
                "chromatic": "棱镜色散中",
                "wave": "水波流动中",
                "glitch": "故障脉冲中",
                "bloom": "柔焦辉光中",
                "starburst": "星芒衍射",
            }
            return (
                labels.get(self._effect_key, "后期演示") if any_singing else "后期效果",
                any_singing,
            )
        if self._category == "material":
            return (MATERIAL_KIND_LABELS.get(self._effect_key, "材质演示"), True)
        if self._category == "scanline_shape":
            labels = {
                "band": "锋面高亮扫过",
                "energy_pulse": "笔画随锋面鼓起",
                "flame": "烈焰火棒扫过",
                "bubble": "水泡光柱扫过",
                "guiding_star": "星光跟随走字",
                "image": "素材随锋面移动",
            }
            return (labels.get(self._effect_key, "扫字线演示") if any_singing else "准备唱字", any_singing)
        if self._category == "scanline_effect":
            if self._effect_key == "none":
                return ("仅扫字线", False)
            return ("锋面拖尾发射" if any_singing else "拖尾余韵", any_singing)
        if self._category == "sing_fx":
            if self._effect_key == "none":
                return ("无唱字粒子", False)
            return ("逐字粒子触发" if any_singing else "粒子余韵", any_singing)
        return ("效果演示", any_singing)

    # ------------------------------------------------------------------ scanline painting

    # ------------------------------------------------------------------ sing_fx particles

# ------------------------------------------------------------------ lit indicator canvas


class LitIndicatorPreviewCanvas(EffectPreviewCanvas):
    """Live QPainter mini-stage demonstrating lit indicator shapes & extinguish transitions."""

    _CANVAS_W = 368
    _CANVAS_H = 134
    _FRAME_INTERVAL_MS = 28
    _CYCLE_MS = 3200
    _LAMP_COUNT = 4

    def __init__(
        self,
        category: str = "lit_style",
        effect_key: str = "circle",
        parent: Optional[QWidget] = None,
        *,
        style: Any = None,
        on_status_change: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        super().__init__(parent)
        self._category = category
        self._effect_key = str(effect_key)
        self._style = style
        self._appearance = _resolve_preview_text_appearance(style, preview_font_px=20.0)
        self._ruby_appearance = resolve_preview_ruby_appearance(style, ruby_font_px=9.0)
        self._phase = 0.0
        self._on_status_change = on_status_change
        self._last_status: tuple[str, bool] = ("", False)

        self._timer = QTimer(self)
        self._timer.setInterval(self._FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self.setFixedSize(self._CANVAS_W, self._CANVAS_H)

        self._font = QFont("Microsoft YaHei UI")
        self._font.setPixelSize(20)
        self._font.setWeight(QFont.Weight.Bold)
        fm = QFontMetricsF(self._font)
        self._ascent = fm.ascent()
        self._descent = fm.descent()
        self._chars = [spec.char for spec in ANIMATION_PREVIEW_SING_CHARS]
        self._char_widths = [max(fm.horizontalAdvance(ch), 6.5) for ch in self._chars]
        self._char_spacing = preview_char_spacing(appearance=self._appearance)
        self._line_width = (
            sum(self._char_widths)
            + self._char_spacing * max(len(self._char_widths) - 1, 0)
        )
        self._glyph_paths: list[QPainterPath] = []
        for ch in self._chars:
            gp = QPainterPath()
            if ch.strip():
                gp.addText(0.0, 0.0, self._font, ch)
            self._glyph_paths.append(gp)
        self._ruby_layouts = build_preview_ruby_layouts(20.0, self._ascent, self._char_widths)
        self._skia = SkiaThumbnailSlot(self)

    @property
    def category(self) -> str:
        return self._category

    @property
    def effect_key(self) -> str:
        return self._effect_key

    @property
    def phase(self) -> float:
        return self._phase

    def set_status_callback(self, callback: Optional[Callable[[str, bool], None]]) -> None:
        self._on_status_change = callback

    def set_effect(
        self,
        category: str,
        effect_key: str,
        *,
        style: Any = None,
    ) -> None:
        self._category = category
        self._effect_key = str(effect_key)
        if style is not None:
            self._style = style
            self._appearance = _resolve_preview_text_appearance(style, preview_font_px=20.0)
            self._ruby_appearance = resolve_preview_ruby_appearance(style, ruby_font_px=9.0)
            self._char_spacing = preview_char_spacing(appearance=self._appearance)
            self._line_width = (
                sum(self._char_widths)
                + self._char_spacing * max(len(self._char_widths) - 1, 0)
            )
        self._phase = 0.0
        self._last_status = ("", False)
        self._sync_skia()
        self.update()

    def _sync_skia(self) -> None:
        """Render the countdown with Skia when it is the active backend."""
        from krok_helper.subtitle_render.engine.value_signature import value_signature

        category, key = self._category, self._effect_key
        if category not in {"lit_style", "lit_transition_mode"}:
            self._skia.clear()
            return
        style = self._style if isinstance(self._style, Style) else self._skia.service.project_style()
        dpr = max(self.devicePixelRatioF(), 1.0)
        pixel_size = (round(self._CANVAS_W * dpr), round(self._CANVAS_H * dpr))
        clip_key = ("lit", category, key, pixel_size, value_signature(style))
        self._skia.show(clip_key, lambda: lit_clip(style, category, key, pixel_size))

    def set_phase(self, phase: float) -> None:
        self._phase = float(phase) % 1.0
        self.update()

    def start_animation(self) -> None:
        self._phase = 0.0
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def stop_animation(self) -> None:
        if self._timer.isActive():
            self._timer.stop()

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def _on_tick(self) -> None:
        self._advance_phase(self._CYCLE_MS)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.stop_animation()
        super().hideEvent(event)

    def _effective_shape(self) -> str:
        if self._category == "lit_style":
            return self._effect_key
        shape = str(getattr(self._style, "lit_style", "circle") or "circle")
        return shape if shape in LIT_STYLE_META else "circle"

    def _effective_transition(self) -> str:
        if self._category == "lit_transition_mode":
            return self._effect_key
        return "fade"

    def _lit_colors(self) -> tuple[QColor, QColor]:
        fill_raw = str(getattr(self._style, "lit_fill_color", "") or "")
        stroke_raw = str(getattr(self._style, "lit_stroke_color", "") or "")
        fill = QColor(fill_raw) if QColor(fill_raw).isValid() else QColor("#F59E0B")
        stroke = QColor(stroke_raw) if QColor(stroke_raw).isValid() else QColor("#FFFFFF")
        return fill, stroke

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = palette()
        accent = QColor(p.accent_primary)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        canvas = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(QPen(QColor(p.preview_border), 1.0))
        painter.setBrush(QColor("#11141B"))
        painter.drawRoundedRect(canvas, 7.0, 7.0)
        if self._paint_placeholder(painter, canvas):
            return

        painter.save()
        clip_path = QPainterPath()
        clip_path.addRoundedRect(canvas.adjusted(0.5, 0.5, -0.5, -0.5), 6.5, 6.5)
        painter.setClipPath(clip_path)

        shape = self._effective_shape()
        trans_mode = self._effective_transition()
        fill_col, stroke_col = self._lit_colors()

        # Timeline:
        # [0.00, 0.08): all 4 lamps lit (hold)
        # [0.08, 0.72): 4-beat countdown extinguishing right -> left
        # [0.72, 0.92): countdown finished, lyric begins singing!
        # [0.92, 1.00): smooth reset
        ph = self._phase
        start_x = (self.width() - self._line_width) / 2.0
        lamp_size = 23.0
        lamp_gap = 12.0
        lamp_top = 13.0
        lamp_x0 = start_x + 2.0

        count = self._LAMP_COUNT
        if ph < 0.08:
            active_index = count - 1
            lamp_phase = 1.0
            in_countdown = False
            sing_progress = 0.0
        elif ph < 0.72:
            elapsed = int(round(((ph - 0.08) / 0.64) * 2000.0))
            active_index, lamp_phase = shape_active_index_and_phase(elapsed, 2000, count)
            in_countdown = True
            sing_progress = 0.0
        else:
            active_index = -1
            lamp_phase = 0.0
            in_countdown = False
            sing_progress = _clamp01((ph - 0.72) / 0.20)

        if self._skia.ready:
            # Skia draws the lamps and the line as the video will.
            self._skia.paint(painter, QRectF(0.0, 0.0, self.width(), self.height()), lit_time_at(ph))

        # Bottom progress rail.
        bar_x = 12.0
        bar_w = self.width() - 24.0
        bar_y = self.height() - 8.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 26))
        painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 3.0), 1.5, 1.5)
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 80))
        painter.drawRoundedRect(QRectF(bar_x + bar_w * 0.08, bar_y, bar_w * 0.64, 3.0), 1.5, 1.5)
        painter.setBrush(accent if in_countdown else QColor(255, 255, 255, 130))
        painter.drawRoundedRect(QRectF(bar_x, bar_y, max(3.0, bar_w * ph), 3.0), 1.5, 1.5)

        if in_countdown:
            status = (t("倒计时 {number}", number=active_index + 1), True)
        elif sing_progress > 0.0:
            status = ("开唱！", True)
        else:
            status = ("预备亮灯", False)
        if status != self._last_status:
            self._last_status = status
            if self._on_status_change is not None:
                self._on_status_change(status[0], status[1])

        painter.restore()
        painter.end()


# ------------------------------------------------------------------ factory helpers


def make_effect_preview_combo(
    category: str,
    parent: Optional[QWidget] = None,
    *,
    style_provider: Optional[Callable[[], Any]] = None,
    inherit_key_provider: Optional[Callable[[], str]] = None,
) -> HoverPreviewComboBox:
    """Create a dropdown combo box with live hover preview for one effect category."""
    is_lit = category in {"lit_style", "lit_transition_mode"}

    def _popover_factory() -> PreviewPopoverFrame:
        canvas: QWidget = (
            LitIndicatorPreviewCanvas(category, "circle")
            if is_lit
            else SingingEffectPreviewCanvas(category, "none")
        )
        return PreviewPopoverFrame(canvas, None, object_name="EffectPreviewPopover")

    def _configure_popover(
        popover: PreviewPopoverFrame,
        item_data: Any,
        display_label: str,
    ) -> None:
        key = str(item_data if item_data is not None else "none")
        # 逐行“跟随全局”的样片应实际演示全局的唱字动画或粒子；工程仍保留继承语义。
        if category in ("sing_fx", "karaoke_anim") and key == "inherit" and inherit_key_provider is not None:
            key = str(inherit_key_provider() or "none")
        style = None
        if style_provider is not None:
            try:
                style = style_provider()
            except Exception:
                style = None
        meta = effect_preview_meta(category, key, fallback_title=display_label)
        prefix = _CATEGORY_PREFIX.get(category, "")
        title = t("{prefix}{name}", prefix=t(prefix), name=t(display_label or meta.title))
        summary = meta.summary

        if is_lit:
            assert isinstance(popover.canvas, LitIndicatorPreviewCanvas)
            popover.canvas.set_effect(category, key, style=style)
        else:
            assert isinstance(popover.canvas, SingingEffectPreviewCanvas)
            resolved_inherit = "none"
            if category == "reverse_karaoke_anim" and key == "inherit" and inherit_key_provider is not None:
                try:
                    resolved_inherit = str(inherit_key_provider() or "none")
                except Exception:
                    resolved_inherit = "none"
            popover.canvas.set_effect(
                category,
                key,
                style=style,
                resolved_inherit_key=resolved_inherit,
            )
        popover.set_header_and_summary(title, summary)

    return HoverPreviewComboBox(
        _popover_factory,
        _configure_popover,
        parent,
    )


def install_stroke_flash_hover(
    widget: QWidget,
    *,
    style_provider: Optional[Callable[[], Any]] = None,
) -> WidgetPreviewHoverFilter:
    """Attach the live singing stroke-flash preview popover to ``唱字闪光``."""

    def _popover_factory() -> PreviewPopoverFrame:
        canvas = SingingEffectPreviewCanvas("stroke_flash", "stroke_flash")
        return PreviewPopoverFrame(canvas, None, object_name="EffectPreviewPopover")

    def _configure_popover(popover: PreviewPopoverFrame) -> None:
        style = None
        if style_provider is not None:
            try:
                style = style_provider()
            except Exception:
                style = None
        assert isinstance(popover.canvas, SingingEffectPreviewCanvas)
        popover.canvas.set_effect("stroke_flash", "stroke_flash", style=style)
        popover.set_header_and_summary(STROKE_FLASH_META.title, STROKE_FLASH_META.summary)

    return install_widget_preview_hover(
        widget,
        _popover_factory,
        _configure_popover,
    )


class SegmentedPreviewHoverFilter(QObject):
    """Shared animated hover popover for multi-option segmented pills (e.g. blend modes)."""

    _DEFAULT_SHOW_DELAY_MS = 200
    _HIDE_DELAY_MS = 120

    def __init__(
        self,
        pill: QWidget,
        popover_factory: Callable[[], PreviewPopoverFrame],
        configure_popover: Callable[[PreviewPopoverFrame, str], None],
        *,
        show_delay_ms: int = _DEFAULT_SHOW_DELAY_MS,
    ) -> None:
        super().__init__(pill)
        self._pill = pill
        self._popover_factory = popover_factory
        self._configure_popover = configure_popover
        self._popover: Optional[PreviewPopoverFrame] = None
        self._pending_key: Optional[str] = None
        self._active_key: Optional[str] = None
        self._widget_to_key: dict[QWidget, str] = {}

        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.setInterval(max(0, int(show_delay_ms)))
        self._show_timer.timeout.connect(self._show_pending)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(self._HIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self._hide_if_unhovered)

        self._attach_widget(pill)
        items = getattr(pill, "items", None)
        if isinstance(items, dict):
            for key, item_widget in items.items():
                if isinstance(item_widget, QWidget):
                    self._widget_to_key[item_widget] = str(key)
                    self._attach_widget(item_widget)

    def _attach_widget(self, widget: QWidget) -> None:
        existing_fluent = getattr(widget, _FLUENT_TOOLTIP_FILTER_ATTR, None)
        if existing_fluent is not None:
            widget.removeEventFilter(existing_fluent)
        widget.setMouseTracking(True)
        widget.installEventFilter(self)

    def popover(self) -> Optional[PreviewPopoverFrame]:
        if self._popover is not None and sip.isdeleted(self._popover):
            self._popover = None
        return self._popover

    def _is_cursor_inside_pill(self) -> bool:
        if sip.isdeleted(self._pill) or not self._pill.isVisible():
            return False
        local_pos = self._pill.mapFromGlobal(QCursor.pos())
        return self._pill.rect().contains(local_pos)

    def _ensure_popover(self) -> PreviewPopoverFrame:
        pop = self.popover()
        if pop is None:
            pop = self._popover_factory()
            self._popover = pop

            def _cleanup(_obj: Any = None, target: PreviewPopoverFrame = pop) -> None:
                if not sip.isdeleted(target):
                    target.hide()
                    target.close()
                    target.deleteLater()

            self._pill.destroyed.connect(_cleanup)
        return pop

    def show_popover(self, key: str) -> None:
        self._show_timer.stop()
        self._hide_timer.stop()
        if sip.isdeleted(self._pill) or not self._pill.isVisible():
            return
        self._pending_key = key
        self._active_key = key
        pop = self._ensure_popover()
        was_visible = pop.isVisible()
        prev_phase = (
            pop.canvas.phase
            if was_visible and hasattr(pop.canvas, "phase")
            else None
        )
        self._configure_popover(pop, key)
        pop.show_for_anchor(self._pill)
        if prev_phase is not None and hasattr(pop.canvas, "set_phase"):
            pop.canvas.set_phase(prev_phase)

    def _show_pending(self) -> None:
        if self._pending_key is not None:
            self.show_popover(self._pending_key)

    def hide_popover(self) -> None:
        self._show_timer.stop()
        self._hide_timer.stop()
        self._pending_key = None
        self._active_key = None
        pop = self.popover()
        if pop is not None and pop.isVisible():
            pop.hide()

    def _hide_if_unhovered(self) -> None:
        if self._is_cursor_inside_pill():
            return
        self.hide_popover()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.ToolTip:
            event.accept()
            return True
        if watched in self._widget_to_key:
            key = self._widget_to_key[watched]
            if etype in (QEvent.Type.Enter, QEvent.Type.HoverEnter):
                fluent_filter = getattr(watched, _FLUENT_TOOLTIP_FILTER_ATTR, None)
                if fluent_filter is not None:
                    watched.removeEventFilter(fluent_filter)
                self._hide_timer.stop()
                self._pending_key = key
                pop = self.popover()
                if pop is not None and pop.isVisible():
                    if self._active_key != key:
                        self.show_popover(key)
                else:
                    self._show_timer.start()
            elif etype in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
                self._show_timer.stop()
                self._hide_timer.start()
            elif etype in (QEvent.Type.MouseButtonPress, QEvent.Type.Hide, QEvent.Type.Wheel):
                self.hide_popover()
        elif watched is self._pill:
            if etype in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
                self._show_timer.stop()
                self._hide_timer.start()
            elif etype in (QEvent.Type.Hide, QEvent.Type.Wheel):
                self.hide_popover()
        return super().eventFilter(watched, event)


def install_scanline_blend_hover(
    pill: QWidget,
    *,
    style_provider: Optional[Callable[[], Any]] = None,
) -> SegmentedPreviewHoverFilter:
    """Attach the live animated blend-mode comparison card to ``混合模式`` pill segments."""
    existing = getattr(pill, _WIDGET_PREVIEW_HOVER_ATTR, None)
    if isinstance(existing, SegmentedPreviewHoverFilter):
        existing.hide_popover()
        pill.removeEventFilter(existing)

    def _popover_factory() -> PreviewPopoverFrame:
        canvas = SingingEffectPreviewCanvas("scanline_blend_mode", "normal")
        return PreviewPopoverFrame(canvas, None, object_name="EffectPreviewPopover")

    def _configure_popover(popover: PreviewPopoverFrame, key: str) -> None:
        style = None
        if style_provider is not None:
            try:
                style = style_provider()
            except Exception:
                style = None
        assert isinstance(popover.canvas, SingingEffectPreviewCanvas)
        # Preserve current sweep position when sliding across segments while open.
        keep_phase = popover.isVisible()
        prev_phase = popover.canvas.phase
        popover.canvas.set_effect("scanline_blend_mode", key, style=style)
        if keep_phase:
            popover.canvas.set_phase(prev_phase)
        meta = effect_preview_meta("scanline_blend_mode", key, fallback_title=key)
        prefix = _CATEGORY_PREFIX.get("scanline_blend_mode", "")
        popover.set_header_and_summary(t("{prefix}{name}", prefix=t(prefix), name=t(meta.title)), meta.summary)

    hover_filter = SegmentedPreviewHoverFilter(
        pill,
        _popover_factory,
        _configure_popover,
    )
    setattr(pill, _WIDGET_PREVIEW_HOVER_ATTR, hover_filter)
    return hover_filter


__all__ = [
    "KARAOKE_ANIM_META",
    "LIT_STYLE_META",
    "LIT_TRANSITION_META",
    "LitIndicatorPreviewCanvas",
    "MATERIAL_META",
    "POST_FILTER_META",
    "REVERSE_KARAOKE_ANIM_META",
    "SCANLINE_BLEND_MODE_META",
    "SCANLINE_EFFECT_META",
    "SCANLINE_SHAPE_META",
    "SING_FX_META",
    "STROKE_FLASH_META",
    "SegmentedPreviewHoverFilter",
    "SingingEffectPreviewCanvas",
    "effect_preview_meta",
    "install_scanline_blend_hover",
    "install_stroke_flash_hover",
    "make_effect_preview_combo",
]
