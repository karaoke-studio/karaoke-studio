"""Loop a transition on the existing preview transport, in display milliseconds."""

from __future__ import annotations

import math

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ...domain.roll import RollTimelinePlan, roll_transition_interval


def audition_range(plan: RollTimelinePlan, segment: str, edge: str) -> tuple[int, int]:
    """Include moving picture on both sides of the transition, without crossing another cut."""
    begin, end = roll_transition_interval(plan, segment, edge)
    main = edge == "main"
    if segment == "pre":
        low, high = 0, plan.main_end_ms if main else plan.pre_ms
    else:
        low = plan.main_start_ms if main else plan.main_end_ms
        high = plan.main_end_ms + plan.post_ms
    return max(low, math.floor(begin) - 850), min(high, math.ceil(end) + 850)


class RollAudition(QObject):
    """Borrow the shared player until stopped, hidden, or explicitly navigated away."""

    changed = pyqtSignal()
    positionChanged = pyqtSignal(int)

    def __init__(self, transport, parent=None):
        super().__init__(parent)
        self.transport = transport
        self.key: tuple[str, str] | None = None
        self.loop = True
        self.start_ms = self.end_ms = self._return_ms = 0
        self._seeking = False
        # At the end of a tick the transport may pause and is still suppressing
        # seeks. Restart only after it returns to the event loop.
        self._boundary = QTimer(self, interval=0, singleShot=True)
        self._boundary.timeout.connect(self._finish_pass)
        transport.timeChanged.connect(self._tick)
        transport.seekRequested.connect(self._external_seek)
        transport.playbackStateChanged.connect(self._state_changed)

    def start(self, plan: RollTimelinePlan, segment: str, edge: str) -> None:
        if not self.key:
            self._return_ms = self.transport.current_time_ms
        self.key = (segment, edge)
        self.refresh(plan, start=True)

    def refresh(self, plan: RollTimelinePlan, *, start: bool = False) -> None:
        if not self.key:
            return
        segment, edge = self.key
        if not (plan.has_pre if segment == "pre" else plan.has_post):
            self.stop()
            return
        self.start_ms, self.end_ms = audition_range(plan, segment, edge)
        if start or self.transport.is_playing():
            self._play_from_start()
        else:
            self.seek(self.transport.current_time_ms)
        self.changed.emit()

    def _play_from_start(self) -> None:
        self._boundary.stop()
        self.transport.pause()
        self.seek(self.start_ms)
        self.transport.play()

    def _external_seek(self, ms: int) -> None:
        if self.key and not self._seeking:
            self._boundary.stop()
            if not self.start_ms <= ms < self.end_ms:
                # A deliberate jump in the main workspace releases the loop.
                self.key = None
                self.changed.emit()

    def seek(self, ms: int) -> None:
        if self.key:
            self._boundary.stop()
            self._seeking = True
            try:
                self.transport.set_time(max(self.start_ms, min(ms, self.end_ms - 1)))
            finally:
                self._seeking = False

    def _tick(self, ms: int) -> None:
        if self.key:
            self.positionChanged.emit(ms)
            if ms >= self.end_ms and not self._boundary.isActive():
                self._boundary.start()

    def _finish_pass(self) -> None:
        if self.key:
            if self.loop:
                self._play_from_start()
            else:
                self.transport.pause()
                self.seek(self.end_ms - 1)

    def _state_changed(self, playing: bool) -> None:
        if self.key:
            self.changed.emit()

    def toggle(self) -> None:
        if not self.key:
            return
        if self.transport.is_playing():
            self._boundary.stop()
            self.transport.pause()
        elif self.transport.current_time_ms >= self.end_ms - 1:
            self._play_from_start()
        else:
            self.transport.play()

    def stop(self) -> None:
        if self.key:
            self._boundary.stop()
            self.key = None
            self.transport.pause()
            self.transport.set_time(self._return_ms)
            self.changed.emit()
