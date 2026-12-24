"""Short, interruptible transitions for workbench pages and controls."""

from __future__ import annotations

import sys

from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QRectF, QSequentialAnimationGroup,
    QSize, Qt, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton, QButtonGroup, QGraphicsEffect, QLabel, QLayout, QSizePolicy,
    QStackedWidget, QStyle, QVBoxLayout, QWidget, QWIDGETSIZE_MAX,
)
from qfluentwidgets import PrimaryPushButton, ProgressBar, PushButton


def can_animate(widget: QWidget) -> bool:
    return bool(
        widget.isVisible() and widget.isEnabled()
        and widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animate, None, widget)
    )


class PageTransition(QWidget):
    """Slide two snapshots, keeping the live stack at its final geometry."""

    def __init__(self, stack: QStackedWidget):
        from krok_helper.app_event_hub import app_event_hub
        from krok_helper.theme_workbench import theme

        container = stack.parentWidget()
        super().__init__(container)
        self._stack = stack
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._old = self._new = QPixmap()
        self._direction = 1
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(200)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(1.0)
        self.motion.valueChanged.connect(lambda _: self.update())
        self.motion.finished.connect(self._reveal)
        container.installEventFilter(self)
        theme.changing.connect(self.stop)
        app_event_hub().subscribe((
            QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.KeyPress,
            QEvent.Type.TouchBegin, QEvent.Type.DragEnter,
        ), self._on_input)

    def _on_input(self, obj, event) -> None:
        if self.isVisible() and isinstance(obj, QWidget) and self.parentWidget().isAncestorOf(obj):
            self._reveal()

    def eventFilter(self, obj, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Hide, QEvent.Type.DevicePixelRatioChange):
            self.stop()
        return False

    def capture(self, target: QWidget) -> QPixmap | None:
        container = self.parentWidget()
        if not can_animate(container) or container.window().isMinimized():
            self.stop()
            return None
        # Capture the current composite on a second click. The live stack may
        # already be a whole page ahead of what the user can see.
        if self.isVisible():
            frame = self.grab()
            self.stop()
        else:
            frame = container.grab()
        self._direction = 1 if self._stack.indexOf(target) > self._stack.currentIndex() else -1
        return None if frame.isNull() else frame

    def play(self, outgoing: QPixmap) -> None:
        container = self.parentWidget()
        # Capture the margins too. The two editors extend 24 px further on
        # both sides, so page-local coordinates would jump at the endpoints.
        container.layout().activate()
        self._stack.layout().activate()
        incoming = container.grab()
        if (incoming.isNull() or incoming.size() != outgoing.size()
                or incoming.devicePixelRatio() != outgoing.devicePixelRatio()):
            return
        self._old, self._new = outgoing, incoming
        self.setGeometry(container.rect())
        # The embedded editor can promote the stack to a native child window.
        # In that case only a native sibling can cover it.
        if self._stack.testAttribute(Qt.WidgetAttribute.WA_NativeWindow):
            self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.show()
        self.raise_()
        self.motion.start()

    def stop(self) -> None:
        self.motion.stop()
        self.hide()
        self._old = self._new = QPixmap()

    def _reveal(self) -> None:
        self.stop()
        # On macOS a native stack has its own layer. The opaque overlay kept Qt
        # from painting it, so it still holds the previous page. Repaint before
        # returning to the event loop, or that page can reach the screen again.
        if sys.platform == "darwin" and self._stack.testAttribute(Qt.WidgetAttribute.WA_NativeWindow):
            self._stack.repaint()

    @staticmethod
    def _smoothstep(t: float) -> float:
        t = max(0.0, min(1.0, t))
        return t * t * (3 - 2 * t)

    def paintEvent(self, event) -> None:
        from krok_helper.theme_workbench import palette

        t = self.motion.currentValue()
        # Stagger the two curves so dense text never crosses at full contrast.
        leaving = 1 - self._smoothstep(t / 0.36)
        entering = self._smoothstep((t - 0.12) / 0.36)
        distance = self._direction * min(48, self.width() * 0.035)
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor(palette().shell_bg))
            if leaving:
                painter.setOpacity(leaving)
                painter.drawPixmap(-round(distance * t), 0, self._old)
            if entering:
                painter.setOpacity(entering)
                painter.drawPixmap(round(distance * (1 - t) ** 2), 0, self._new)


