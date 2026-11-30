"""Software hover previews for the Skia film and tape post-filters."""
from __future__ import annotations

import numpy as np
from PyQt6.QtGui import QImage

ANALOG_FILTER_KINDS = frozenset({'film_grain', 'tape_distortion'})


def render_analog_preview(image: QImage, kind: str, strength: float, detail: float,
                          scale: float, time_ms: float) -> QImage:
    """Noise is a pure function of media time; alpha stays premultiplied throughout."""
    if kind not in ANALOG_FILTER_KINDS or strength <= 0:
        return image
    src = image.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    raw = src.constBits().asstring(src.sizeInBytes())
    pixels = np.frombuffer(raw, np.uint8).reshape(src.height(), src.bytesPerLine())[:, :src.width()*4]
    pixels = pixels.reshape(src.height(), src.width(), 4).astype(float)/255
    yy, xx = np.mgrid[:src.height(), :src.width()]
    x, y = xx+.5, yy+.5
    strength, detail, scale = float(np.clip(strength, 0, 1)), float(np.clip(detail, 0, 1)), max(scale, .25)
    sec = float(np.float32(time_ms)*np.float32(.001))
    tick = int(np.floor(np.float32(sec)*np.float32(24)))

    def noise(px, py, frame=tick):
        qx, qy = np.floor(px+.001).astype(np.int64) % 128, np.floor(py+.001).astype(np.int64) % 128
        n = (qx*13+qy*37+(frame % 128)*17) % 128
        n = (n*n*17+qx*29+qy*43) % 128
        return (n*47+(n//8)*31+qx*11) % 128 / 127

    def sample(sx, sy):
        sx, sy = sx-.5, sy-.5
        left, top = np.floor(sx).astype(int), np.floor(sy).astype(int)
        fx, fy = (sx-left)[..., None], (sy-top)[..., None]
        out = np.zeros_like(pixels)
        for dx, dy, weight in [(0, 0, (1-fx)*(1-fy)), (1, 0, fx*(1-fy)),
                                (0, 1, (1-fx)*fy), (1, 1, fx*fy)]:
            px, py = left+dx, top+dy
            valid = (px >= 0) & (px < src.width()) & (py >= 0) & (py < src.height())
            out[valid] += pixels[py[valid], px[valid]]*weight[valid]
        return out

    if kind == 'film_grain':
        size = max(.75, (1+3*detail)*scale)
        qx, qy = np.floor(x/size+.001), np.floor(y/size+.001)
        grain = (noise(qx, qy)+noise(qx+43, qy+17, tick+13)+noise(qx+11, qy+59, tick+37)-1.5)/1.5
        rgb = pixels[..., :3]/np.maximum(pixels[..., 3:], .001)
        luma = rgb @ np.array([.2126, .7152, .0722])
        aged = (rgb*.9+luma[..., None]*.1)*np.array([1.04, 1, .90])
        rgb = rgb*(1-strength*.65)+aged*(strength*.65)
        rgb *= 1+.018*strength*np.sin(sec*1.7)
        rgb = np.clip(rgb+grain[..., None]*(.13*strength), 0, 1)
        result = np.concatenate([rgb*pixels[..., 3:], pixels[..., 3:]], axis=-1)
    else:
        row_y = y/max(scale, .25)
        pace = .7+detail*1.3
        wobble = (.55*np.sin(row_y*.025+sec*1.9*pace)+.35*np.sin(row_y*.011-sec*.9*pace)
                  +.10*(noise(np.array(3.), np.array(7.))*2-1))
        band = (row_y-sec*(45+detail*90)) % 180
        phase = np.clip(np.abs(band-90)/5, 0, 1)
        tracking = 1-phase*phase*(3-2*phase)
        dx = (wobble*2.8+tracking*4)*strength*scale
        sharp, trail = sample(x+dx, y), sample(x+dx+2.5*scale, y)
        smear = sharp*(1-.22*strength)+trail*(.22*strength)
        luma = smear[..., :3] @ np.array([.2126, .7152, .0722])
        rgb = smear[..., :3]*(1-.12*strength)+luma[..., None]*(.12*strength)
        rgb *= np.array([1+.02*strength, 1, 1-.05*strength])
        exposure = 1-.035*strength*(.5+.5*np.sin(sec*.8))
        row = noise(np.full_like(row_y, 17), np.floor(row_y+.001))
        rgb *= (exposure*(1-tracking*.16*strength))[..., None]
        rgb += smear[..., 3:]*((row-.5)*.04*strength)[..., None]
        result = np.concatenate([np.clip(rgb, 0, smear[..., 3:]), smear[..., 3:]], axis=-1)
    rgba = np.ascontiguousarray(np.rint(np.clip(result, 0, 1)*255), dtype=np.uint8)
    out = QImage(rgba.data, src.width(), src.height(), rgba.strides[0], QImage.Format.Format_RGBA8888_Premultiplied).copy()
    out.setDevicePixelRatio(image.devicePixelRatio())
    return out
