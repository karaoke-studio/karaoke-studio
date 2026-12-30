"""Interactive comparison canvas for the role page. All lettering comes from Skia."""

from __future__ import annotations

from dataclasses import replace
from math import hypot

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, QSizeF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QMenu, QPushButton, QWidget

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.widgets.trackpad import pinch_factor

from ..controls.font_preview import _resolve_font_preview_families
from ..text import bind, t
from .sample import (
    AFTER,
    BEFORE,
    PHASES,
    SAMPLES,
    RoleSample,
    font_pixels,
)
from .targets import LAYER_NAMES

SCRIPTS = ("japanese", "latin")
SIZE_FIELDS = {
    ("main", "japanese"): "font_size_px",
    ("main", "latin"): "latin_font_size_px",
    ("ruby", "japanese"): "ruby_font_size_px",
    ("ruby", "latin"): "ruby_latin_font_size_px",
}


def size_field(style, subject, script):
    field = SIZE_FIELDS[subject, script]
    if subject == "ruby" and getattr(style, field[:-2] + "pct"):
        return field[:-2] + "pct"
    return field


class RoleCanvas(QWidget):
    picked = pyqtSignal(int, str, str)
    colorSubjectPicked = pyqtSignal(int, str)
    pointing = pyqtSignal(object)
    editFont = pyqtSignal()
    openSample = pyqtSignal()
    resized = pyqtSignal(str, int)
    zoomChanged = pyqtSignal(int)

    def __init__(self, parent, swap_button):
        super().__init__(parent)
        self.swap_button = swap_button
        header = QHBoxLayout(self)
        inset = swap_button.width() // 2
        header.setContentsMargins(inset, 6, inset, 0)
        header.setSpacing(0)
        self.phase_buttons = []
        for col, label in enumerate(("走字后", "走字前")):
            if col:
                header.addWidget(swap_button, 0, Qt.AlignmentFlag.AlignTop)
            button = QPushButton(self)
            bind(button.setText, label)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setChecked(col == 0)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(23)
            button.clicked.connect(lambda _, index=col: self.colorSubjectPicked.emit(index, self.subject))
            self.phase_buttons.append(button)
            header.addWidget(button, 1, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        themed(self, self._phase_style)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(250)
        bind(self.setAccessibleName, "角色样字")
        bind(self.setAccessibleDescription, "配色时左右键切换走字前后，上下键选择注音或主文字。右键或按回车打开独立预览。")
        self.menu = QMenu(self)
        self.open_action = self.menu.addAction("")
        bind(self.open_action.setText, "打开独立预览")
        self.open_action.triggered.connect(lambda: self.openSample.emit())
        self._right_press = None
        self.samples = {script: RoleSample(self, self.update) for script in SCRIPTS}
        self.texts = dict(SAMPLES)
        self.role_style = Style()
        self.fonts = False
        self.script, self.subject, self.phase = "japanese", "main", "after"
        self.layer = "text"
        self._last_callout = None
        self._background_override = None
        self.follow_background = self.menu.addAction("")
        bind(self.follow_background.setText, "样字背景跟随主题")
        self.follow_background.setCheckable(True)
        self.follow_background.setChecked(True)
        self.follow_background.triggered.connect(self._follow_theme)
        self.zoom = 1.0
        self.pan = QPointF()
        self._panning = None
        self.hover = None
        self.affected = ()
        self._drag = None
        self._fixed_scale = None
        self._preview_style = None
        self._timer = QTimer(self, singleShot=True, interval=28)
        self._timer.timeout.connect(self._request)
        self._play = QTimer(self, interval=50)
        self._play.timeout.connect(self._advance)
        self._time = 1000
        self._identity = None

    @staticmethod
    def _phase_style():
        pal = palette()
        return f"""
            QMenu {{
                background: {pal.card_bg}; color: {pal.text_primary};
                border: 1px solid {pal.input_border}; padding: 4px;
            }}
            QMenu::item {{ padding: 6px 14px 6px 28px; border-radius: 4px; }}
            QMenu::item:selected {{ background: {pal.preview_selection_bg}; color: {pal.preview_selection_text}; }}
            QPushButton {{
                background: {pal.card_bg}; color: {pal.text_secondary};
                border: 1px solid {pal.input_border}; border-radius: 11px; padding: 0 10px;
            }}
            QPushButton:hover, QPushButton:focus {{ border-color: {pal.accent_primary}; }}
            QPushButton:checked {{
                background: {pal.accent_primary}; color: {pal.on_accent};
                font-weight: 600; border-color: {pal.accent_primary};
            }}
        """

    @property
    def background(self):
        if self._background_override is None:
            return 0 if palette().is_dark else 1
        return self._background_override

    def _follow_theme(self, enabled):
        self._background_override = None if enabled else self.background
        self.update()

    def cycle_background(self):
        self._background_override = (self.background + 1) % 3
        self.follow_background.setChecked(False)
        self.update()

    @property
    def column(self):
        return SCRIPTS.index(self.script) if self.fonts else int(self.phase == "before")

    def sample(self, column):
        return self.samples[SCRIPTS[column] if self.fonts else self.script]

    def _phase(self, column):
        return PHASES[self.phase] if self.fonts else (AFTER, BEFORE)[column]

    def set_target(self, style, key, fonts, script, subject, phase, layer):
        identity = (key, fonts, script if not fonts else None)
        if identity != self._identity:
            self._identity = identity
            self.fit()
            self.point(None)
        if self.role_style != style or (self.script, self.subject) != (script, subject):
            self.cancel()
        self.role_style = style
        self.fonts, self.script, self.subject, self.phase = fonts, script, subject, phase
        self.layer = layer
        self.swap_button.setVisible(not fonts)
        for button in self.phase_buttons:
            button.setVisible(not fonts)
        self.phase_buttons[int(phase == "before")].setChecked(True)
        self.update()
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event):
        self.cancel()
        self._play.stop()
        self._timer.stop()
        super().hideEvent(event)

    def _request(self):
        style = _resolve_font_preview_families(
            replace(
                self._preview_style or self.role_style,
                custom_style_schemes={},
                singer_style_overrides={},
            )
        )
        for script in SCRIPTS if self.fonts else (self.script,):
            self.samples[script].request(
                style, script, self.texts[script], fonts=self.fonts, wipe=self._play.isActive()
            )

    def play(self, on):
        self._time = 1000
        self._play.start() if on else self._play.stop()
        self.point(None)
        self._request()
        self.update()

    def _advance(self):
        if self.sample(0).picture.ready:
            self._time = self._time + 50 if self._time < 2000 else 1000
            self.update()

    def keep_scale_for_resize(self, style):
        if self._fixed_scale is not None or not self.sample(0).display:
            return
        if any(font_pixels(self.role_style, *slot) != font_pixels(style, *slot) for slot in SIZE_FIELDS):
            self._fixed_scale = self._scale() / self.zoom

    def fit(self):
        self._fixed_scale = None
        self.zoom = 1.0
        self.pan = QPointF()
        self.zoomChanged.emit(100)
        self.update()

    def zoom_by(self, factor, at=None):
        old = self.zoom
        self.zoom = max(0.3, min(4.0, old * factor))
        if at is not None:
            # Both samples share the pan, so the other one moves alike in its half.
            delta = at - self.area(int(at.x() >= self.width() / 2)).center()
            self.pan = delta - (delta - self.pan) * (self.zoom / old)
        self.zoomChanged.emit(round(self.zoom * 100))
        self.update()

    def event(self, event):
        factor = pinch_factor(event)
        if factor is None:
            return super().event(event)
        self.zoom_by(factor, self.mapFromGlobal(event.globalPosition()))
        event.accept()
        return True

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_by(1.15 ** (event.angleDelta().y() / 120))
            event.accept()
        else:
            event.ignore()

    def area(self, column):
        width = self.width() / 2
        return QRectF(width * column + 3, 1, width - 6, self.height() - 2)

    def _scale(self):
        if self._fixed_scale is not None:
            return self._fixed_scale * self.zoom
        scales = []
        for col in range(2):
            sample = self.sample(col)
            if sample.display:
                image = sample.display.images[0]
                scales.extend(
                    (
                        (self.area(col).width() - 30) * sample.scale / image.width(),
                        (self.height() - 62) * sample.scale / image.height(),
                    )
                )
        return max(0.001, min(scales, default=1.0)) * self.zoom

    def target(self, column):
        sample = self.sample(column)
        if not sample.display:
            return QRectF()
        image = sample.display.images[0]
        scale = self._scale() / sample.scale
        rect = QRectF(0, 0, scale * image.width(), scale * image.height())
        rect.moveCenter(self.area(column).center() + self.pan)
        return rect

    def mapped(self, column, bounds):
        target = self.target(column)
        scale = self._scale() / self.sample(column).scale
        return QRectF(
            target.x() + bounds.x() * scale,
            target.y() + bounds.y() * scale,
            bounds.width() * scale,
            bounds.height() * scale,
        )

    def box(self, col, subject):
        sample = self.sample(col)
        if subject not in sample.boxes:
            return QRectF()
        rect = self.mapped(col, sample.boxes[subject])
        # Keep the facing edges in the gap, even when zoomed out. Never
        # shrink the glyphs themselves if the style deliberately overlaps.
        top = bottom = 3.0
        if "main" in sample.boxes and "ruby" in sample.boxes:
            gap = sample.boxes["main"].top() - sample.boxes["ruby"].bottom()
            padding = min(3.0, max(0.0, (gap * self._scale() / sample.scale - 2.0) / 2))
            if subject == "ruby":
                bottom = padding
            else:
                top = padding
        return rect.adjusted(-3, -top, 3, bottom)

    def handles(self):
        box = self.box(self.column, self.subject)
        if box.isEmpty() or not self.fonts or (self._preview_style is not None and not self._drag):
            return {}
        handles = {"size": box.bottomRight()}
        if self.script == "latin":
            handles.update(
                left=QPointF(box.left(), box.center().y()), right=QPointF(box.right(), box.center().y())
            )
        return handles

    def _handle(self, pos):
        for key, pt in self.handles().items():
            if (pt - pos).manhattanLength() < 13:
                return key
        return None

    def hit(self, pos):
        col = int(pos.x() >= self.width() / 2)
        sample = self.sample(col)
        if self._play.isActive() or not sample.display or sample.picture.loading:
            return None
        relative = (pos - self.target(col).topLeft()) * (sample.scale / self._scale())
        candidates = sample.candidates(
            self._phase(col), relative.x(), relative.y(), 3.5 * sample.scale / self._scale()
        )
        if candidates:
            subject, layer = candidates[0]
            return col, subject, layer, tuple(k for s, k in candidates if s == subject)
        for subject in ("ruby", "main"):
            if self.box(col, subject).contains(pos):
                return col, subject, "text", ("text",)
        return None

    def point(self, target):
        if self.hover != target:
            self.hover = target
            self.pointing.emit(target)
            self.update()

    def _press_handle(self, handle, pos):
        field = size_field(self.role_style, self.subject, self.script)
        value = getattr(self.role_style, field) or font_pixels(
            self.role_style, self.subject, self.script
        )
        if handle != "size":
            field = ("ruby_" if self.subject == "ruby" else "") + "latin_font_stretch_pct"
            value = getattr(self.role_style, field) or self.role_style.latin_font_stretch_pct or 100
        self._fixed_scale = self._scale() / self.zoom
        self._drag = (handle, field, value, pos, self.box(self.column, self.subject))
        self.setFocus()

    def preview_value(self, field, value):
        if self._fixed_scale is None:
            self._fixed_scale = self._scale() / self.zoom
        self.preview_style(**{field: value})

    def preview_style(self, **changes):
        """Show unsaved changes on the sample until the project catches up or cancel()."""
        self._preview_style = replace(self.role_style, **changes)
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def cancel(self):
        self._drag = self._panning = None
        if self._preview_style is not None:
            self._preview_style = None
            self._timer.start()
            self.update()

    def mousePressEvent(self, event):
        pos = event.position()
        self._right_press = pos if event.button() == Qt.MouseButton.RightButton else None
        if event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._panning = pos - self.pan
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        handle = self._handle(pos)
        if handle:
            self._press_handle(handle, pos)
        elif hit := self.hit(pos):
            self.picked.emit(*hit[:3])
            self.point(hit)

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._panning is not None:
            if self._right_press is not None:
                if (pos - self._right_press).manhattanLength() < QApplication.startDragDistance():
                    return
                self._right_press = None
            self.pan = pos - self._panning
            self.update()
            return
        if self._drag:
            handle, field, original, start, box = self._drag
            delta = pos - start
            if handle == "size":
                change = (delta.x() * box.width() + delta.y() * box.height()) / max(
                    1.0, hypot(box.width(), box.height()) ** 2
                )
                lo = (
                    1
                    if field.endswith("pct") or self.script == "latin"
                    else (8 if self.subject == "ruby" else 12)
                )
                hi = 400 if field.endswith("pct") else 4096
            else:
                change = delta.x() * (-1 if handle == "left" else 1) / max(1.0, box.width())
                lo, hi = 50, 200
            step = 5 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.preview_value(field, max(lo, min(hi, step * round(original * (1 + change) / step))))
            return
        handle = self._handle(pos)
        self.point(None if handle else self.hit(pos))
        cursor = Qt.CursorShape
        self.setCursor(
            cursor.SizeFDiagCursor
            if handle == "size"
            else cursor.SizeHorCursor
            if handle
            else cursor.PointingHandCursor
            if self.hover
            else cursor.ArrowCursor
        )

    def mouseReleaseEvent(self, event):
        if (
            self._panning is not None
            and self._right_press is not None
            and event.button() == Qt.MouseButton.RightButton
            and (event.position() - self._right_press).manhattanLength() < QApplication.startDragDistance()
        ):
            self.menu.popup(event.globalPosition().toPoint())
        self._right_press = None
        self._panning = None
        if self._drag and event.button() == Qt.MouseButton.LeftButton:
            _, field, original, _, _ = self._drag
            self._drag = None
            if self._preview_style is not None:
                value = getattr(self._preview_style, field)
                self.cancel()
                if value != original:
                    self.resized.emit(field, value)

    def keyPressEvent(self, event):
        key = event.key()
        if not self.fonts and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.point(None)
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                self.colorSubjectPicked.emit(int(key == Qt.Key.Key_Right), self.subject)
            else:
                self.colorSubjectPicked.emit(self.column, "ruby" if key == Qt.Key.Key_Up else "main")
        elif key == Qt.Key.Key_Escape:
            self.cancel()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.openSample.emit()
        elif key == Qt.Key.Key_Menu:
            self.menu.popup(self.mapToGlobal(self.rect().center()))
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.fonts and self.hit(event.position()) and not self._handle(event.position()):
            self.editFont.emit()

    def leaveEvent(self, event):
        if not self._drag:
            self.point(None)
        super().leaveEvent(event)

    def _callout_target(self):
        """The pointed layer, or the one being edited while the pointer is elsewhere."""
        if self.fonts or self._play.isActive():
            return None
        return self.hover[:3] if self.hover else (self.column, self.subject, self.layer)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for col in range(2):
            p.save()
            self._paint_column(p, col)
            p.restore()
        p.end()

    def _callout(self, col, subject, mask, size):
        """Label rectangle in a card corner and a nearby point where its dot fits the paint."""
        area = self.area(col)
        label = QRectF(QPointF(), size)
        label.moveBottomRight(area.bottomRight() - QPointF(8, 8))
        if subject == "ruby":
            label.moveTop(area.top() + 34)  # Below the phase button, level with the reading.
        target = self.target(col).topLeft()
        points = mask.anchors * (self._scale() / self.sample(col).scale) + (target.x(), target.y(), 0)

        def within(rect):
            x, y = points[:, 0], points[:, 1]
            return (x > rect.left()) & (x < rect.right()) & (y > rect.top()) & (y < rect.bottom())

        points = points[within(area.adjusted(6, 6, -6, -6)) & ~within(label.adjusted(-6, -6, 6, 6))]
        if not len(points):
            return label, None
        center = label.center()
        distance = np.hypot(points[:, 0] - center.x(), points[:, 1] - center.y())
        # Accept a slightly longer line for a wider spot, up to the dot's radius.
        best = (distance - 12 * np.minimum(points[:, 2], 3.5)).argmin()
        return label, QPointF(points[best, 0], points[best, 1])

    def _paint_callout(self, p, target, light):
        """Name the target layer beside the lettering, leaving its paint untouched."""
        col, subject, layer = target
        sample = self.sample(col)
        mask = sample.masks.get((self._phase(col), subject, layer))
        if not mask and not (sample.busy and self._last_callout and self._last_callout[0] == target):
            return
        ink, halo = QColor("#16191F"), QColor("#FFFFFF")
        if not light:
            ink, halo = halo, ink
        font = p.font()
        font.setPointSizeF(9)
        p.setFont(font)
        text = t(LAYER_NAMES[layer])
        width = p.fontMetrics().horizontalAdvance(text) + 16
        if mask:
            self._last_callout = target, self._callout(col, subject, mask, QSizeF(width, 22))
        # Editing a width measures the layers again. Hold still instead of blinking.
        label, anchor = self._last_callout[1]
        if anchor is not None:
            for color, line, dot in ((halo, 4, 5), (ink, 1.6, 3.5)):
                p.setPen(QPen(color, line, cap=Qt.PenCapStyle.RoundCap))
                p.drawLine(anchor, label.center())
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(anchor, dot, dot)
        p.setPen(QPen(halo, 1.2))
        p.setBrush(ink)
        p.drawRoundedRect(label, 6, 6)
        p.setPen(halo)
        p.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_column(self, p, col):
        area = self.area(col)
        sample = self.sample(col)
        selected = col == self.column
        background = self.background
        accent = QColor(palette().accent_primary)
        border = 1.5 if self.fonts else 2
        p.setPen(QPen(accent if selected else QColor(palette().input_border), border if selected else 1))
        # Keep both samples at their real opacity. Only the card recedes.
        secondary = not self.fonts and not selected and not self._play.isActive()
        bases = ("#292D36", "#E3E6ED", "#2D323B") if secondary else ("#101319", "#F5F6FA", "#353A43")
        p.setBrush(QColor(bases[background]))
        p.drawRoundedRect(area, 9, 9)
        p.setClipRect(area.adjusted(2, 2, -2, -2))
        if background == 2:
            tile = QColor("#383E48" if secondary else "#464D59")
            for i in range(0, int(area.width()), 12):
                for j in range(i % 24, self.height(), 24):
                    p.fillRect(QRectF(area.x() + i, j, 12, 12), tile)
        fg = QColor("#222632" if background == 1 else "#F3F6FA")
        phase = self._phase(col)
        if sample.display:
            img = sample.display.frame_at(self._time if self._play.isActive() else phase)
            p.drawImage(self.target(col), img)
            for subject in ("main", "ruby"):
                box = self.box(col, subject)
                if box.isEmpty():
                    continue
                active = selected and self.subject == subject
                over = self.hover and self.hover[:2] == (col, subject)
                if active or over or (col, subject) in self.affected:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    pen = QPen(accent if active else fg, 1.3)
                    if not self.fonts or not active:
                        pen.setStyle(Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawRoundedRect(box, 4, 4)
            if selected:
                for name, pt in self.handles().items():
                    p.setPen(QPen(QColor("#16191F"), 1.2))
                    p.setBrush(accent if name == "size" else QColor("white"))
                    p.drawEllipse(pt, 5.5, 5.5)
            target = self._callout_target()
            if target and target[0] == col:
                self._paint_callout(p, target, background == 1)
        else:
            p.setPen(fg)
            p.drawText(
                area,
                Qt.AlignmentFlag.AlignCenter,
                t("正在渲染…") if sample.picture.loading else t("样字暂不可用"),
            )
        if self.fonts:
            p.setPen(fg)
            p.drawText(
                QRectF(area.x(), 4, area.width(), 23), Qt.AlignmentFlag.AlignCenter, t(("日文", "英数")[col])
            )
            style = self._preview_style or self.role_style
            main, ruby = (font_pixels(style, s, SCRIPTS[col]) for s in ("main", "ruby"))
            caption = t("主文字 {main}  ·  注音 {ruby} px", main=main, ruby=ruby)
            if self.area(col).width() < 158:
                caption = f"{main} / {ruby} px"
            if self._drag and selected and self._preview_style:
                field = self._drag[1]
                caption = str(getattr(style, field)) + (" %" if field.endswith("pct") else " px")
            font = p.font()
            font.setPointSizeF(8.5)
            p.setFont(font)
            p.drawText(
                QRectF(area.x(), area.bottom() - 25, area.width(), 22),
                Qt.AlignmentFlag.AlignCenter,
                caption,
            )
