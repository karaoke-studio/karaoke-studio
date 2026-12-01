"""Captions owned by the alignment views. Media paths and timeline data stay separate."""

from krok_helper.localization import bind_text as bind_workbench_text, tr


def text(source: str, **values) -> str:
    template = tr("Alignment", source)
    return template.format(**values) if values else template


def bind_text(widget, source: str, *, setter: str = "setText", **values):
    """Keep the source for this particular caption, including the latest task status."""
    bind_workbench_text(getattr(widget, setter), "Alignment", source, **values)
    return widget
