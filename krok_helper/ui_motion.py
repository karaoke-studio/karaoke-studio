"""Short, interruptible feedback for workbench controls."""

from __future__ import annotations

from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QRectF, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QStyle, QWidget
from qfluentwidgets import PrimaryPushButton, PushButton


def can_animate(widget: QWidget) -> bool:
    return bool(
        widget.isVisible() and widget.isEnabled()
        and widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animate, None, widget)
    )


class HoverMotion:
    """Mixin for small controls. Allocate only on first hover, reverse in place."""

    _hover_animation: QVariantAnimation | None = None
    _hover_duration = 110

    def _set_hover(self, active: bool) -> None:
        animation = self._hover_animation
        if not active and animation is None:
            return
        if animation is None:
            animation = self._hover_animation = QVariantAnimation(self)
            animation.setDuration(self._hover_duration)
            animation.setEasingCurve(QEasingCurve.Type.InOutSine)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.valueChanged.connect(self._hover_changed)
        target = animation.duration() if active else 0
        if not can_animate(self) or animation.currentTime() == target:
            animation.stop()
            animation.setCurrentTime(target)
            return
        animation.setDirection(
            QAbstractAnimation.Direction.Forward if active else QAbstractAnimation.Direction.Backward
        )
        if animation.state() != QAbstractAnimation.State.Running:
            animation.start()

    def _hover_changed(self, _value) -> None:
        self.update()

    def hover_progress(self) -> float:
        return self._hover_animation.currentValue() if self._hover_animation is not None else 0.0

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if self.isEnabled():
            self._set_hover(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._set_hover(False)

    def hideEvent(self, event) -> None:
        if self._hover_animation is not None:
            self._hover_animation.stop()
            self._hover_animation.setCurrentTime(0)
        super().hideEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self._set_hover(self.isEnabled() and self.isVisible() and self.underMouse())


class _ButtonFeedback(HoverMotion):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        pressed = self.isDown()
        amount = self.hover_progress()
        if not self.isEnabled() or self.isFlat() or not (pressed or amount):
            return
        from krok_helper.theme_workbench import palette

        p = palette()
        primary = isinstance(self, PrimaryPushButton)
        tint = QColor("#FFFFFF" if primary else p.accent_primary)
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        surface = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        if pressed:
            # Recess the top edge without moving the hit target or its layout.
            tint = QColor(0, 0, 0, 50 if p.is_dark else 32)
            surface.setColorAt(0, tint)
            surface.setColorAt(0.40, QColor(0, 0, 0, 6))
        else:
            tint.setAlpha(round((44 if primary else 24) * amount))
            surface.setColorAt(0, tint)
            tint.setAlpha(0)
            surface.setColorAt(0.84, tint)
            tint.setAlpha(round((80 if primary else 110) * amount))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(tint, 1.0))
            painter.setBrush(surface)
            radius = 6 if primary else 5
            painter.drawRoundedRect(rect, radius, radius)


class ActionButton(_ButtonFeedback, PushButton):
    """Fluent button with local hover and press feedback."""


class PrimaryActionButton(_ButtonFeedback, PrimaryPushButton):
    """Primary variant, retaining Fluent's theme-aware icon rendering."""


class DropHighlight(HoverMotion):
    """Paint above the frame background but below its text and action widgets."""

    _hover_duration = 150
    _hover_radius = 8

    def _highlight_color(self) -> str | None:
        from krok_helper.theme_workbench import palette

        return palette().accent_primary if not self._dragging else None

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        amount = self.hover_progress()
        if not amount:
            return
        color = self._highlight_color()
        if not color:
            return
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        tint = QColor(color)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            tint.setAlpha(round(185 * amount))
            painter.setPen(QPen(tint, 1.25))
            tint.setAlpha(round(16 * amount))
            painter.setBrush(tint)
            radius = self._hover_radius - 0.75
            painter.drawRoundedRect(rect, radius, radius)
