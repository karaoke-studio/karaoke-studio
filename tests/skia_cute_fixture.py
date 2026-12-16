"""用两种字速的带注音歌词对照实际浮窗和导出同一帧。"""
from dataclasses import replace

from PyQt6.QtGui import QFontDatabase

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.paint import KaraokeColorState, KaraokeColors, PaintFill
from krok_helper.subtitle_render.domain.timing import RubyAnnotation, TimingChar, TimingLine, TimingTrack
from post_filter_fixture import filter_style


def cute_lyric_sample(fast: bool):
    """慢句包含长音，快句在相邻字符之间留 110 ms，用相同样式验证自动减少爪印。"""
    text, step, readings = (
        ("風と駆け出そう", 110, ((0, "かぜ"), (2, "か"), (4, "だ"))) if fast
        else ("星の夜", 370, ((0, "ほし"), (2, "よる")))
    )
    chars = [TimingChar(char, 400 + index * step) for index, char in enumerate(text)]
    line = TimingLine(chars=chars, end_ms=400 + len(chars) * step, display_start_override_ms=0,
                      display_end_override_ms=2000, track_line_index=0)
    rubies = [RubyAnnotation(text[index], kana, pos_start_ms=chars[index].start_ms, pos_end_ms=chars[index].start_ms + step,
                             target_line_index=0, target_char_start=index, target_char_end=index+1)
              for index, kana in readings]
    families = QFontDatabase.families(QFontDatabase.WritingSystem.Japanese)
    names = ("Meiryo", "Yu Gothic", "Hiragino Sans", "Noto Sans CJK JP", "Noto Sans JP", *families)
    installed = set(QFontDatabase.families())
    family = next((name for name in names if name in installed), "sans-serif")
    before = KaraokeColorState(text=PaintFill(color="#FFF3D4"), stroke=PaintFill(color="#583944"))
    colors = KaraokeColors(before=before, after=replace(before, text=PaintFill(color="#EF7997")))
    style = filter_style(font_family=family, font_size_px=148, ruby_font_family=family, ruby_font_size_px=52,
                  ruby_gap_px=9, karaoke_colors=colors, ruby_colors_follow_main=True, stroke_width_px=5,
                  ruby_stroke_width_px=2, stroke2_enabled=False, ruby_stroke2_enabled=False,
                  decoration_kind="none", ruby_decoration_kind="none", dual_line_layout=False,
                  smart_horizontal="none", line_horizontal_layout="center", line_y_position="center",
                  entry_anim="pudding_bounce", exit_anim="pudding_bounce", entry_lead_ms=400,
                  exit_fade_ms=400, sing_fx="paw_stamp", fx_particle_color_mode="color",
                  fx_particle_color="#FFAD75", fx_particle_color2="#FFAD75", fx_particle_size_em=0.48,
                  karaoke_anim="utopia_scanline", scanline_enabled=True, wipe_feather_px=2,
                  post_filter_enabled=True, post_filter_kind="line_boil", post_filter_trigger="always",
                  post_filter_strength_pct=65, post_filter_param_pct=50)
    return TimingTrack(lines=[line], rubies=rubies), style
