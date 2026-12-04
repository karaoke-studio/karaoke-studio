"""Per-layout-pass size basis for indicator signals that follow the lyric font."""

from __future__ import annotations

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.engine.layout.layout_context import _LAYOUT_PASS
from krok_helper.subtitle_render.engine.style.style_semantics import auto_appearance_basis


def set_signal_auto_basis(style: Style, primary_track: TimingTrack | None) -> None:
    """渲染入口登记「跟随字体」大小推导基准（主轨信号宿主行口径）。

    基准 = 主轨段首行最高频首角色方案叠加全局样式（与 auto 档装饰源
    「段首行第一个角色」同构，见 ``auto_appearance_basis``）。只在排版
    区间内生效（区间外是独立工具调用，回退全局主样式旧口径）。基准以
    ``id(style)`` 为键：入口做完输出高度换算后传入换算后的 style 对象，
    深处的物化点用同一个对象取值。每帧一次计数，区间内复用（宿主行判定
    命中 ``signal_heads`` 同一缓存）。
    """
    cache = getattr(_LAYOUT_PASS, "signal_auto_basis", None)
    if cache is None:
        return
    basis = auto_appearance_basis(style, primary_track)
    cache[id(style)] = basis
    _LAYOUT_PASS.signal_auto_basis_refs.append(style)


def signal_auto_basis(style: Style) -> Style | None:
    """读取当前排版区间登记的推导基准；未登记返回 ``None``（旧口径）。"""
    cache = getattr(_LAYOUT_PASS, "signal_auto_basis", None)
    if cache is None:
        return None
    return cache.get(id(style))
