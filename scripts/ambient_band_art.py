"""Offline vector artwork for the ambient WebP strips in make_band_presets.

A frame depends only on a periodic phase. Geometry and particle seeds are fixed,
so the loop is independent of subtitle timings, text, and the direction of fill.
"""
from math import cos, pi, sin, tanh, tau
from random import Random

import numpy as np
from PIL import Image
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
    QPolygonF, QRadialGradient,
)

W, H = 960, 156
CLEAR = Qt.PenStyle.NoPen


def color(rgb, alpha=1.0):
    c = QColor(rgb)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def gradient(x, y, u, v, *colors):
    grad = QLinearGradient(x, y, u, v)
    for i, shade in enumerate(colors):
        grad.setColorAt(i / (len(colors) - 1), QColor(shade))
    return QBrush(grad)


def line(p, points, shade, width):
    brush = shade if isinstance(shade, QBrush) else QBrush(QColor(shade))
    p.setPen(QPen(brush, width, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


def dot(p, x, y, r, shade):
    p.setPen(CLEAR)
    p.setBrush(shade)
    p.drawEllipse(QPointF(x, y), r, r)


def light(p, x, y, rx, ry, shade, alpha):
    if rx < .2 or ry < .2 or alpha < .004:
        return
    p.save()
    p.translate(x, y)
    p.scale(rx, ry)
    grad = QRadialGradient(0, 0, 1)
    for at, intensity in ((0, 1), (.38, .53), (1, 0)):
        grad.setColorAt(at, color(shade, alpha * intensity))
    p.fillRect(QRectF(-1, -1, 2, 2), grad)
    p.restore()


def glint(p, x, y, r, shade):
    if r <= .4:
        return
    light(p, x, y, r*2, r*1.5, shade, .52)
    star = QPainterPath(QPointF(x-r, y))
    for sx, sy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
        star.quadTo(x, y, x+sx*r, y+sy*r)
    p.fillPath(star, color('#ffffef'))


def animation(draw, count):
    frames = []
    for i in range(count):
        image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            draw(p, tau * i / (count - 1))
        if draw in (aurora, sun_dust, light_sticks):
            # These soft, full-width textures are decoded in their entirety.
            # Supersample the artwork above, then keep the frame cache small.
            image = image.scaled(W*3//4, H*3//4, transformMode=Qt.TransformationMode.SmoothTransformation)
        rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
        pixels = np.frombuffer(rgba.constBits().asstring(rgba.sizeInBytes()), dtype=np.uint8)
        data = pixels.reshape(image.height(), image.width(), 4).astype(np.uint16)
        feather = np.minimum(np.arange(image.height()), np.arange(image.height())[::-1])
        data[:, :, 3] = np.rint(data[:, :, 3]*np.minimum(1, feather[:, None]/10))
        # Unpremultiplying faint glows produces many nearly invisible RGB
        # variations. Bound the colour error in premultiplied space instead.
        a = data[:, :, 3:]
        step = np.select([a < 30, a < 64, a < 160], [64, 32, 16], default=8)
        data[:, :, :3] = np.minimum(255, (data[:, :, :3] + step//2)//step*step)
        a[:] = (a + 1)//3*3
        frames.append(Image.fromarray(data.astype(np.uint8)))
    return frames


def water_echo(p, phase):
    # Skia puts a static reflection of the glyphs below this waterline.
    y = H * 2 / 3
    rng = Random(138)
    light(p, W/2, y, W/2, 36, '#37baff', .34)
    line(p, [(0, y), (W, y)], gradient(
        0, 0, W, 0, color('#75fffc', 0), '#acffff', '#fffbd5', '#bbefff', color('#95eeff', 0)), 2)
    for i in range(146):
        x = rng.uniform(35, W-35)
        v = rng.random()**2
        t = phase + rng.random()*tau
        xx, yy = x+11*sin(t), y-5+v*43+2*sin(t*2)
        radius = rng.uniform(4, 24)
        a = (.06 + .94*sin(t)**4) * (1-v*.78)
        c = '#a2ecff' if i % 4 else '#ffeecc'
        line(p, [(xx-radius, yy), (xx+radius, yy)], color(c, a), 1.75)
        if i % 6 == 0:
            glint(p, xx, yy, 14*a, c)
    for x, off in ((108, 0), (428, 2.2), (786, 4.1)):
        f = ((phase + off)/tau) % 1
        p.setPen(QPen(color('#b5fcff', .75*sin(pi*f)), 1.55))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(x, y+7+10*f), 14+82*f, 3+11*f)


def aurora(p, phase):
    light(p, W/2, 81, W*.49, 69, '#3d36b5', .32)
    for x in (141, W-141):
        light(p, x, 87, 131, 62, '#4e26bc', .35)
    palettes = [('#27ffd5', '#5787ff', '#d579ff'), ('#d88bff', '#15e5ff', '#55ffd7'),
                ('#65e8ff', '#ffddff', '#a1ffff')]
    for k, (left, middle, right) in enumerate(palettes):
        pen = gradient(0, 0, W, 0, color(left, 0), left, left, middle, right, right, color(right, 0))
        for j in range(25):
            f = j/24
            path = []
            for i in range(161):
                s = i/160
                y = 103 - 47*f + (34 - 23*f)*sin(3.1*pi*s + phase + 2.3*k)
                y += 12*cos(15*s - phase + k + 2*f) + 10*sin(8*s + phase + f + k)
                y += 27*abs(2*s-1)**1.5*sin(22*s+1.5*k-phase+1.7*f)
                path.append((s*W, 78 + 72*tanh((y-78)/68)))
            p.setOpacity((.98 if j == 0 else .19*(1-f)**.68)*(.66 if k == 2 else 1))
            line(p, path, pen, 2.3 if j == 0 else 6)
    p.setOpacity(1)
    rng = Random(48)
    for i in range(85):
        s = rng.random()
        x = s*(W-48) + 24 + 16*sin(phase+i)
        y = 77 + 49*sin(9*s+sin(phase)) + rng.uniform(-16, 16)
        size = (1+sin(i+2*phase))*.5
        if i % 6 == 0:
            glint(p, x, y, size*10, '#bcffff')
        else:
            dot(p, x, y, 2.7*size, color('#dcffff', .85))


def sun_dust(p, phase):
    light(p, W/2, 80, W/2, 76, '#704026', .39)
    rng = Random(14)
    for i in range(3):
        x = W*(.18 + .32*i + .055*sin(phase + i*4))
        shade = '#ff983c' if i == 1 else '#ffe394'
        light(p, x, 80, 152, 70, shade, .31)
        p.save()
        p.translate(x, 84)
        p.rotate(29)
        for j in range(8):
            dx = rng.uniform(-83, 83) + 16*sin(phase + j*2)
            p.fillRect(QRectF(dx, -76, rng.uniform(2, 28), 148),
                       gradient(dx, -76, dx, 72, color(shade, 0), color(shade, .21), color(shade, 0)))
        p.restore()
        light(p, x, 111, 175, 6, shade, .7)
        light(p, x, 111, 123, 1.4, '#fff8d3', .94)
    for i in range(159):
        u = rng.random()
        f = (rng.random() + phase/tau) % 1
        x, y = 44 + u*(W-88) + 19*sin(tau*f+i), 149 - f*142
        size = 1.2 + rng.random()**3*3.4
        a = sin(pi*f)**1.25*(.75+.25*sin(phase*2+i))
        if i % 9 == 0:
            size *= 5.1
            light(p, x, y, size*1.6, size*1.6, '#ffdb89', .42*a)
            p.setPen(QPen(color('#fff1ad', .48*a), 1.6))
            p.setBrush(color('#ffdd90', .31*a))
            p.drawEllipse(QPointF(x, y), size, size)
        else:
            light(p, x, y, size*4.4, size*4.4, '#ffda8f', a*.78)
            dot(p, x, y, size*.65, color('#fffceb', a))

def petal(p, r):
    path = QPainterPath(QPointF(0, 0))
    path.cubicTo(-.7*r, -.42*r, -.48*r, -1.19*r, -.12*r, -r)
    path.lineTo(0, -.85*r)
    path.lineTo(.12*r, -r)
    path.cubicTo(.49*r, -1.13*r, .63*r, -.38*r, 0, 0)
    p.fillPath(path, gradient(0, 0, 0, -r, '#d64580', '#ffacc9', '#fff7fa'))


def blossom(p, phase):
    # Keep both branches entirely inside their caps. The repeatable middle
    # contains only scattered petals and a hairline at a constant height.
    line(p, [(101, 134), (W-101, 134)], color('#ffe6a8', .76), 2)
    for side in (0, 1):
        p.save()
        p.translate(W-155 if side else 155, 78)
        p.scale(-1 if side else 1, 1)
        p.rotate(2.1*sin(phase+side*2))
        branches = [
            [(-144, 61), (-105, 50), (-82, 25), (-32, 19), (8, 54)],
            [(-119, 58), (-96, 25), (-107, -12), (-94, -45), (-61, -61)],
            [(-93, 29), (-60, -2), (-56, -25), (-21, -58)],
            [(-98, 18), (-137, -9), (-145, -24)],
            [(-76, 26), (-48, 45), (10, 56)],
        ]
        for i, points in enumerate(branches):
            line(p, points, '#502238', 4 if i else 8)
            line(p, points, '#d77f7f', 1.4 if i else 2.8)
        rng = Random(56+side)
        for _ in range(14):
            p.save()
            p.translate(rng.uniform(-116, -44), rng.uniform(-42, 36))
            p.rotate(rng.random()*360)
            leaf = QPainterPath(QPointF(0, 0))
            leaf.quadTo(10, -17, 28, -12)
            leaf.quadTo(14, 1, 0, 0)
            p.fillPath(leaf, color('#f2c67f', .92))
            p.restore()
        for x, y, radius in [(-51, 34, 16), (-34, -44, 14), (-126, -10, 18),
                             (-68, -53, 17), (-92, -29, 29), (-56, -1, 20),
                             (-102, 23, 30), (-24, 49, 13), (-135, 52, 11), (-75, 36, 18)]:
            r = radius * (.92 if side else 1)
            p.save()
            p.translate(x, y)
            p.rotate(x*4 + 4*sin(phase+y))
            light(p, 0, 0, 1.55*r, 1.55*r, '#ff89b6', .58)
            for _ in range(5):
                petal(p, r)
                p.rotate(72)
            for _ in range(8):
                p.rotate(45)
                line(p, [(0, 0), (0, -.39*r)], '#f87384', 1.3)
                dot(p, 0, -.39*r, 1.5, color('#ffffc4'))
            dot(p, 0, 0, r*.13, color('#fff4a2'))
            p.restore()
        p.restore()
    rng = Random(81)
    for i in range(25):
        f = (rng.random()+phase/tau) % 1
        p.save()
        p.translate(rng.uniform(215, W-216) + 22*sin(f*tau+i), 10+137*f)
        p.rotate(360*f+i*11)
        p.scale(cos(f*tau+i)*.71, 1)
        p.setOpacity(sin(pi*f)**.88)
        petal(p, rng.uniform(11, 22))
        p.restore()


def ink_hills(p, phase):
    base = 131
    light(p, W/2, 95, W*.53, 72, '#fff3cd', .63)
    light(p, W-83, 62, 69, 53, '#fff0bb', .86)
    dot(p, W-83, 58, 32, color('#e14c38', .97))
    line(p, [(W-119, 59), (W-46, 59)], color('#ffefcf', .86), 1.7)
    rng = Random(395)
    for k, shade in enumerate(('#b3c8ca', '#6a9293', '#355c68', '#092834')):
        mountain = QPainterPath(QPointF(0, base))
        for x in range(0, W+1, 2):
            f = abs(2*x/W-1)
            amp = .31 + .87*f*f
            peak = 76-17*k + 24*cos(x*.019+1.75*k) + 16*sin(x*.039+2.58*k)
            y = base-amp*(peak + 6*sin(x*.12+k)+rng.uniform(0, 8) + 22*abs(sin(x*.007+k)))
            mountain.lineTo(x, y)
            if k >= 2 and x%8 == 0 and .55 < f < .94:
                h = rng.uniform(8, 23)*amp
                for j in range(3):
                    at = y - h*(1-.24*j)
                    width = h*(.11+.038*j)
                    pine = QPainterPath(QPointF(x, at))
                    pine.lineTo(x-width, at+.52*h)
                    pine.lineTo(x+width, at+.52*h)
                    p.fillPath(pine, color(shade, .86))
        mountain.lineTo(W, base)
        clear = color(shade, 0)
        solid = color(shade, .94)
        p.fillPath(mountain, gradient(0, 0, W, 0, clear, solid, solid, solid, solid, solid, solid, clear))
        if k < 3:
            for x in (125, W-125):
                light(p, x+16*sin(phase+k), base-44+12*k, 146, 9, '#fff1cd', .58)
    for i in range(86):
        x, dy = rng.uniform(28, W-103), rng.random()**3
        length = rng.uniform(15, 76)
        v = phase+i
        shade = '#172c39' if i%3 else '#fff6d1'
        y = base+1+19*dy
        x += 10*sin(v)
        line(p, [(x, y), (x+length, y)], color(shade, (.77-.65*dy)*(.82+.18*sin(v))), rng.uniform(1.2, 2.9))
    for i, (x, y, r) in enumerate([(39, 39, 9), (66, 20, 7), (88, 38, 11), (109, 49, 7), (136, 33, 6)]):
        x += 14*sin(phase)
        y += 3*cos(phase+i)
        wing = r*(.53+.43*sin(3*phase+i))
        wings = [(x-r, y-wing), (x, y), (x+r, y-wing-1)]
        line(p, wings, color('#fff2ce', .66), 4.8)
        line(p, wings, '#142c39', 2.4)

def last_train(p, phase):
    # One complete right-to-left trip per loop. Buildings and window lights
    # have their own clock, with no brightening on either side of the train.
    rng = Random(21)
    light(p, W/2, 99, W*.52, 57, '#6c46c9', .41)
    light(p, W-92, 45, 51, 45, '#ffb579', .56)
    dot(p, W-92, 45, 24, color('#ffe0a4'))
    for layer in (0, 1):
        x = 0
        while x < W:
            w = rng.randrange(18, 43)
            h = rng.uniform(36, 79) + 47*abs(x/W-.5)*2
            top = 139 - h*(.66 if layer else 1)
            p.fillRect(QRectF(x, top, w, 139-top), gradient(
                0, top, 0, 139, '#493771' if not layer else '#282259', '#111733'))
            if rng.random() < .27 and not layer:
                line(p, [(x+9, top), (x+9, top-13)], '#282149', 2)
                dot(p, x+9, top-13, 2, color('#ff6690', .69+.31*cos(phase*3+x)))
            for col in range(x+3, x+w-4, 8):
                for row in range(int(top)+5, 135, 10):
                    if rng.random() < .46:
                        window = rng.choice(('#ffd5a2', '#6cb6ff', '#f194cf', '#ffb057', '#6067ad'))
                        p.fillRect(QRectF(col, row, 4, 5), color(window, .94 if layer else .77))
            x += w + rng.randrange(1, 5)
    p.fillRect(QRectF(0, 138, W, 7), color('#16122f'))
    line(p, [(0, 139), (W, 139)], '#cdaaff', 2)
    for x in range(10, W, 87):
        line(p, [(x, 139), (x, 103), (x+12, 103)], '#1b163c', 3)
    line(p, [(0, 108), (W, 108)], color('#bbb7f7', .71), 1.5)
    engine = W - (W+413)*((phase/tau+.24) % 1)
    for j in range(4):
        x = engine+j*102
        p.setBrush(color('#f7e2cf'))
        p.setPen(CLEAR)
        p.drawRoundedRect(QRectF(x, 114, 99, 23), 5, 5)
        p.fillRect(QRectF(x, 128, 99, 5), color('#f04950'))
        p.fillRect(QRectF(x+3, 117, 93, 10), color('#242d4b'))
        for n in range(7):
            p.fillRect(QRectF(x+6+13*n, 118, 10, 8), color('#ffe492' if n%3 else '#ffbf79'))
        for dx in (25, 70):
            p.fillRect(QRectF(x+dx, 116, 6, 20), color('#5c4864'))
    light(p, engine+3, 129, 68, 22, '#ffba51', .76)
    light(p, engine-23, 130, 79, 6, '#fff0af', .7)
    glint(p, engine+3, 129, 13, '#ffe7b4')
    light(p, engine+405, 129, 18, 12, '#ff3264', .95)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.fillRect(QRectF(0, 0, W, H), gradient(0, 0, W, 0, color('white', 0), *(['white']*14), color('white', 0)))


def light_sticks(p, phase):
    rng = Random(384)
    colors = ('#48deff', '#b68aff', '#fe74c0', '#5effdf', '#ffcf65')
    light(p, W/2, 112, W*.5, 42, '#180f44', .81)
    for k in range(3):
        for i in range(79):
            f = (i + rng.uniform(.13, .86))/79
            x, y = W*f, 124 + k*10 + rng.uniform(-6, 6)
            # Neighbouring fans sway together, but no bright front travels across a line.
            beat = phase*2 + k*.44 + .84*sin(8*pi*f) + rng.uniform(-.47, .47)
            height = (rng.uniform(25, 50) + 8*sin(beat))*(1-k*.15)
            tilt = .42*sin(beat) + rng.uniform(-.12, .12)
            c = colors[(int(7*f) + k + rng.randrange(2)) % len(colors)]
            tip = (x+height*sin(tilt), y-height*cos(tilt))
            p.setOpacity(min(1, min(f, 1-f)*10) * (.6+.19*k))
            line(p, [(x, y+3), tip], '#110e2b', 6.6)
            light(p, *tip, 15, 15, c, .83)
            line(p, [(x, y-3), tip], c, 4.7)
            line(p, [(x, y-4), tip], color('#ffffff', .74), 1.7)
    p.setOpacity(1)


# draw function, frame count, frame duration (ms)
LOOPS = {
    'water_echo': (water_echo, 64, 40),
    'aurora': (aurora, 80, 50),
    'blossom': (blossom, 72, 60),
    'ink_hills': (ink_hills, 80, 60),
    'last_train': (last_train, 144, 40),
    'light_sticks': (light_sticks, 72, 40),
    'sun_dust': (sun_dust, 80, 60),
}
