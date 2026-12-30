"""Inline layer timing, using the title editor's segment controls and relative end times."""
from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QLabel

from ....domain.visualizer_timing import MAX_WINDOWS, LayerTiming
from ..text import bind
from ..titles import segments
from ..titles.settings import TimeGroup


class LayerTime(TimeGroup):
    changed = pyqtSignal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent, fades_only=True)
        self.layer = ""
        self.total = 0
        self.title = LayerTiming().as_title()
        message = QLabel(self)
        message.setWordWrap(True)
        bind(message.setText, "时间从音频开始算起，只控制图层显隐。请在主预览中查看实际时段。")
        self.body.addWidget(message)
        self.modePicked.connect(lambda mode: self._edit(segments.set_mode(self.title, mode, self.total), ""))
        self.segmentPicked.connect(self._select)
        self.segmentAdded.connect(self._add)
        self.segmentRemoved.connect(lambda key: self._edit(segments.remove(self.title, key), ""))
        self.placed.connect(lambda key, start, end: self._edit(segments.place(self.title, key, start, end, self.total)))
        self.tailChanged.connect(lambda offset, length: self._edit(segments.set_tail(self.title, offset, length)))
        self.entryChanged.connect(lambda _, ms: self._edit(segments.set_fade(self.title, self.key, "in", ms)))
        self.exitChanged.connect(lambda _, ms: self._edit(segments.set_fade(self.title, self.key, "out", ms)))

    def show_layer(self, layer, timing, duration_ms):
        key = self.key if layer == self.layer else ""
        self.layer, self.title = layer, timing.as_title()
        self.total = duration_ms if duration_ms > 0 else 60_000
        self._select(key)

    def _select(self, key):
        rows = segments.segments(self.title, self.total)
        if not any(row.key == key for row in rows):
            key = rows[0].key
        self.sync(self.title, rows, key, self.total, (), None, "", {})
        self.add.setEnabled(len(rows) < MAX_WINDOWS)

    def _edit(self, title, key=None):
        if key is not None:
            self.key = key
        self.changed.emit(self.layer, LayerTiming.from_title(title))

    def _add(self):
        self._edit(*segments.add(self.title, self.total, (self.entry.value(), self.exit.value())))