class _Arrival(QGraphicsEffect):
    """Animate small pieces of content without moving their layout or hit areas."""

    def __init__(self, widget: QWidget, duration: int, scale_from: float):
        super().__init__(widget)
        self._scale_from = scale_from
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(duration)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(1.0)
        self.motion.valueChanged.connect(lambda _: self.update())
        self.motion.finished.connect(self._remove)
        widget.installEventFilter(self)

    def draw(self, painter: QPainter) -> None:
        t = self.motion.currentValue()
        painter.save()
        painter.setOpacity(t)
        painter.translate(0, round(4 * (1 - t)))
        pixmap, offset = self.sourcePixmap()
        if self._scale_from != 1.0:
            center = self.sourceBoundingRect().center()
            scale = self._scale_from + (1 - self._scale_from) * t
            painter.translate(center)
            painter.scale(scale, scale)
            painter.translate(-center)
        painter.drawPixmap(offset, pixmap)
        painter.restore()

    def _remove(self) -> None:
        self.parent().setGraphicsEffect(None)

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Hide:
            self.motion.stop()
            self.setEnabled(False)
            self.deleteLater()
        return False


def reveal_content(*widgets: QWidget, duration: int = 180, scale_from: float = 1.0) -> None:
    for widget in widgets:
        if not can_animate(widget):
            continue
        effect = widget.graphicsEffect()
        if effect is None or isinstance(effect, _Arrival):
            arrival = _Arrival(widget, duration, scale_from)
            widget.setGraphicsEffect(arrival)
            arrival.motion.start()


def reveal_material(*labels: QWidget) -> None:
    reveal_content(*labels, duration=150)


class TaskStatusLabel(QLabel):
    """Change the message immediately and ease just its foreground color."""

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.role = None
        self._color = QVariantAnimation(self)
        self._color.setDuration(150)
        self._color.valueChanged.connect(self._apply_color)
        self.set_role(None)

    def _apply_color(self, color: QColor) -> None:
        colors = self.palette()
        colors.setColor(QPalette.ColorRole.WindowText, color)
        self.setPalette(colors)

    def set_role(self, role: str | None) -> None:
        from krok_helper.theme_workbench import palette

        p = palette()
        target = QColor({
            "processing": p.processing_text, "success": p.success_text, "error": p.error_text,
        }.get(role, p.text_secondary))
        changed = self.role != role
        self.role = role
        self._color.stop()
        if changed and can_animate(self):
            self._color.setStartValue(self.palette().windowText().color())
            self._color.setEndValue(target)
            self._color.start()
        else:
            self._apply_color(target)

    def hideEvent(self, event) -> None:
        if self._color.state() == QAbstractAnimation.State.Running:
            self.set_role(self.role)
        super().hideEvent(event)


class TaskProgressBar(ProgressBar):
    """Reuse Fluent's visual value, keeping value() and signals synchronous."""

    def _onValueChanged(self, value: int) -> None:
        self.ani.stop()
        if not self.useAni or value <= self.minimum() or value < self.val or not can_animate(self):
            self.setVal(float(value))
            return
        self.ani.setDuration(120)
        self.ani.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.ani.setStartValue(float(self.val))
        self.ani.setEndValue(float(value))
        self.ani.start()

    def reset(self) -> None:
        self.ani.stop()
        super().reset()
        self.setVal(float(self.minimum()))

    def hideEvent(self, event) -> None:
        self.ani.stop()
        self.setVal(float(max(self.minimum(), self.value())))
        super().hideEvent(event)


class _SuccessMark(QWidget):
    """A mouse-transparent badge that never replaces the action's icon or text."""

    def __init__(self, button: QAbstractButton):
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(16, 16)
        self._sequence = QSequentialAnimationGroup(self)
        self._sequence.finished.connect(self.hide)
        self._enter = QVariantAnimation(self)
        self._enter.setDuration(200)
        self._enter.setStartValue(0.0)
        self._enter.setEndValue(1.0)
        self._enter.valueChanged.connect(lambda _: self.update())
        self._sequence.addAnimation(self._enter)
        self._sequence.addPause(550)

    def play(self) -> None:
        self._sequence.stop()
        self.move(self.parentWidget().width() - self.width() - 1, 1)
        self.show()
        self.raise_()
        self._sequence.start()

    def hideEvent(self, event) -> None:
        self._sequence.stop()
        self.hide()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        from krok_helper.theme_workbench import palette

        p = palette()
        t = self._enter.currentValue()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setOpacity(min(1.0, t * 3))
            painter.setBrush(QColor(p.success_bg))
            painter.setPen(QColor(p.success_text))
            painter.drawEllipse(QRectF(0.5, 0.5, 15, 15))
            painter.setPen(QPen(QColor(p.success_text), 1.8, cap=Qt.PenCapStyle.RoundCap))
            check = QPainterPath()
            check.moveTo(4, 8)
            check.lineTo(7, 11)
            check.lineTo(12, 5)
            painter.drawPath(check.trimmed(0, t))


