"""Declare the outline layers needed by the final Skia glyphs."""

from dataclasses import replace

from ..layout.layout_context import cache_style_variant
from ..ruby.lower_semantics import lower_style
from ..ruby.style_semantics import phase_stroke_widths, ruby_stroke2_enabled, stroke_width_envelope
from ..style.style_semantics import style_for_role_in_layout, style_scheme_changes
from ..text.font_slots import is_n3_latin_text, main_script_stroke_style


def outline_layout_style(style):
    """Reserve both phases once. A wipe must never reflow the text.

    The existing widths drive placement, layer selection, paint bounds and
    clipping. The exact pair for each glyph travels separately in the layout.
    """
    schemes = (*style.custom_style_schemes.values(), *style.singer_style_overrides.values())
    separate_lower = style.lower_ruby_enabled and not style.lower_ruby_follow_upper and bool(style.lower_ruby_style)
    lower = lower_style(style) if separate_lower else style
    if all(s.stroke_before_width_px is None and s.stroke2_before_width_px is None
           for s in (style, lower, *schemes)):
        return style
    base = stroke_width_envelope(style)
    roles = {}
    for name, scheme in style.custom_style_schemes.items():
        look = style_for_role_in_layout(style, name)
        widths = stroke_width_envelope(look, inherited_from=None if scheme.n3_font_inheritance else base)
        roles[name] = replace(scheme, **widths)
    singers = {}
    for key, scheme in style.singer_style_overrides.items():
        look = replace(style, **style_scheme_changes(scheme))
        singers[key] = replace(scheme, **stroke_width_envelope(look, inherited_from=base))
    return replace(style, **base, custom_style_schemes=roles, singer_style_overrides=singers)


@cache_style_variant
def _cell_outlines(style, slot):
    ruby, latin, lower = slot
    independent_lower = lower and not style.lower_ruby_follow_upper and bool(style.lower_ruby_style)
    if independent_lower:
        style = lower_style(style)
    before, after = phase_stroke_widths(style)
    if before is after and not independent_lower:
        return None
    prefix = ("ruby_" if ruby else "") + ("latin_" if latin else "")
    if ruby:
        enabled = ruby_stroke2_enabled(style, latin=latin)
    elif latin and style.latin_stroke2_enabled is not None:
        enabled = style.latin_stroke2_enabled
    else:
        enabled = style.stroke2_enabled
    pair = [[values[prefix + "stroke_width_px"], values[prefix + "stroke2_width_px"] if enabled else 0]
            for values in (before, after)]
    # An independent reading can follow the narrower main width even when
    # the two reading phases are identical. Compare with its reserved ink.
    return pair if independent_lower or pair[0] != pair[1] else None


def write_phase_outlines(final, line, style):
    """Emit [inner, outer increment] only when the layout widths do not suffice."""
    def put(target, char, *, ruby=False, latin=False, lower=False):
        look = style_for_role_in_layout(style, char.role_label)
        pair = _cell_outlines(look, (ruby, latin, lower))
        if not pair:
            return
        if pair[0] == pair[1]:
            outlines = target.get("outlines", {})
            if pair[0] == [outlines.get(key, {}).get("width", 0) for key in ("stroke", "stroke2")]:
                return
        target["phase_outlines"] = pair

    for char, cell in zip(line.chars, final["cells"], strict=True):
        if not cell.get("bitmap_guide"):
            put(cell, char, latin=char.vector_glyph is None and is_n3_latin_text(char.text))
    for group in final.get("ruby_groups", ()):
        put(group, line.chars[group["style_cell"]], ruby=True, lower=group.get("lower", False),
            latin=all(is_n3_latin_text(unit["text"]) for unit in group["units"]))


def declare_outline_layers(ir, plan, *, title):
    styles = [item.layout_style for item in plan.lines]
    has_roles = latin_override = latin_outline = latin_outer_override = latin_outer = False
    for item in plan.lines:
        base = item.layout_style
        labels = {cell.role_label for cell in item.render_line.chars
                  if cell.role_label in base.custom_style_schemes}
        roles = {label: style_for_role_in_layout(base, label) for label in labels}
        styles.extend(roles.values())
        has_roles |= bool(roles)
        for cell in item.render_line.chars:
            if cell.vector_glyph is not None or not is_n3_latin_text(cell.text):
                continue
            look = roles.get(cell.role_label, base)
            latin = main_script_stroke_style(look, cell.text)
            latin_outline |= latin.stroke_width_px > 0
            latin_override |= latin.stroke_width_px != look.stroke_width_px
            outer = latin.stroke2_width_px if latin.stroke2_enabled else 0
            latin_outer |= outer > 0
            latin_outer_override |= outer != (look.stroke2_width_px if look.stroke2_enabled else 0)
    secondary = latin_outer or any(style.stroke2_enabled and style.stroke2_width_px > 0 for style in styles)
    if secondary or latin_outline or any(style.stroke_width_px > 0 for style in styles):
        ir['required_features'].append('p06_primary_solid_outline')
        if has_roles:
            ir['required_features'].append('p08_title_role_outlines' if title else 'p06_role_solid_outlines')
    if latin_override:
        ir['required_features'].append('p06_latin_primary_outline')
    if secondary:
        ir['required_features'].append('p06_secondary_solid_outline')
    if latin_outer_override:
        ir['required_features'].append('p06_latin_secondary_outline')
    return secondary
