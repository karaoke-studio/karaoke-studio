"""Batch unique font instances/cells and freeze canonical line timing metrics.

Discovery and IPC are supplied capabilities. Main-font baseline metrics remain
independent of the line's glyph contents, including an all-Latin or empty line.
"""
from dataclasses import dataclass, replace, asdict, field
import hashlib
import json

from krok_helper.messages import SourceMessage
from ..role_effects import reserve_role_images
from .skia_batch import TextMeasurementBatch
from .font_slots import font_style_for_cell, main_script_stroke_style
from .metric_snapshot import CellMetric, LineMetric, TextMetricSnapshot
from .skia_width import cell_geometry, interval_width
from ..layout.line.skia_rows import RowFrame, source_row_frames
from krok_helper.subtitle_render.engine.style.style_semantics import style_for_role_in_layout
from krok_helper.subtitle_render.engine.guide.skia_vector import vector_guide_metrics
from krok_helper.subtitle_render.engine.guide.skia_bitmap import bitmap_guide_metrics, bitmap_guide_timing_width
from krok_helper.subtitle_render.engine.guide.semantics import guide_symbol_is_bitmap


@dataclass(frozen=True)
class MeasuredLine:
    cells: tuple
    run_indices: tuple[int, ...]
    widths: tuple[float, ...]
    offsets: tuple[float, ...]
    edge_sizes: tuple[int, ...]
    baseline_metrics: dict
    row_frame: RowFrame | None = None
    slot_metrics: tuple = ()
    ink_outline_radii: tuple[float, ...] = ()
    role_padding: dict[int, tuple[int, int]] = field(default_factory=dict)

    def text_range(self, index, left):
        before, after = self.role_padding.get(index, (0, 0))
        return left + before, left + self.widths[index] - after


@dataclass(frozen=True)
class MeasuredTrack:
    fonts: dict
    runs: tuple
    lines: tuple[MeasuredLine, ...]
    snapshot: TextMetricSnapshot
    identity: str
    identity_inputs: dict = field(default_factory=dict, repr=False, compare=False)


def rebind_measured_track(measured, rendered, style):
    """Bind unchanged geometry to the current style-sensitive timing snapshot."""
    from ..value_signature import value_signature
    from ..layout.line.style import style_for_line
    snapshot = TextMetricSnapshot(tuple(replace(row, style_signature=value_signature(style_for_line(style, line)))
                                        for row, line in zip(measured.snapshot.lines, rendered.lines, strict=True)))
    signature = dict(measured.identity_inputs, cells=snapshot.identity)
    identity = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return replace(measured, snapshot=snapshot, identity=identity)


