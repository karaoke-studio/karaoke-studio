// Artwork for the freely placeable player. Each object is drawn in a 400-unit high box.
// Only the discs and the tape transports move. Reflections stay in the light of the room.
#include "visualizer_player_art.h"

#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkRRect.h"
#include "include/core/SkSamplingOptions.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <cmath>

namespace subtitle::skia::viz {
namespace player {
using Shape = CoverElement::Shape;

SkPaint ink(SkColor4f color, float stroke) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setColor4f(color);
    if (stroke > 0.f) {
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(stroke);
        paint.setStrokeCap(SkPaint::kRound_Cap);
    }
    return paint;
}

SkPaint wash(sk_sp<SkShader> shader) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setShader(std::move(shader));
    return paint;
}

void panel(SkCanvas& c, SkRect bounds, float corner, const SkPaint& paint) {
    c.drawRoundRect(bounds, corner, corner, paint);
}

void edge(SkCanvas& c, const CoverElement& cover, SkRect bounds, float corner) {
    if (cover.border <= 0.f) return;
    const float width = cover.border * 30.f;
    bounds.inset(width / 2.f, width / 2.f);
    panel(c, bounds, std::max(0.f, corner - width / 2.f), ink(cover.borderColor, width));
}

// Original jacket illustration. The same coastline at blue hour goes in the instant print.
void coast(SkCanvas& c, bool blue) {
    const auto sky = blue ? rgb(0x244B97) : rgb(0x594B9B);
    const auto mid = blue ? rgb(0x50BCED) : rgb(0xE483AB);
    const auto horizon = blue ? rgb(0xFFEDCB) : rgb(0xFFCE83);
    const auto water = blue ? rgb(0x086DA3) : rgb(0x694B9D);
    const auto light = rgb(0xFFFACE);
    const auto dark = blue ? rgb(0x132F59) : rgb(0x201E46);
    c.drawPaint(wash(linear({0, 0}, {0, 248}, {sky, mid, horizon}, {0, .56f, 1})));
    c.drawCircle(265, 185, 180, wash(radial({265, 185}, 180,
        {withAlpha(light, .92f), withAlpha(horizon, .46f), withAlpha(horizon, 0)}, {0, .46f, 1})));
    c.drawCircle(265, 185, 58, ink(light));
    for (int i = 0; i < 48; ++i) {
        const float x = hash01(i, 9) * 400, y = hash01(i, 19) * 126;
        const SkPaint star = ink(rgb(0xFFFBF3, .8f));
        if (i % 13 == 0) {
            c.drawOval(SkRect::MakeLTRB(x - 1, y - 5, x + 1, y + 5), star);
            c.drawOval(SkRect::MakeLTRB(x - 4, y - 1, x + 4, y + 1), star);
        } else {
            c.drawCircle(x, y, .45f + hash01(i, 7), star);
        }
    }
    // Narrow, sunlit banks of cloud and three distant gulls.
    for (int i = 0; i < 22; ++i) {
        const float x = hash01(i, 43) * 456 - 28, y = 84 + hash01(i, 44) * 132;
        const float w = 12 + hash01(i, 64) * 86;
        SkPathBuilder cloud;
        cloud.moveTo(x - w, y).quadTo(x - w * .4f, y - 2, x - w * .32f, y - 5)
             .quadTo(x, y - 11, x + w * .24f, y - 4).lineTo(x + w, y - 2).close();
        c.drawPath(cloud.detach(), ink(withAlpha(light, .12f + hash01(i, 13) * .35f)));
    }
    for (SkPoint p : {SkPoint{191, 111}, SkPoint{210, 103}, SkPoint{226, 112}}) {
        SkPathBuilder wing;
        wing.moveTo(p.x() - 6, p.y() - 1).quadTo(p.x() - 2, p.y() - 1, p.x(), p.y() + 2)
            .quadTo(p.x() + 2, p.y() - 2, p.x() + 6, p.y() - 3);
        c.drawPath(wing.detach(), ink(dark, 1.4f));
    }
    c.drawRect(SkRect::MakeLTRB(0, 247, 400, 400), wash(linear({0, 247}, {0, 400},
        {mix(horizon, mid, .28f), mix(water, mid, .45f), water}, {0, .43f, 1})));
    for (int i = 0; i < 170; ++i) {
        const float depth = hash01(i, 79);
        const float x = i < 100 ? 400 * hash01(i, 20) : 265 + (hash01(i, 20) - .5f) * (54 + 80 * depth);
        const float y = 249 + 151 * depth, w = 2 + hash01(i, 25) * (9 + depth * 16);
        c.drawLine(x - w, y, x + w, y, ink(withAlpha(i < 100 ? mid : light,
            i < 100 ? .44f : .9f - depth * .58f), 1.f + hash01(i, 102) * 2.f));
    }
    // Jagged headlands, receding across the water.
    for (int i = 0; i < 4; ++i) {
        const float shore = 248 + i * 8.f;
        SkPathBuilder land;
        land.moveTo(0, shore);
        for (int j = 0; j <= 200; ++j) {
            const float x = j * 2.f;
            const float distance = std::abs(x - 265) - i * 42;
            const float height = distance * .36f + smoothNoise(x / 54., 63 + i) * 22.f
                               + smoothNoise(x / 9., 66 + i) * 5 + hash01(j, i) * 3;
            land.lineTo(x, shore - std::max(0.f, height));
        }
        land.lineTo(400, shore).close();
        c.drawPath(land.detach(), ink(mix(mid, dark, .28f + i * .19f)));
    }
    if (blue) {
        // A single sail on open water, with fragments of its reflection.
        c.drawLine(147, 218, 147, 310, ink(dark, 3));
        SkPathBuilder sail;
        sail.moveTo(142, 221).quadTo(134, 265, 93, 293).lineTo(142, 296).close();
        sail.moveTo(152, 239).lineTo(189, 295).lineTo(152, 295).close();
        c.drawPath(sail.detach(), ink(rgb(0xFFF9E9)));
        SkPathBuilder hull;
        hull.moveTo(88, 300).lineTo(198, 300).lineTo(183, 312).lineTo(105, 312).close();
        c.drawPath(hull.detach(), ink(dark));
        c.drawLine(84, 315, 201, 315, ink(light, 2));
        for (int i = 0; i < 14; ++i) {
            const float x = 140 + (hash01(i, 42) - .5f) * 50;
            const float y = 321 + i * 5.f;
            c.drawLine(x - 14, y, x + 12, y, ink(withAlpha(light, .52f - i * .032f), 2.5f));
        }
        return;
    }
    // Near shore and the wires of a little railway along it.
    SkPathBuilder hill;
    hill.moveTo(0, 253).lineTo(86, 311).lineTo(149, 328).lineTo(218, 374)
        .lineTo(343, 403).lineTo(0, 403).close();
    c.drawPath(hill.detach(), ink(dark));
    for (int i = 0; i < 82; ++i) {
        const float x = hash01(i, 54) * 272, y = 271 + .51f * x;
        const float h = (1 - x / 300) * (12 + hash01(i, 55) * 62);
        SkPathBuilder pine;
        for (int j = 0; j < 4; ++j) {
            const float w = h * (.09f + j * .04f), tip = y - h + j * h * .22f;
            pine.moveTo(x, tip).lineTo(x - w, tip + h * .45f).lineTo(x + w, tip + h * .45f).close();
        }
        c.drawPath(pine.detach(), ink(dark));
    }
    c.drawLine(83, 86, 87, 323, ink(dark, 8));
    for (float y : {99.f, 119.f}) {
        c.drawLine(57, y, 112, y, ink(dark, 4));
        for (float x : {62.f, 75.f, 104.f}) c.drawLine(x, y, x, y - 6, ink(dark, 3));
    }
    for (float n : {0.f, 13.f, 42.f}) {
        SkPathBuilder wire;
        wire.moveTo(-3, 59 + n).quadTo(22, 84 + n * .8f, 62 + n, 93)
            .quadTo(249, 125 - n, 405, 6 - n);
        c.drawPath(wire.detach(), ink(dark, 1.6f));
    }
    SkPathBuilder cable;
    cable.moveTo(-4, 110).lineTo(62, 114).quadTo(263, 160, 406, 61);
    c.drawPath(cable.detach(), ink(dark, 2.4f));
}