def show_success(button: QAbstractButton) -> None:
    if can_animate(button):
        mark = button.findChild(_SuccessMark) or _SuccessMark(button)
        mark.play()


class RevealSection(QWidget):
    """Clip the content during a short resize, then return sizing to the layout."""

    settled = pyqtSignal()

    def __init__(self, content: QWidget, duration: int = 160):
        super().__init__()
        self.expanded = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.addWidget(content)
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(duration)
        self._motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self.setFixedHeight)
        self._motion.finished.connect(self._settle)

    def set_expanded(self, expanded: bool, *, animate: bool, full_height: int | None = None) -> None:
        if self.expanded == expanded:
            return
        self.expanded = expanded
        self._motion.stop()
        parent = self.parentWidget()
        if not animate or parent is None or not can_animate(parent):
            self._settle()
            return
        start = 0 if self.isHidden() else self.height()
        if full_height is None:
            layout = self.layout()
            width = parent.layout().contentsRect().width() if parent.layout() else parent.width()
            full_height = layout.heightForWidth(width) if layout.hasHeightForWidth() else layout.sizeHint().height()
        end = full_height if expanded else 0
        if start == end:
            self._settle()
            return
        self._motion.setStartValue(start)
        self._motion.setEndValue(end)
        self.setFixedHeight(start)
        self.show()
        self._motion.start()

    def _settle(self) -> None:
        self._motion.stop()
        self.setVisible(self.expanded)
        self.setMinimumHeight(0)
        self.setMaximumHeight(QWIDGETSIZE_MAX)
        self.settled.emit()

    def hideEvent(self, event) -> None:
        if self._motion.state() == QAbstractAnimation.State.Running:
            self._settle()
        super().hideEvent(event)


class FeedbackMotion(QVariantAnimation):
    """A reversible 0..1 transition that repaints only its owner."""

    def __init__(self, owner: QWidget, duration: int):
        super().__init__(owner)
        self.setDuration(duration)
        self.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.setStartValue(0.0)
        self.setEndValue(1.0)
        self.valueChanged.connect(self._repaint)

    def _repaint(self, _value) -> None:
        self.parent().update()

    def set_active(self, active: bool, *, animate: bool = True) -> None:
        target = self.duration() if active else 0
        if self.currentTime() == target or not animate or not can_animate(self.parent()):
            self.stop()
            self.setCurrentTime(target)
            return
        self.setDirection(
            QAbstractAnimation.Direction.Forward if active else QAbstractAnimation.Direction.Backward
        )
        if self.state() != QAbstractAnimation.State.Running:
            self.start()


class HoverMotion:
    """Mixin for small controls. Allocate only on first hover, reverse in place."""

    _hover_animation: FeedbackMotion | None = None
    _hover_duration = 110

    def _set_hover(self, active: bool) -> None:
        if self._hover_animation is None:
            if not active:
                return
            self._hover_animation = FeedbackMotion(self, self._hover_duration)
        self._hover_animation.set_active(active)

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
            self._hover_animation.set_active(False, animate=False)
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
    _drop_animation: FeedbackMotion | None = None

    def _set_drop_active(self, active: bool) -> None:
        if self._drop_animation is None:
            if not active:
                return
            self._drop_animation = FeedbackMotion(self, 150)
        self._drop_animation.set_active(active)

    def hideEvent(self, event) -> None:
        if self._drop_animation is not None:
            self._drop_animation.set_active(False, animate=False)
        super().hideEvent(event)

    def _highlight_color(self) -> str | None:
        from krok_helper.theme_workbench import palette

        return palette().accent_primary

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        drag = self._drop_animation.currentValue() if self._drop_animation is not None else 0.0
        amount = self.hover_progress() * (1 - drag)
        if not (amount or drag):
            return
        color = self._highlight_color()
        if not color:
            return
        inset = 0.75 + 0.5 * drag
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        tint = QColor(color)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            tint.setAlpha(round(185 * amount + 245 * drag))
            painter.setPen(QPen(tint, 1.25 + drag))
            tint.setAlpha(round(16 * amount + 30 * drag))
            painter.setBrush(tint)
            radius = self._hover_radius - inset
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