def measure_track(track, style, line_styles, *, resolve_font, measure) -> MeasuredTrack:
    batch = TextMeasurementBatch(resolve_font)
    instance = batch.instance

    references = []
    for line, appearance in zip(track.lines, line_styles, strict=True):
        main = instance(appearance)
        cells = []
        role_styles = {}
        for char in line.chars:
            if char.role_label not in role_styles:
                role_styles[char.role_label] = style_for_role_in_layout(appearance, char.role_label)
            role_style = role_styles[char.role_label]
            if char.vector_glyph is not None:
                # Guides use the role's main font box and size, independently of their shape.
                cells.append((instance(role_style), None, role_style))
                continue
            appearance_slot = main_script_stroke_style(role_style, char.text)
            selected, stretch = font_style_for_cell(appearance_slot, char.text)
            run = instance(selected, stretch, text=char.text, body=True)
            cells.append((run, batch.cell(run, char.text), selected))
        references.append((main, cells))
    measured = batch.measure(measure)
    lines, snapshots = [], []
    glyph_table = None
    for line, appearance, (main, references) in zip(track.lines, line_styles, references, strict=True):
        row = []
        for char, (run, index, selected) in zip(line.chars, references, strict=True):
            if index is not None:
                row.append(measured[run]['cells'][index])
                continue
            if guide_symbol_is_bitmap(char.vector_glyph):
                # bitmap_guide_schema=1: the image box is the cell's ink.
                row.append(bitmap_guide_metrics(char.vector_glyph, selected.font_size_px,
                                                measured[run]['font_metrics'], selected.stroke_width_px))
                continue
            if glyph_table is None:
                from krok_helper.subtitle_render.native.protocol import VectorGlyphTable
                glyph_table = VectorGlyphTable()
            glyph_id = glyph_table.reference(char.vector_glyph)
            if glyph_id is None:
                raise ValueError(SourceMessage('Skia 导唱符缺少矢量轮廓'))
            row.append(vector_guide_metrics(glyph_table.payload[glyph_id], selected.font_size_px,
                                            measured[run]['font_metrics'], glyph_id, char.vector_glyph))
        cells = tuple(row)
        edge_sizes = tuple(max(int(selected.stroke_width_px), 0) for _, _, selected in references)
        geometry = [(cell['advance'], 0.0) if char.vector_glyph is not None
                    else cell_geometry(char.text, cell, selected, edge_size=edge)
                    for char, cell, (_, _, selected), edge in zip(line.chars, cells, references, edge_sizes, strict=True)]
        padding = reserve_role_images(line, appearance, geometry)
        widths = tuple(g[0] for g in geometry)
        # Guide layout uses the GPU's fractional advance. The shared timeline
        # uses the existing integer guide width for both timing weights.
        timing_widths = tuple(
            bitmap_guide_timing_width(char.vector_glyph, selected) if guide_symbol_is_bitmap(char.vector_glyph)
            else round(width) if char.vector_glyph is not None
            else interval_width(char.text, cell, selected, edge_size=edge)
            for char, width, cell, (_, _, selected), edge
            in zip(line.chars, widths, cells, references, edge_sizes, strict=True))
        ink_outline_radii = ()
        if appearance.include_ruby_in_line_width and not appearance.vertical:
            # Bitmap guides paint the image directly, without either glyph outline.
            ink_outline_radii = tuple(
                0.0 if cell.get('bitmap_guide') else
                (edge + (max(selected.stroke2_width_px, 0) if selected.stroke2_enabled else 0)) / 2
                for cell, (_, _, selected), edge in zip(cells, references, edge_sizes, strict=True))
        lines.append(MeasuredLine(cells, tuple(r for r, _, _ in references), widths,
                                  tuple(g[1] for g in geometry), edge_sizes, measured[main]['font_metrics'],
                                  slot_metrics=tuple(measured[r]['font_metrics'] for r, _, _ in references),
                                  ink_outline_radii=ink_outline_radii, role_padding=padding))
        snapshots.append(LineMetric.capture(line, style,
            [CellMetric.from_payload(c.text, m) for c, m in zip(line.chars, cells, strict=True)], layout_widths=timing_widths))
    snapshot = TextMetricSnapshot(tuple(snapshots))
    def row_frames(requests):
        from ..ruby.skia_reference import measure_annotated_rows
        return measure_annotated_rows(requests, resolve_font=resolve_font, measure=measure)
    rows = source_row_frames(track, style, line_styles, lines,
        resolve_frames=row_frames if any(s.lower_ruby_enabled for s in line_styles) else None)
    lines = [replace(line, row_frame=row) for line, row in zip(lines, rows, strict=True)]
    # A main-font replacement must invalidate even a line with only Latin glyphs.
    signature = {'cells': snapshot.identity, 'fonts': [r['font_metrics'] for r in measured],
                 'rows': [asdict(row) if row is not None else None for row in rows]}
    if any(len(run['font_ids']) > 1 for run in batch.runs):
        signature['font_chains'] = [r['font_chain'] for r in measured]
    identity = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return MeasuredTrack(batch.fonts, batch.resolved_runs(),
                         tuple(lines), snapshot, identity, signature)