void artwork(SkCanvas& c, const SkImage* image, SkRect frame, float corner, bool blue) {
    SkAutoCanvasRestore save(&c, true);
    c.clipRRect(SkRRect::MakeRectXY(frame, corner, corner), true);
    if (image) {
        const float k = std::min(image->width() / frame.width(), image->height() / frame.height());
        const float w = frame.width() * k, h = frame.height() * k;
        const SkRect crop = SkRect::MakeXYWH((image->width() - w) / 2, (image->height() - h) / 2, w, h);
        c.drawImageRect(image, crop, frame, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear),
                        nullptr, SkCanvas::kFast_SrcRectConstraint);
    } else {
        c.translate(frame.left(), frame.top());
        c.scale(frame.width() / 400, frame.height() / 400);
        coast(c, blue);
    }
}

void planetLabel(SkCanvas& c, float radius) {
    // A circular motif that reads at any angle and at the mini player's scale.
    c.drawCircle(0, 0, radius, wash(linear({-60, -80}, {60, 80},
        {rgb(0x38266A), rgb(0x6056B3), rgb(0x2EA8BA)}, {0, .52f, 1})));
    const auto light = rgb(0xFDFAE2);
    for (int i = 0; i < 34; ++i) {
        const auto p = polar({0, 0}, 58 + hash01(i, 24) * 37, hash01(i, 31) * kPi * 2);
        c.drawCircle(p.x(), p.y(), i % 7 ? 1.5f : 3.f, ink(light));
    }
    const SkRect orbit = SkRect::MakeLTRB(-91, -28, 91, 28);
    c.drawOval(orbit, ink(light, 5));
    c.drawCircle(0, 0, 54, wash(linear({-22, -47}, {30, 45},
        {rgb(0xFFEEB8), rgb(0xFFA5B6), rgb(0x9B72CC)}, {0, .61f, 1})));
    c.drawArc(orbit, 39, 102, false, ink(light, 5));
    c.drawCircle(52, -62, 9, ink(rgb(0x8DEEEA)));
}

