"""视频画面和摆在上面的可视化元件：拖动移动，拖角改大小。"""
from __future__ import annotations

from dataclasses import dataclass
from math import cos, radians, sin
from typing import Any

from PyQt6.QtCore import QPointF, QRectF, QSizeF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QSizePolicy

from krok_helper.qt_cursor import move_cursor

from ....domain.visualizer_elements import (
    ELEMENT_COVER, ELEMENT_SPECTRUM, PLAYER_COVERS, ImageElement, number_range,
)
from ..controls.media_samples import MotionSample
from ..layout_preview import BackgroundStill
from ..text import bind, t
from ..titles import placement
from ..titles.canvas import SNAP, TitlePicture
from .clips import LOOP_MS, LOOP_START_MS, cover_period, loop_time, shadow_margin

_CORNERS = (-1, -1), (1, -1), (1, 1), (-1, 1)
_GRIP = 11


@dataclass(frozen=True)
class Frame:
    """元件的外框，单位是成片像素。"""

    center: QPointF
    width: float
    height: float
    angle: float = 0.0

    @staticmethod
    def of(part: Any, size) -> "Frame":
        return Frame(QPointF(part.x * size[0], part.y * size[1]), part.width * size[0], part.height * size[1],
                     float(getattr(part, "rotation", 0.0)))

    def turned(self, x: float, y: float) -> QPointF:
        angle = radians(self.angle)
        return QPointF(x * cos(angle) - y * sin(angle), x * sin(angle) + y * cos(angle))

    def corner(self, across: int, down: int) -> QPointF:
        return self.center + self.turned(across * self.width / 2, down * self.height / 2)

    def local(self, point: QPointF) -> QPointF:
        angle, away = radians(self.angle), point - self.center
        return QPointF(away.x() * cos(angle) + away.y() * sin(angle), -away.x() * sin(angle) + away.y() * cos(angle))

    def contains(self, point: QPointF, margin: float) -> bool:
        at = self.local(point)
        return abs(at.x()) <= self.width / 2 + margin and abs(at.y()) <= self.height / 2 + margin

    def bounds(self) -> QRectF:
        return QPolygonF([self.corner(*corner) for corner in _CORNERS]).boundingRect()


@dataclass(frozen=True)
class Picture:
    """画好的一个元件，以及画它时的位置和大小。"""

    loop: Any
    frame: Frame

    def opaque_at(self, point: QPointF, current: Frame, output_width: int) -> bool:
        """Undo the placement in _paint_picture so holes in a PNG can be clicked through."""
        local = current.local(point)
        drawn = self.frame
        sample = drawn.center + drawn.turned(local.x() * drawn.width / current.width,
                                              local.y() * drawn.height / current.height)
        ratio = self.loop.pixel_size[0] / output_width
        x = sample.x() * ratio - self.loop.origin[0]
        y = sample.y() * ratio - self.loop.origin[1]
        image = self.loop.images[0]
        return (0 <= x < image.width() and 0 <= y < image.height()
                and image.pixelColor(int(x), int(y)).alpha() > 0)


def keeps_shape(part: Any) -> bool:
    """改大小时长宽比不变：圆环、拱形和封面压扁后只会变小，不会变形。"""
    return getattr(part, "lock_aspect", False) or getattr(part, "layout", "line") != "line" or hasattr(part, "spin")


