"""Fixed horizontal lane placement from canonical metrics; no Qt measurement.

Legacy anchors its ink union and reserves the style's ruby allowance even on
rubyless lines. N3 anchors the cell grid and uses an integer em-height box.
"""
from dataclasses import dataclass
import math
from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.models import effective_ruby_font_size_px
from .alignment import lane_alignment, lane_offset_x, lane_offset_y, row_layout_params


@dataclass(frozen=True)
class LinePosition:
    offset_x: float
    baseline_y: float


def legacy_ruby_allowance(style):
    ruby_size = effective_ruby_font_size_px(style)
    ruby_edge = style.ruby_stroke_width_px
    if ruby_edge is None:
        edge = max(int(style.stroke_width_px), 0)
        ruby_edge = math.floor(edge * ruby_size / max(int(style.font_size_px), 1) + 0.5)
    return max(style.ruby_gap_px + ruby_size + max(int(ruby_edge), 0), 0)


def horizontal_frame(style, metrics, row_frame=None):
    """Main row ascent, descent and the separate top reading allowance."""
    edge = max(int(style.stroke_width_px), 0)
    if style.layout_semantics == 'legacy':
        ascent, descent = float(metrics['ascent']), float(metrics['descent'])
        edge2 = max(int(style.stroke2_width_px), 0) if style.stroke2_enabled else 0
        visual_pad = math.ceil((edge + edge2) / 2)
        ascent += visual_pad
        descent += visual_pad
        extra = legacy_ruby_allowance(style)
    elif style.layout_semantics == 'n3_1074':
        size = max(int(style.font_size_px), 1)
        descent = math.floor(size * max(float(metrics['descent']), 0)
                             / max(float(metrics['ascent']) + float(metrics['descent']), 1))
        descent += edge // 2
        ascent, extra = size + edge - descent, 0
    else:
        raise ValueError(SourceMessage('Skia 不支持此布局语义'))
    if row_frame is not None:
        return row_frame.ascent, row_frame.descent, row_frame.ruby_extra
    return ascent, descent, extra


def place_horizontal_line(item, metrics, *, width, height, ink_left, ink_right, layout_width, row_frame=None,
                          inline_width=0, anchor=None):
    style = item.layout_style
    mode = style.line_horizontal_layout
    if mode not in {'center', 'asymmetric', 'per_row'}:
        raise ValueError(SourceMessage('Skia 行水平布局无效'))
    lanes = max(len(style.line_alignments), 1) if style.dual_line_layout else 1
    if not 0 <= item.lane < lanes:
        raise ValueError(SourceMessage('Skia 行网格索引无效'))
    if style.line_y_position not in {'top', 'center', 'bottom'}:
        raise ValueError(SourceMessage('Skia 行纵向位置无效'))
    ascent, descent, extra = horizontal_frame(style, metrics, row_frame)
    left, right = (ink_left, ink_right) if style.layout_semantics == 'legacy' else (0, max(layout_width, 1))
    if anchor is not None:
        left, right = anchor
    if inline_width:
        left, right = min(left, -inline_width), max(right, 0)
    row_align, row_x, row_y = row_layout_params(style, item.lane)
    margin = style.horizontal_margin_px
    x_extra, y_extra = 0, 0
    if mode == 'per_row':
        y_extra = row_y if item.lane < 2 else 0
    if item.center_override or mode == 'center':
        align = 'center'
    elif mode == 'per_row':
        align, margin, x_extra = row_align, 0, row_x
    else:
        # Use page metadata from the shared plan, never the current visible text.
        if not style.line_alignments:
            raise ValueError(SourceMessage('Skia 非对称布局至少需要一个对齐项'))
        align = lane_alignment(style, item.lane, item.page_line_count)
    if align == 'left':
        x = margin - left
    elif align == 'right':
        x = width - margin - right
    elif align == 'center':
        x = (width - left - right) / 2
    else:
        raise ValueError(SourceMessage('Skia 行水平对齐无效'))
    step = ascent + descent + style.line_gap_px
    if style.line_y_position == 'top':
        baseline = style.line_y_margin_px + extra + ascent
    elif style.line_y_position == 'center':
        block = (ascent + descent) * lanes + style.line_gap_px * (lanes - 1)
        baseline = (height - block) / 2 + ascent
        if lanes == 1:
            baseline += extra / 2
        if row_frame is not None:
            # Shared source row frames use integer block placement, while the
            # default-only native path retains its fractional sampling.
            baseline = ((height-block-extra)//2+extra+ascent if lanes == 1
                        else (height-block)//2+ascent)
    else:
        baseline = height - style.line_y_margin_px - descent - step * (lanes - 1)
    # Match the shared native projection's distinct alignment/offset slots.
    offset_rows = item.page_line_count if style.dual_line_layout and mode == 'asymmetric' else None
    return LinePosition(x + x_extra + lane_offset_x(style, item.lane, offset_rows),
                        baseline + step * item.lane + y_extra + lane_offset_y(style, item.lane, offset_rows))