void record(SkCanvas& c, float turn, const SkImage* image, bool jacket) {
    // The grooves break the two broad highlights into irregular tracks.
    const auto black = rgb(0x090911), grey = rgb(0x393945), silver = rgb(0x747686);
    const SkColor4f colors[] = {black, grey, black, silver, grey, black, grey, black, silver, grey, black};
    const float stops[] = {0, .08f, .18f, .30f, .33f, .5f, .58f, .68f, .80f, .83f, 1};
    c.drawCircle(0, 0, 199, wash(SkShaders::SweepGradient({0, 0},
        SkGradient({colors, stops, SkTileMode::kClamp}, {}))));
    c.drawCircle(0, 0, 198, ink(rgb(0xB7B7C8, .68f), 1.6f));
    c.drawCircle(0, 0, 193, ink(black, 3));
    const float label = jacket ? 65.f : 101.f;
    for (float r = 189; r > label + 10; r -= 2.8f) {
        c.drawCircle(0, 0, r, ink(rgb(0x000010, .5f), 1.4f));
    }
    for (float r : {178.f, 148.f, 124.f}) c.drawCircle(0, 0, r, ink(rgb(0x080819, .6f), 3.5f));
    c.drawCircle(0, 0, label + 7, ink(black, 4));
    SkAutoCanvasRestore save(&c, true);
    c.rotate(turn);
    for (int i = 0; i < 16; ++i) {
        const float r = label + 11 + (177 - label) * hash01(i, 3);
        c.drawArc(SkRect::MakeLTRB(-r, -r, r, r), hash01(i, 34) * 360, 24 + i, false,
                  ink(rgb(0xF5ECFE, .25f), 1.1f));
    }
    if (jacket) {
        c.drawCircle(0, 0, label, wash(linear({0, -65}, {0, 65},
            {rgb(0xFFDF94), rgb(0xF5897A), rgb(0xAB68AA)}, {0, .56f, 1})));
        c.drawCircle(0, 0, 60, ink(rgb(0x5E2C57), 1));
        c.drawCircle(0, 0, 51, ink(rgb(0xFFEFCC, .9f), 7));
        c.drawArc(SkRect::MakeLTRB(-51, -51, 51, 51), 93, 136, false, ink(rgb(0x713554), 8));
        c.drawCircle(0, 0, 24, ink(rgb(0xFFEFCC, .65f), 2));
        for (int i = -1; i <= 1; ++i) c.drawCircle(i * 9.f, -35, 2.6f, ink(black));
    } else {
        if (image) artwork(c, image, SkRect::MakeLTRB(-label, -label, label, label), label);
        else planetLabel(c, label);
        c.drawCircle(0, 0, label, ink(rgb(0xC4F6F3), 2.8f));
    }
    c.drawCircle(0, 0, 10, ink(rgb(0xDED8C8)));
    c.drawCircle(0, 0, 8, ink(black));
}

