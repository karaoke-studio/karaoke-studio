"""一行歌词单独设置的特效：按特效读取、修改，再写回歌词行。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from .models import Style, style_with_line_animation
from .timing import LineAnimationOverride, LinePostFilterOverride, TimingLine

_FOLLOW = LineAnimationOverride(entry_anim="inherit", exit_anim="inherit")

#: 能按行单独设置的特效，键与特效页的演出轨相同。行背景带只有全局设置。
LINE_EFFECT_KEYS = ("post_filter", "entry", "volume", "lit", "sing", "scanline", "flash", "exit")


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
        if effect == "entry":
            return () if chosen.entry_anim == "inherit" else (
                chosen.entry_anim, chosen.entry_duration_ms, chosen.wind_entry_direction, chosen.burn_entry_direction)
        if effect == "exit":
            return () if chosen.exit_anim == "inherit" else (
                chosen.exit_anim, chosen.exit_duration_ms, chosen.wind_exit_direction, chosen.burn_exit_direction)
        if effect == "sing":
            # 唱字动画和唱字粒子可以各自跟随全局，两样都跟随才算没有单独设置。
            pair = chosen.karaoke_anim, chosen.sing_fx
            return () if pair == ("inherit", "inherit") else pair
        value = {
            "scanline": chosen.scanline_enabled,
            "flash": chosen.karaoke_stroke_flash,
            "post_filter": self.post_filter,
            "volume": self.volume,
            "lit": self.lit,
        }[effect]
        return () if value is None else (value,)

    def with_choices(self, **changes) -> "LineEffects":
        """改动入场、退场和唱字的选项；全部跟随全局时不留下空的逐行设置。"""
        chosen = replace(self.choices(), **changes)
        # 跟随全局的一侧不再保留时长和方向，否则两行看起来一样却比较不相等。
        if chosen.entry_anim == "inherit":
            chosen = replace(chosen, entry_duration_ms=_FOLLOW.entry_duration_ms,
                             wind_entry_direction=None, burn_entry_direction=None)
        if chosen.exit_anim == "inherit":
            chosen = replace(chosen, exit_duration_ms=_FOLLOW.exit_duration_ms,
                             wind_exit_direction=None, burn_exit_direction=None)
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


__all__ = ["LINE_EFFECT_KEYS", "LineEffects", "style_with_line_effects"]
