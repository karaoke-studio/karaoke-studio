"""Seekable background images. The transport is the only clock, even for a one-shot GIF."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from itertools import accumulate

from PyQt6.QtCore import QObject, QThreadPool, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader

from ...domain.background import background_sequence_frame_path
from ...engine.gif_timing import gif_frame_delays_ms


class _Decoder:
    """A single sequential GIF reader, with a byte-limited cache of composited frames."""

    def __init__(self, path, limit):
        self.path = path
        self.cancelled = False
        self.ends = ()
        self._reader = None
        self._next = 0
        self._limit = limit
        self._cache = OrderedDict()
        self._bytes = 0

    def index(self, ms):
        return bisect_right(self.ends, max(0, ms) % self.ends[-1]) if self.ends else 0

    def read(self, ms):
        if not self.ends:
            # Match FFmpeg's GIF demuxer. 0 or 1 centisecond means its 100 ms default.
            self.ends = tuple(accumulate(d if d >= 20 else 100 for d in gif_frame_delays_ms(self.path))) or (100,)
        index = self.index(ms)
        if index in self._cache:
            self._cache.move_to_end(index)
            return index, self._cache[index]
        if self._reader is None or index < self._next:
            self._reader = QImageReader(self.path)
            self._next = 0
        while self._next <= index:
            if self.cancelled:
                return index, QImage()
            image = self._reader.read()
            if image.isNull():
                return index, QImage()
            if self._next not in self._cache:
                if self._limit and max(image.width(), image.height()) > self._limit:
                    image = image.scaled(self._limit, self._limit, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                self._cache[self._next] = image
                self._bytes += image.sizeInBytes()
                while self._bytes > 48 * 1024 * 1024 and len(self._cache) > 1:
                    self._bytes -= self._cache.popitem(last=False)[1].sizeInBytes()
            self._next += 1
        if self._next == len(self.ends):
            self._reader = None
        return index, self._cache[index]


class _SequenceDecoder:
    """Read numbered frames off the GUI thread for the image filter's raw input."""

    def __init__(self, source):
        self.source = source
        self.cancelled = False

    def index(self, ms):
        return background_sequence_frame_path(self.source, ms)

    def read(self, ms):
        path = self.index(ms)
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        return path, reader.read()


class GifFrames(QObject):
    """At most one decode in flight per view. Re-read the latest time when the frame arrives."""

    ready = pyqtSignal()
    _finished = pyqtSignal(object, object, QImage)

    def __init__(self, parent, *, limit=0):
        super().__init__(parent)
        self._limit = limit
        self._finished.connect(self._done, Qt.ConnectionType.QueuedConnection)
        self.clear()

    def clear(self):
        if getattr(self, "_decoder", None) is not None:
            self._decoder.cancelled = True
        self._decoder = None
        self._image = None
        self._index = -1
        self._busy = False

    def at(self, path, ms, *, exact=False):
        if not isinstance(self._decoder, _Decoder) or self._decoder.path != str(path):
            self.clear()
            self._decoder = _Decoder(str(path), self._limit)
        image = self._at(ms)
        return None if exact and self._index != self._decoder.index(ms) else image

    def sequence_at(self, source, ms):
        if not isinstance(self._decoder, _SequenceDecoder) or self._decoder.source != source:
            self.clear()
            self._decoder = _SequenceDecoder(source)
        return self._at(ms)

    @property
    def frame_id(self):
        """The returned frame's GIF index or sequence path, even during a seek."""
        return self._index

    def _at(self, ms):
        decoder = self._decoder
        if not self._busy and self._index != decoder.index(ms):
            self._busy = True

            def decode():
                try:
                    index, image = decoder.read(ms)
                except Exception:
                    index, image = decoder.index(ms), QImage()
                try:
                    self._finished.emit(decoder, index, image)
                except RuntimeError:
                    pass  # The canvas closed while decoding.

            QThreadPool.globalInstance().start(decode)
        return self._image

    def _done(self, decoder, index, image):
        if decoder is self._decoder:
            self._busy = False
            self._index, self._image = index, image
            self.ready.emit()