void sleeve(SkCanvas& c, const CoverElement& cover, const SkImage* image, float turn) {
    {
        SkAutoCanvasRestore save(&c, true);
        c.translate(384, 200);
        c.scale(.98f, .98f);
        record(c, turn, nullptr, true);
    }
    c.drawRect(SkRect::MakeLTRB(400, 7, 428, 393), wash(linear({400, 0}, {428, 0},
        {rgb(0x080713, .64f), rgb(0x080713, 0)}, {0, 1})));
    const SkRect frame = SkRect::MakeWH(400, 400);
    panel(c, frame, 5, ink(rgb(0xFAF5E8)));
    artwork(c, image, frame, 5);
    panel(c, frame, 5, wash(linear({0, 0}, {400, 0},
        {rgb(0xFFFFFF, .25f), rgb(0x141127, .17f), rgb(0xFFFFFF, .18f), rgb(0xFFFFFF, 0),
         rgb(0xFFFFFF, 0), rgb(0x191227, .28f)}, {0, .024f, .03f, .055f, .984f, 1})));
    panel(c, SkRect::MakeLTRB(1, 1, 399, 399), 4, ink(rgb(0xFFFFFF, .43f), 1.5f));
    edge(c, cover, frame, 5);
}

void print(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const SkRect paper = SkRect::MakeLTRB(3, 18, 357, 399);
    panel(c, paper, 3, wash(linear({0, 0}, {210, 400}, {rgb(0xFFFFFF), rgb(0xF3EAD9)}, {0, 1})));
    panel(c, paper, 3, ink(rgb(0x69563C, .38f), 1.5f));
    artwork(c, image, SkRect::MakeLTRB(21, 36, 339, 348), 1, true);
    edge(c, cover, paper, 3);
    for (int i = 0; i < 5; ++i) {
        const float x = 148.f + i * 16;
        c.drawCircle(x, 373, 4, ink(mix(rgb(0x284F82), rgb(0xF7AA97), i * .25f)));
    }
    c.rotate(-4, 180, 24);
    c.drawRect(SkRect::MakeLTRB(113, 6, 247, 42), ink(rgb(0xEAD5AD, .82f)));
    for (int i = 0; i < 8; ++i) {
        c.drawLine(120.f + 16 * i, 8, 120.f + 16 * i, 40, ink(rgb(0xFFF0DE, .22f), 7));
    }
}

