"""一行歌词单独设置的特效：按特效读取、修改，再写回歌词行。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from .models import Style, style_with_line_animation
from .role_effects import IMAGE_FIELDS, MOTION_FIELDS, WIPE_FIELDS
from .timing import LineAnimationOverride, LinePostFilterOverride, TimingLine

_FOLLOW = LineAnimationOverride(entry_anim="inherit", exit_anim="inherit")

#: 能按行单独设置的特效，键与特效页的演出轨相同。行背景带只有全局设置。
LINE_EFFECT_KEYS = ("post_filter", "entry", "volume", "lit", "sing", "scanline", "exit", "image")

#: 设置区恢复细节与多行比较使用同一组字段，首项是模式选择。
LINE_OPTION_FIELDS = {
    **{phase: (f"{phase}_anim", f"{phase}_duration_ms", f"wind_{phase}_direction",
               f"burn_{phase}_direction", *MOTION_FIELDS[phase])
       for phase in ("entry", "exit")},
    "sing": ("karaoke_anim", "sing_fx", "karaoke_stroke_flash", *MOTION_FIELDS["sing"],
             *WIPE_FIELDS, "sing_fx_extra", "particle_settings"),
    "image": IMAGE_FIELDS,
}


@dataclass(frozen=True)
class LineEffects:
    """一行的全部逐行特效；空值表示跟随全局。"""

    animation: Optional[LineAnimationOverride] = None
    post_filter: Optional[LinePostFilterOverride] = None
    volume: Optional[bool] = None
    lit: Optional[bool] = None
    wipe_reverse: bool = False
    wipe_reverse_override: Optional[bool] = None

    @classmethod
    def of(cls, line: TimingLine) -> "LineEffects":
        return cls(
            line.animation_override, line.post_filter_override, line.volume_head_override,
            line.lit_head_override, bool(line.wipe_reverse), line.wipe_reverse_override,
        )

    def write_to(self, line: TimingLine) -> None:
        line.animation_override = self.animation
        line.post_filter_override = self.post_filter
        line.volume_head_override = self.volume
        line.lit_head_override = self.lit
        line.wipe_reverse = self.wipe_reverse
        line.wipe_reverse_override = self.wipe_reverse_override

    def choices(self) -> LineAnimationOverride:
        """入场、退场和唱字的逐行选项；没有单独设置的都是「跟随」。"""
        return self.animation or _FOLLOW

    def setting(self, effect: str) -> tuple:
        """一个特效在这一行的设置，用来比较几行是否相同；空元组表示跟随全局。"""
        chosen = self.choices()
        if effect in LINE_OPTION_FIELDS:
            if effect == "sing":
                if (chosen.karaoke_anim == chosen.sing_fx == "inherit" and
                        chosen.karaoke_stroke_flash is None and all(getattr(chosen, key) is None for key in WIPE_FIELDS)):
                    return ()
            elif effect == "image":
                if chosen.image_path is None:
                    return ()
            elif getattr(chosen, f"{effect}_anim") == "inherit":
                return ()
            return tuple(getattr(chosen, name) for name in LINE_OPTION_FIELDS[effect])
        value = {
            "scanline": chosen.scanline_enabled,
            "post_filter": self.post_filter,
            "volume": self.volume,
            "lit": self.lit,
        }[effect]
        return () if value is None else (value,)

    def with_choices(self, **changes) -> "LineEffects":
        """改动入场、退场和唱字的选项；全部跟随全局时不留下空的逐行设置。"""
        chosen = replace(self.choices(), **changes)
        # 恢复跟随时移除本项专属参数，保持同一行的其他覆盖项不变。
        reset = []
        if chosen.entry_anim == "inherit":
            reset.extend(LINE_OPTION_FIELDS["entry"][1:])
        if chosen.exit_anim == "inherit":
            reset.extend(LINE_OPTION_FIELDS["exit"][1:])
        if chosen.karaoke_anim == "inherit":
            reset.extend(MOTION_FIELDS["sing"])
        if chosen.sing_fx in ("inherit", "none"):
            reset.extend(("sing_fx_extra", "particle_settings"))
        if not chosen.image_path:
            reset.extend(LINE_OPTION_FIELDS["image"][1:])
        if reset:
            chosen = replace(chosen, **{name: getattr(_FOLLOW, name) for name in reset})
        return replace(self, animation=None if chosen == _FOLLOW else chosen)

    def with_reverse(self, reverse: bool) -> "LineEffects":
        return replace(self, wipe_reverse=reverse, wipe_reverse_override=reverse)

    def following(self) -> "LineEffects":
        """全部特效改回跟随全局。走字方向是歌词本身的属性，保持不变。"""
        return LineEffects(wipe_reverse=self.wipe_reverse, wipe_reverse_override=self.wipe_reverse_override)


def style_with_line_effects(style: Style, effects: LineEffects) -> Style:
    """这一行实际生效的样式。逐行选项已经并入，再套到普通歌词行上结果不变。"""
    line = TimingLine(animation_override=effects.animation, post_filter_override=effects.post_filter,
                      wipe_reverse=effects.wipe_reverse)
    changes: dict[str, object] = {
        "reverse_karaoke_anim": "inherit", "scanline_forward_enabled": True, "scanline_reverse_enabled": True,
    }
    if effects.volume is False:
        changes["volume_enabled"] = False
    if effects.lit is False:
        changes["lit_enabled"] = False
    return replace(style_with_line_animation(style, line), **changes)


__all__ = ["LINE_EFFECT_KEYS", "LINE_OPTION_FIELDS", "LineEffects", "style_with_line_effects"]