class ElementCanvas(TitlePicture):
    picked = pyqtSignal(str)
    changed = pyqtSignal(str, object, bool)  # element, new placement, end of the gesture
    opened = pyqtSignal(str)  # double click

    def __init__(self, size=(1920, 1080), parent=None):
        super().__init__(size, parent)
        bind(self.setAccessibleName, "音频可视化画面")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumHeight(60)
        self.current = ELEMENT_SPECTRUM
        self.parts: dict[str, Any] = {}
        self.pictures: dict[str, Picture] = {}
        self.time_ms = 0.0
        self.motion = MotionSample(self)
        self._gif = BackgroundStill(self)
        self._gif.ready.connect(self._refresh_gif)
        self._gif_path = None
        self._gif_key = None
        self._draft: dict[str, float] | None = None
        self._hover = ""
        self._scaled: tuple[tuple, QPixmap] | None = None

    # ------------------------------------------------------------------ data

    def set_output(self, size) -> None:
        if tuple(size) != tuple(self.output):
            self.output = tuple(size)
            self.pictures = {}
            self.update()

    def show_elements(self, current: str, elements) -> None:
        if current != self.current:
            self.cancel_drag()
        self.current = current
        self.parts = {name: elements.part(name) for name in elements.order}
        self.update()

    def set_picture(self, name: str, picture: Picture | None) -> None:
        if picture is None:
            self.pictures.pop(name, None)
        else:
            self.pictures[name] = picture
        self.update()

    def set_time(self, time_ms: float) -> None:
        self.time_ms = time_ms
        if self._gif_path:
            self._refresh_gif()
        if self.motion.ready and len(self.motion.loop.images) > 1:
            self.update()
            return
        frame = self.frame(ELEMENT_SPECTRUM) if self._on(ELEMENT_SPECTRUM) else None
        if frame is not None:
            area = self._to_screen(frame.bounds())
            grown = max(area.height(), area.width()) * .3 + 24  # Glow reaches past the frame.
            self.update(area.adjusted(-grown, -grown, grown, grown).toAlignedRect())
        cover = self.pictures.get(ELEMENT_COVER)
        if cover is not None and len(cover.loop.images) > 1 and self._on(ELEMENT_COVER):
            area = self._to_screen(self.frame(ELEMENT_COVER).bounds())
            pad = 2 + shadow_margin(self.parts[ELEMENT_COVER], area.height())
            self.update(area.adjusted(-pad, -pad, pad, pad).toAlignedRect())

    def _on(self, name: str) -> bool:
        return name in self.parts and self.parts[name].enabled

    def frame(self, name: str) -> Frame | None:
        part = self.parts.get(name)
        if part is None:
            return None
        frame = Frame.of(part, self.output)
        if self._draft is not None and name == self.current:
            draft = self._draft
            frame = Frame(QPointF(draft["x"] * self.output[0], draft["y"] * self.output[1]),
                          draft["width"] * self.output[0], draft["height"] * self.output[1], frame.angle)
        return frame

    # ------------------------------------------------------------------ painting

    def set_media(self, source, playhead):
        self.motion.set_source(source, self.output)
        path = source.path if source and (source.is_gif or source.has_image_animation) else None
        if path != self._gif_path:
            self._gif.stop()
            self._gif_key = None
            self._gif_path = path
        if path:
            self._gif.set_source(source)
            self._gif_start = max(0, playhead) - LOOP_START_MS
            self._refresh_gif()

    def _refresh_gif(self):
        if self._gif_path and self.isVisible():
            shown = self._gif.at(max(0, self._gif_start + self.time_ms), self.output, playing=True)
            if shown is None:
                return
            image = shown[1]
            key = image.cacheKey() if image is not None else None
            if self._gif_key != key:
                self._gif_key = key
                self.set_background(*shown)

    def set_background(self, color, image=None, cover=False) -> None:
        self._scaled = None
        super().set_background(color, image, cover)

    def paintEvent(self, event):  # noqa: N802
        """The background is scaled once, not for every frame of the spectrum."""
        image = self.image
        rect, _ = self.screen()
        if image is not None and not image.isNull():
            ratio = self.devicePixelRatioF()
            key = rect.width(), rect.height(), ratio, self.cover
            if self._scaled is None or self._scaled[0] != key:
                mode = (Qt.AspectRatioMode.KeepAspectRatioByExpanding if self.cover
                        else Qt.AspectRatioMode.KeepAspectRatio)
                target = QSizeF(image.size()).scaled(rect.size(), mode)
                shown = QPixmap.fromImage(image.scaled(
                    (target * ratio).toSize(), Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
                shown.setDevicePixelRatio(ratio)
                self._scaled = key, shown
        super().paintEvent(event)

    def _paint_background(self, painter, rect) -> None:
        if self._scaled is not None:
            pixmap = self._scaled[1]
            target = QRectF(QPointF(), pixmap.deviceIndependentSize())
            target.moveCenter(rect.center())
            painter.drawPixmap(target.topLeft(), pixmap)
        self.motion.paint(painter, rect, self.time_ms % self.motion.PERIOD)

    def _paint_titles(self, painter):
        rect, scale = self.screen()
        for name in reversed(self.parts):
            shown = self._on(name)
            if not shown and name != self.current:
                continue
            painter.setOpacity(1 if shown else .35)
            picture = self.pictures.get(name)
            if picture is not None:
                period = cover_period(self.parts[name]) if name == ELEMENT_COVER else LOOP_MS
                self._paint_picture(painter, rect, scale, picture, self.frame(name), period)
            elif name == ELEMENT_COVER and self.parts[name].shape not in PLAYER_COVERS:
                self._paint_missing_cover(painter, rect, scale)
        painter.setOpacity(1)

    def _paint_picture(self, painter, rect, scale, picture, frame, period) -> None:
        loop, drawn = picture.loop, picture.frame
        pixel = self.output[0] / max(loop.pixel_size[0], 1)
        image = loop.frame_at(loop_time(self.time_ms - LOOP_START_MS, period))
        area = QRectF(loop.origin[0] * pixel, loop.origin[1] * pixel, image.width() * pixel, image.height() * pixel)
        painter.save()
        painter.translate(rect.topLeft())
        painter.scale(scale, scale)
        painter.translate(frame.center)
        painter.rotate(frame.angle)
        # Until it is drawn again, the old picture is stretched to the new size.
        painter.scale(frame.width / max(drawn.width, 1e-6), frame.height / max(drawn.height, 1e-6))
        painter.rotate(-drawn.angle)
        painter.translate(-drawn.center)
        painter.drawImage(area, image)
        painter.restore()

    def _paint_missing_cover(self, painter, rect, scale) -> None:
        frame = self.frame(ELEMENT_COVER)
        side = min(frame.width, frame.height) * scale
        box = QRectF(0, 0, side, side)
        box.moveCenter(rect.topLeft() + frame.center * scale)
        part = self.parts[ELEMENT_COVER]
        radius = side / 2 if part.shape == "circle" else side * .09 if part.shape == "rounded" else 0
        painter.setPen(QPen(QColor(255, 255, 255, 170), 1, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(20, 24, 34, 120))
        painter.drawRoundedRect(box, radius, radius)
        painter.setPen(QColor("white"))
        painter.setFont(self._font(11))
        painter.drawText(box.adjusted(6, 6, -6, -6),
                         int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), t("还没有封面图片"))

    def _outline(self, frame: Frame) -> QPolygonF:
        rect, scale = self.screen()
        return QPolygonF([rect.topLeft() + frame.corner(*corner) * scale for corner in _CORNERS])

    def _paint_frame(self, painter, p):
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._hover and self._hover != self.current and self._on(self._hover) and self._drag is None:
            painter.setPen(QPen(QColor(255, 255, 255, 190), 1, Qt.PenStyle.DashLine))
            painter.drawPolygon(self._outline(self.frame(self._hover)))
        frame = self.frame(self.current)
        if frame is None or not self._on(self.current):
            return
        color = QColor(p.accent_primary)
        outline = self._outline(frame)
        for pen in (QPen(QColor(0, 0, 0, 120), 3), QPen(color, 1.4)):
            painter.setPen(pen)
            painter.drawPolygon(outline)
        painter.setBrush(QColor("white"))
        for index in range(4):
            painter.drawEllipse(outline.at(index), 4.5, 4.5)
        if self._drag is not None and self._draft is not None:
            text = (t("宽 {width} px · 高 {height} px", width=round(frame.width), height=round(frame.height))
                    if self._drag[0] != "move" else
                    t("左右 {x} px · 上下 {y} px", x=round(frame.center.x()), y=round(frame.center.y())))
        else:
            return
        self._paint_label(painter, outline.boundingRect(), text)

    # ------------------------------------------------------------------ mouse

    def _to_output(self, point: QPointF) -> QPointF:
        rect, scale = self.screen()
        return (point - rect.topLeft()) / scale

    def _hit(self, point: QPointF):
        """A corner of the chosen element, or the name of the element there."""
        scale = self.screen()[1]
        at = self._to_output(point)
        if self._on(self.current):
            frame = self.frame(self.current)
            for corner in _CORNERS:
                away = (frame.corner(*corner) - at) * scale
                if abs(away.x()) <= _GRIP and abs(away.y()) <= _GRIP:
                    return corner
        for name in self.parts:
            if not self._on(name):
                continue
            frame = self.frame(name)
            if not frame.contains(at, 5 / scale):
                continue
            picture = self.pictures.get(name)
            if isinstance(self.parts[name], ImageElement) and picture and not picture.opaque_at(at, frame, self.output[0]):
                continue
            return name
        return None

    def _cursor_for(self, hit) -> Qt.CursorShape:
        if hit is None:
            return Qt.CursorShape.ArrowCursor
        if isinstance(hit, str):
            return move_cursor()
        frame = self.frame(self.current)
        away = frame.corner(*hit) - frame.center
        return Qt.CursorShape.SizeFDiagCursor if (away.x() > 0) == (away.y() > 0) else Qt.CursorShape.SizeBDiagCursor

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit(event.position())
        if hit is None:
            return
        if isinstance(hit, str) and hit != self.current:
            self.picked.emit(hit)
            if hit != self.current:
                return
        self._drag = "move" if isinstance(hit, str) else hit, event.position(), self.frame(self.current)
        self._draft = None
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag is None:
            hit = self._hit(event.position())
            self.setCursor(self._cursor_for(hit))
            hover = hit if isinstance(hit, str) else ""
            if hover != self._hover:
                self._hover = hover
                self.update()
            return
        kind, start, frame = self._drag
        delta = event.position() - start
        if self._draft is None and delta.manhattanLength() < 3:
            return
        if kind == "move":
            self._move(delta, frame, event.modifiers())
        else:
            self._resize(kind, delta, frame, event.modifiers())
        self.changed.emit(self.current, dict(self._draft), False)
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self._hover = ""
        self.update()
        super().leaveEvent(event)

    def _set_draft(self, center: QPointF, width: float, height: float) -> None:
        kind = type(self.parts[self.current])
        values = dict(x=center.x() / self.output[0], y=center.y() / self.output[1],
                      width=width / self.output[0], height=height / self.output[1])
        for name, value in values.items():
            low, high = number_range(kind, name)
            values[name] = min(max(value, low), high)
        self._draft = values

    def _move(self, delta, frame, modifiers) -> None:
        box = frame.bounds()
        dx, dy = self._limited(delta, box, modifiers)
        self._guides = (None, None)
        if not modifiers & Qt.KeyboardModifier.AltModifier:
            others = [self.frame(name).bounds() for name in self.parts if name != self.current and self._on(name)]
            dx, dy, *guides = snap(box, dx, dy, self.output, others, SNAP / self.screen()[1])
            self._guides = tuple(guides)
        self._set_draft(frame.center + QPointF(round(dx), round(dy)), frame.width, frame.height)

    def _resize(self, corner, delta, frame, modifiers) -> None:
        """The opposite corner stays where it is."""
        across, down = corner
        fixed = frame.corner(-across, -down)
        pulled = Frame(fixed, 0, 0, frame.angle).local(frame.corner(across, down) + delta / self.screen()[1])
        width, height = pulled.x() * across, pulled.y() * down
        part = self.parts[self.current]
        if keeps_shape(part) or modifiers & Qt.KeyboardModifier.ShiftModifier:
            diagonal = frame.width ** 2 + frame.height ** 2
            factor = (width * frame.width + height * frame.height) / max(diagonal, 1e-6)
            limits = [[value * side / own for value in number_range(type(part), name)] for name, side, own in (
                ("width", self.output[0], frame.width), ("height", self.output[1], frame.height))]
            factor = min(max(factor, limits[0][0], limits[1][0]), limits[0][1], limits[1][1])
            width, height = frame.width * factor, frame.height * factor
        else:
            width, height = (min(max(value, number_range(type(part), name)[0] * side), number_range(type(part), name)[1] * side)
                             for value, name, side in ((width, "width", self.output[0]), (height, "height", self.output[1])))
        self._set_draft(fixed + frame.turned(across * width / 2, down * height / 2), width, height)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag is None or event.button() != Qt.MouseButton.LeftButton:
            return
        draft = self._draft
        self._drag = self._draft = None
        self._guides = (None, None)
        if draft is not None:
            self.changed.emit(self.current, draft, True)
        self.update()

    def cancel_drag(self):
        if self._drag is None:
            return
        moved, self._drag, self._draft = self._draft is not None, None, None
        self._guides = (None, None)
        if moved:
            part = self.parts[self.current]
            self.changed.emit(self.current, {name: getattr(part, name) for name in ("x", "y", "width", "height")}, False)
        self.update()

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        hit = self._hit(event.position())
        if isinstance(hit, str):
            self.cancel_drag()
            self.opened.emit(hit)

    def keyPressEvent(self, event):  # noqa: N802
        key = Qt.Key
        steps = {key.Key_Left: (-1, 0), key.Key_Right: (1, 0), key.Key_Up: (0, -1), key.Key_Down: (0, 1)}
        if event.key() == key.Key_Escape and self._drag is not None:
            self.cancel_drag()
        elif event.key() in steps and self._on(self.current) and self._drag is None:
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            frame = self.frame(self.current)
            across, down = steps[event.key()]
            self._set_draft(frame.center + QPointF(across * step, down * step), frame.width, frame.height)
            draft, self._draft = self._draft, None
            self.changed.emit(self.current, draft, True)
        else:
            super().keyPressEvent(event)


def snap(box: QRectF, dx: float, dy: float, size, others, threshold: float):
    """Pull a drag onto the middle, the margins and the middles and edges of the other elements."""
    width, height = size
    margin = placement.safe_margin(height)
    moved = box.translated(dx, dy)
    x = [(width / 2 - moved.center().x(), width / 2), (margin - moved.left(), margin),
         (width - margin - moved.right(), width - margin)]
    y = [(height / 2 - moved.center().y(), height / 2), (margin - moved.top(), margin),
         (height - margin - moved.bottom(), height - margin)]
    for other in others:
        x += [(b - a, b) for a, b in zip((moved.left(), moved.center().x(), moved.right()),
                                         (other.left(), other.center().x(), other.right()))]
        y += [(b - a, b) for a, b in zip((moved.top(), moved.center().y(), moved.bottom()),
                                         (other.top(), other.center().y(), other.bottom()))]
    result = []
    for move, options in ((dx, x), (dy, y)):
        correction, guide = min(options, key=lambda pair: abs(pair[0]))
        result.append((move + correction, guide) if abs(correction) <= threshold else (move, None))
    return result[0][0], result[1][0], result[0][1], result[1][1]


__all__ = ["ElementCanvas", "Frame", "Picture", "keeps_shape", "snap"]
