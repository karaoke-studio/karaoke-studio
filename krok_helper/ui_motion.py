"""Short, interruptible feedback for workbench controls."""

from __future__ import annotations

from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QRectF, QSize, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QAbstractButton, QButtonGroup, QSizePolicy, QStyle, QWidget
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


class SegmentGroup(QButtonGroup):
    """Exclusive siblings. The selection is immediate, only its fill travels."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._selected = None
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(160)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._repaint)
        self.buttonToggled.connect(self._selection_changed)

    def _repaint(self, _value=None) -> None:
        for button in self.buttons():
            button.update()

    def _selection_changed(self, button, checked: bool) -> None:
        if not checked:
            return
        previous = self._selected
        if previous is not None and previous.isVisible() and can_animate(button):
            start = self.highlight_rect()
            self._slide.stop()
            self._slide.setStartValue(start)
            self._slide.setEndValue(QRectF(button.geometry()))
            self._slide.start()
        else:
            self._slide.stop()
        self._selected = button
        self._repaint()

    def finish(self) -> None:
        self._slide.stop()

    def highlight_rect(self) -> QRectF:
        if self._slide.state() == QAbstractAnimation.State.Running:
            return self._slide.currentValue()
        return QRectF(self._selected.geometry())


class SegmentButton(HoverMotion, QAbstractButton):
    """Clip the moving fill and contrasting text to this button's surface."""

    def __init__(self, group: SegmentGroup, *, variant: str = ""):
        super().__init__(group.parent())
        self.variant = variant
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        group.addButton(self)

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance(self.text()) + 20, max(30, metrics.height() + 10))

    def hideEvent(self, event) -> None:
        self.group().finish()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled() and self.group():
            self.group().finish()

    def paintEvent(self, event) -> None:
        from krok_helper.theme_workbench import drop_card_palette, palette

        p = palette()
        group = self.group()
        selected = group.checkedButton()
        inset = 0 if self.variant else 3
        bounds = QRectF(self.rect()).adjusted(inset + 0.5, 0.5, -inset - 0.5, -0.5)
        face = QPainterPath()
        face.addRoundedRect(bounds, 6, 6)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.variant:
                painter.setBrush(QColor(p.input_bg))
                painter.setPen(QColor(p.input_border))
                painter.drawPath(face)
            if self.hover_progress() or self.isDown():
                tint = QColor(p.accent_primary)
                tint.setAlpha(42 if self.isDown() else round(26 * self.hover_progress()))
                painter.fillPath(face, tint)
            painter.setPen(QColor(p.text_primary if self.isEnabled() else p.text_disabled))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, self.text())
            if selected is not None and self.isEnabled():
                thumb = group.highlight_rect()
                thumb = QRectF(thumb.x() - self.x() + inset, 0, thumb.width() - 2 * inset, self.height())
                if thumb.intersects(QRectF(self.rect())):
                    fill, ink = p.accent_primary, p.on_accent
                    if selected.variant:
                        fill = drop_card_palette(selected.variant).accent
                        ink = "#15171C" if p.is_dark else "#FFFFFF"
                    painter.save()
                    slide = QPainterPath()
                    slide.addRoundedRect(thumb, 6, 6)
                    painter.fillPath(slide, QColor(fill))
                    painter.setClipPath(slide)
                    painter.setPen(QColor(ink))
                    painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, self.text())
                    painter.restore()
            if self.hasFocus() and self.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(p.text_primary), 1, Qt.PenStyle.DotLine))
                painter.drawRoundedRect(bounds.adjusted(2, 2, -2, -2), 4, 4)
