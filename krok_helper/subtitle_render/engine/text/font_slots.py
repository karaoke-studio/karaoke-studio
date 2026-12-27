"""Pure main/Latin slot semantics shared by Qt adapters and canonical text."""
from dataclasses import replace
import sys
from krok_helper.subtitle_render.domain.models import Style, effective_font_embolden_px
from krok_helper.subtitle_render.engine.layout.layout_context import cache_style_variant


def body_symbol_family(text):
    """Windows' legacy monochrome slot for single-symbol lyric cells."""
    if sys.platform == 'win32' and len(text) == 1 and is_emoji_text(text):
        return 'Segoe UI Symbol'
    return None


def latin_font_size(style: Style) -> int:
    value = style.latin_font_size_px
    return int(value) if value is not None and int(value) > 0 else int(style.font_size_px)


def latin_font_weight(style: Style) -> int:
    value = style.latin_font_weight
    return int(value) if value is not None and int(value) > 0 else int(style.font_weight)


def latin_italic(style: Style) -> bool:
    """英数槽斜体的生效值：``None`` = 跟随主文字·日文（与描边 2 同链）。"""
    value = style.latin_italic
    return bool(style.italic if value is None else value)


def is_n3_latin_text(text: str) -> bool:
    return bool(text) and all(
        ("0" <= char <= "9" or "A" <= char <= "Z" or "a" <= char <= "z")
        or ("\u00c0" <= char <= "\u00d6"
            or "\u00d8" <= char <= "\u00f6"
            or "\u00f8" <= char <= "\u00ff")
        for char in text
    )


def write_font_embolden(cell: dict, style: Style, text: str, *, ruby: bool = False) -> None:
    """Keep the font snapshot unchanged. Widths are logical pixels in the final scene."""
    if ruby:
        main, latin = "ruby_font_embolden_px", "ruby_latin_font_embolden_px"
    else:
        main, latin = "font_embolden_px", "latin_font_embolden_px"
    width = effective_font_embolden_px(style, latin if is_n3_latin_text(text) else main)
    if width:
        cell['font_embolden_px'] = width


def is_emoji_text(text: str) -> bool:
    return any(
        0x1F000 <= ord(char) <= 0x1FAFF or 0x2600 <= ord(char) <= 0x27BF
        for char in text
    )


def font_style_for_cell(style: Style, text: str) -> tuple[Style, float]:
    """Keep the existing whole-authored-cell Latin classification and inheritance."""
    return _font_slot(style, is_n3_latin_text(text))


@cache_style_variant
def _font_slot(style: Style, latin: bool) -> tuple[Style, float]:
    if not latin:
        return style, 1.0
    return replace(style, font_family=style.font_family_latin or style.font_family,
                   font_size_px=latin_font_size(style), font_weight=latin_font_weight(style),
                   italic=latin_italic(style)), max(50, min(200, int(style.latin_font_stretch_pct))) / 100


def main_script_stroke_style(style: Style, text: str) -> Style:
    """Materialize the active script font slot's outlines into common fields."""
    return _stroke_slot(style, is_n3_latin_text(text))


@cache_style_variant
def _stroke_slot(style: Style, latin: bool) -> Style:
    if latin:
        width = (
            style.stroke_width_px
            if style.latin_stroke_width_px is None
            or int(style.latin_stroke_width_px) <= 0
            else int(style.latin_stroke_width_px)
        )
        enabled = (
            style.stroke2_enabled
            if style.latin_stroke2_enabled is None
            else bool(style.latin_stroke2_enabled)
        )
        width2 = (
            style.stroke2_width_px
            if style.latin_stroke2_width_px is None
            or int(style.latin_stroke2_width_px) <= 0
            else int(style.latin_stroke2_width_px)
        )
    else:
        width = style.stroke_width_px
        enabled = style.stroke2_enabled
        width2 = style.stroke2_width_px
    effective_width2 = max(int(width2), 0) if enabled else 0
    if (
        int(style.stroke_width_px) == int(width)
        and int(style.stroke2_width_px) == effective_width2
    ):
        return style
    return replace(
        style,
        stroke_width_px=max(int(width), 0),
        stroke2_enabled=True,
        stroke2_width_px=effective_width2,
    )