void tape(SkCanvas& c, const CoverElement& cover, const SkImage* image, float turn, float progress) {
    const auto shell = rgb(0x112425), cream = rgb(0xFFF3D4), mint = rgb(0x7DD9C0);
    const SkRect body = SkRect::MakeLTRB(2, 2, 630, 398);
    panel(c, body, 26, wash(linear({0, 0}, {160, 400}, {rgb(0x476663), shell, rgb(0x344446)}, {0, .52f, 1})));
    panel(c, body, 26, ink(rgb(0xA0B7AE), 3));
    panel(c, SkRect::MakeLTRB(13, 13, 619, 386), 19, ink(shell, 4));
    panel(c, SkRect::MakeLTRB(37, 32, 595, 302), 22, ink(cream));
    panel(c, SkRect::MakeLTRB(45, 40, 587, 294), 16, ink(shell, 2));
    const SkColor4f stripe[] = {mint, rgb(0xFFB65B), rgb(0xF16853)};
    for (int i = 0; i < 3; ++i) {
        panel(c, SkRect::MakeXYWH(62, 58.f + i * 22, 426, 21), 2, ink(stripe[i]));
    }
    if (image) {
        artwork(c, image, SkRect::MakeLTRB(499, 49, 578, 128), 6);
    } else {
        // A small side A mark.
        panel(c, SkRect::MakeLTRB(506, 57, 569, 121), 8, ink(shell));
        SkPathBuilder a;
        a.moveTo(521, 108).lineTo(536, 71).lineTo(540, 71).lineTo(554, 108).moveTo(526, 97).lineTo(549, 97);
        c.drawPath(a.detach(), ink(cream, 6));
    }
    panel(c, SkRect::MakeLTRB(58, 138, 574, 280), 10, ink(mint));
    for (int i = 0; i < 9; ++i) {
        for (float x : {72.f, 516.f}) c.drawLine(x, 170.f + i * 10, x + 44, 170.f + i * 10, ink(shell, 3));
    }
    const SkRect window = SkRect::MakeLTRB(125, 147, 507, 271);
    {
        SkAutoCanvasRestore save(&c, true);
        c.clipRRect(SkRRect::MakeRectXY(window, 62, 62), true);
        c.drawPaint(ink(rgb(0x5C706F)));
        for (float x : {191.f, 441.f}) {
            const float fill = x < 316 ? 1 - progress : progress;
            c.drawCircle(x, 209, std::sqrt(48 * 48 + 11500 * fill), ink(rgb(0x342526)));
            c.drawCircle(x, 209, 50, ink(shell));
            c.drawCircle(x, 209, 43, ink(cream));
            c.drawCircle(x, 209, 33, ink(rgb(0x66827B)));
            c.drawCircle(x, 209, 27, ink(shell));
            SkAutoCanvasRestore reel(&c, true);
            c.translate(x, 209);
            c.rotate(turn);
            for (int i = 0; i < 6; ++i) {
                c.drawLine(21, 0, 35, 0, ink(cream, 8));
                c.rotate(60);
            }
        }
        for (int i = -4; i <= 4; ++i) {
            const float x = 316.f + i * 12;
            c.drawLine(x, 202, x, i % 2 ? 212 : 218, ink(cream, 2));
        }
    }
    panel(c, window, 62, ink(shell, 5));
    SkPathBuilder lip;
    lip.moveTo(108, 396).lineTo(141, 318).lineTo(491, 318).lineTo(524, 396).close();
    c.drawPath(lip.snapshot(), ink(rgb(0x526562)));
    c.drawPath(lip.detach(), ink(shell, 4));
    for (float x : {171.f, 226.f, 406.f, 461.f}) {
        c.drawCircle(x, 363, 14, ink(shell));
        c.drawCircle(x, 363, 9, ink(rgb(0x0C1819)));
    }
    for (SkPoint p : {SkPoint{28, 27}, SkPoint{604, 27}, SkPoint{28, 370}, SkPoint{604, 370}, SkPoint{316, 345}}) {
        c.drawCircle(p.x(), p.y(), 10, ink(shell));
        c.drawCircle(p.x(), p.y(), 7, ink(rgb(0xBECBC6)));
        c.drawLine(p.x() - 3, p.y() - 3, p.x() + 3, p.y() + 3, ink(shell, 3));
    }
    edge(c, cover, body, 26);
}
} // namespace player

void drawPlayerCover(SkCanvas& canvas, const CoverElement& cover, const AudioVisualizer& visualizer,
                     int tMs, const SkRect& box, float alpha) {
    using namespace player;
    const float width = objectWidth(cover.shape);
    const float scale = std::min(box.width() / width, box.height() / 400.f);
    if (scale <= 0.f) return;
    SkAutoCanvasRestore save(&canvas, true);
    if (alpha < 1.f) canvas.saveLayerAlphaf(&box, alpha);
    canvas.translate(box.centerX() - width * scale * .5f, box.centerY() - 200 * scale);
    canvas.scale(scale, scale);
    const int period = (cover.shape == Shape::Cassette || cover.shape == Shape::Reel) ? 2000 : 18000;
    const float turn = cover.spin ? 360.f * ((tMs - visualizer.startMs) % period) / period : 0;
    const SkImage* image = visualizer.cover.get();
    if (cover.shape == Shape::Sleeve) {
        sleeve(canvas, cover, image, turn);
    } else if (cover.shape == Shape::Vinyl) {
        canvas.translate(200, 200);
        record(canvas, turn, image, false);
        edge(canvas, cover, SkRect::MakeLTRB(-200, -200, 200, 200), 200);
    } else if (cover.shape == Shape::Cassette) {
        tape(canvas, cover, image, turn, progressAt(visualizer, tMs));
    } else if (cover.shape == Shape::Print) {
        print(canvas, cover, image);
    } else {
        drawObject(canvas, cover, image, turn);
    }
}
} // namespace subtitle::skia::viz
