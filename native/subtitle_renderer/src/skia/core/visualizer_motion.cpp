// Decorative layers under the player and the subtitles. Reconstruct each particle
// from the presentation time so seeking and out-of-order exports give the same view.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"

#include <algorithm>
#include <cmath>

namespace subtitle::skia {
namespace {
using namespace viz;

SkPaint ink(SkColor4f color, float width = 0.f) {
    SkPaint p;
    p.setAntiAlias(true);
    p.setColor4f(color);
    if (width > 0) {
        p.setStyle(SkPaint::kStroke_Style);
        p.setStrokeCap(SkPaint::kRound_Cap);
        p.setStrokeWidth(width);
    }
    return p;
}

SkPaint wash(sk_sp<SkShader> shader) {
    SkPaint p;
    p.setAntiAlias(true);
    p.setShader(std::move(shader));
    return p;
}

void glow(SkCanvas& c, float x, float y, float r, SkColor4f color) {
    c.drawCircle(x, y, r, wash(radial({x, y}, r, {color, withAlpha(color, 0)}, {0, 1})));
}

// Tinted ink over the selected paper colour. The ridges stay near the lower edge
// even on tall phone canvases, leaving the middle of the sheet quiet.
void paintLandscape(SkCanvas& c, float w, float h, float unit) {
    c.drawPaint(wash(linear({0, 0}, {w * .26f, h},
        {rgb(0xe9a5a9, .35f), rgb(0xfff4db, .08f), rgb(0xffe5c7, .34f), rgb(0xb494b3, .47f)},
        {0, .43f, .8f, 1})));
    glow(c, w * .68f, h * .38f, unit * .61f, rgb(0xfffbeb, .7f));
    const float sunX = w - unit * .36f, sunY = .12f * unit;
    c.drawCircle(sunX, sunY, .096f * unit, ink(rgb(0xe9ad71, .39f)));
    c.drawCircle(sunX, sunY, .101f * unit, ink(rgb(0xba8037, .44f), .00085f * unit));
    for (int i = 0; i < 10; ++i) {
        const float x = sunX + (hash01(i, 71) - .55f) * unit * .52f;
        const float y = sunY + hash01(i, 74) * unit * .08f;
        c.drawLine(x - .105f * unit, y, x + .08f * unit, y, ink(rgb(0xfff8e9, .65f), .0018f * unit));
    }
    for (int j = 0; j < 4; ++j) {
        const float base = h - unit * (.115f - .039f * j);
        SkPathBuilder ridge;
        ridge.moveTo(0, h);
        for (int i = 0; i <= 320; ++i) {
            const float u = i / 320.f;
            const double x = u * w / unit;
            const float y = .043f * smoothNoise(x * 5, 20 + j) + .012f * smoothNoise(x * 25, 32 + j)
                + .004f * smoothNoise(x * 109, 60 + j) - .038f * std::cos(2.f * kPi * u);
            ridge.lineTo(u * w, base + unit * y);
        }
        ridge.lineTo(w, h).close();
        const auto tone = mix(rgb(0xb192ab), rgb(0x514168), j / 3.f);
        c.drawPath(ridge.detach(), wash(linear({0, base - .046f * unit}, {0, base + .071f * unit},
            {withAlpha(tone, .47f), withAlpha(tone, .25f), rgb(0xfcede5, .62f)}, {0, .47f, 1})));
    }
    for (int i = 0; i < 44; ++i) {
        const float x = w * hash01(i, 47), y = h - hash01(i, 49) * .14f * unit;
        const float r = unit * (.06f + hash01(i, 61) * .29f);
        c.drawOval(SkRect::MakeLTRB(x - r, y - .002f * unit, x + r, y + .002f * unit),
                   ink(rgb(0xfff5ed, .18f)));
    }
}

// A cleft outer edge and a narrow attachment at the base. Same shape on the branch
// and in flight. Centred at (0, -0.5) before rotation.
const SkPath& petal() {
    static const SkPath shape = SkPathBuilder().moveTo(0, 0)
        .cubicTo(-.24f, -.19f, -.56f, -.89f, -.09f, -1.f).lineTo(.008f, -.88f)
        .lineTo(.071f, -1.f).cubicTo(.56f, -.88f, .32f, -.22f, 0, 0).close().detach();
    return shape;
}

void branch(SkCanvas& c, float w, float unit) {
    SkAutoCanvasRestore saved(&c, true);
    c.translate(w, 0);
    c.scale(unit / 1000.f, unit / 1000.f);
    const auto wood = rgb(0x512a40, .92f);
    SkPathBuilder b;
    b.moveTo(10, 19).quadTo(-52, 48, -115, 45).lineTo(-188, 69)
        .quadTo(-279, 74, -384, 124).quadTo(-290, 67, -195, 61)
        .lineTo(-132, 37).quadTo(-64, 38, 10, 4).close();
    c.drawPath(b.detach(), ink(wood));
    SkPathBuilder twigs;
    twigs.moveTo(-107, 39).quadTo(-163, 30, -207, -18)
        .moveTo(-234, 69).quadTo(-300, 1, -387, 17)
        .moveTo(-152, 54).quadTo(-206, 141, -295, 158)
        .moveTo(-227, 132).quadTo(-213, 161, -220, 206)
        .moveTo(-320, 97).quadTo(-419, 80, -501, 139)
        .moveTo(-39, 31).quadTo(-66, 106, -138, 129);
    c.drawPath(twigs.detach(), ink(wood, 2.5f));
    constexpr SkPoint sprays[] = {{-45, 31}, {-95, 42}, {-162, 35}, {-206, 3}, {-207, 76},
        {-261, 63}, {-307, 28}, {-364, 13}, {-315, 98}, {-375, 104}, {-439, 110},
        {-221, 137}, {-264, 150}, {-219, 185}, {-103, 108}};
    static const SkPath blossom = [] {
        SkPathBuilder flower;
        for (int i = 0; i < 5; ++i) flower.addPath(petal(), SkMatrix::RotateDeg(i * 72.f));
        return flower.detach();
    }();
    static const SkPath stamens = [] {
        SkPathBuilder dots;
        for (int j = 0; j < 8; ++j) {
            const float a = j * kPi / 4, r = j % 2 ? .31f : .4f;
            dots.addCircle(r * std::cos(a), r * std::sin(a), .055f);
        }
        dots.addCircle(0, 0, .115f);
        return dots.detach();
    }();
    // A pale layer of blossoms behind the sharper flowers at the tips.
    for (int i = 0; i < 150; ++i) {
        const auto p = sprays[i % 15];
        const bool distant = i < 60;
        const float a = kPi * 2 * hash01(i, 44), r = (distant ? 52 : 37) * hash01(i, 87);
        const float x = p.x() + r * std::cos(a), y = p.y() + r * std::sin(a);
        c.drawLine(p.x(), p.y(), x, y, ink(rgb(0x85384d, .7f), 1.3f));
        SkAutoCanvasRestore flower(&c, true);
        c.translate(x, y);
        c.rotate(360 * hash01(i, 31));
        const float size = 8 + 17 * hash01(i, 55);
        c.scale(size, size * (.63f + hash01(i, 50) * .37f));
        if (distant) {
            c.drawPath(blossom, ink(rgb(0xe48297, .35f)));
            continue;
        }
        const auto tint = mix(rgb(0xc84571), rgb(0xffece1), hash01(i, 60));
        c.drawPath(blossom, wash(radial({0, 0}, 1.f,
            {rgb(0xaa244c), tint, mix(tint, rgb(0xfff5ed), .45f)}, {0, .56f, 1})));
        c.drawPath(stamens, ink(rgb(0xffe5a4)));
    }
}

void fallingPetal(SkCanvas& c, float x, float y, float size, float phase, float alpha, float tint) {
    SkAutoCanvasRestore save(&c, true);
    c.translate(x, y);
    c.rotate(55.f * std::sin(.67f * phase) + phase * 20.f);
    c.scale(size * (.15f + .85f * std::abs(std::cos(phase))), size);
    c.translate(0, .5f);
    const auto rose = mix(rgb(0xc63360, alpha), rgb(0xf67c99, alpha), tint);
    c.drawPath(petal(), wash(linear({-.17f, -.1f}, {.35f, -.96f},
        {rose, mix(rose, rgb(0xffced2, alpha), .54f), rgb(0xffe5d9, alpha)}, {0, .6f, 1})));
    c.drawLine(0, -.05f, -.055f, -.67f, ink(rgb(0xfffbef, alpha * .52f), .048f));
}
} // namespace

void BackgroundMotion::draw(SkCanvas& c, int tMs, float w, float h) const {
    const float unit = std::min(w, h);
    if (kind == Kind::Hanami) {
        if (landscape) paintLandscape(c, w, h, unit);
        branch(c, w, unit);
    }
    const double seconds = (tMs - startMs) * .001 * speed;
    const bool cherry = kind == Kind::Sakura || kind == Kind::Hanami;
    const int count = int(std::round((kind == Kind::Snow ? 85 : 40) * density * std::sqrt(w * h) / unit));
    const float margin = .105f * unit, span = w + 2 * margin;
    const float wind = .024f * unit * std::sin(float(seconds * .64));
    for (int i = 0; i < count; ++i) {
        const float z = hash01(i, 42);
        const float depth = z * z;
        const double travel = seconds * (.032 + depth * .067 + hash01(i, 85) * .018) * unit / h + hash01(i, 95);
        const float u = float(travel - std::floor(travel));
        const float phase = float(seconds * (1.1 + hash01(i, 36)) + hash01(i, 72) * 2 * kPi);
        const float y = (1.12f * u - .06f) * h;
        const float sway = unit * (cherry ? .046f : .024f) * std::sin(phase * .68f) + wind;
        const float start = hash01(i, 76) * span - margin;
        const float rawX = start - (cherry ? .47f * h * u : .09f * h * u);
        const float x = rawX - std::floor((rawX + margin) / span) * span + sway;
        const float alpha = .35f + .45f * z;
        if (cherry) {
            fallingPetal(c, x, y + .008f * unit * std::cos(phase), unit * (.007f + .024f * depth),
                         phase, alpha, hash01(i, 24));
            if (i % 2 == 0) {
                SkAutoCanvasRestore save(&c, true);
                c.translate(w - x, y);
                c.rotate(phase * 12);
                c.drawRect(SkRect::MakeXYWH(0, 0, .006f * unit, .003f * unit),
                           ink(rgb(0xbf8235, .42f + .24f * std::cos(phase))));
            }
        } else if (kind == Kind::Snow) {
            const float r = unit * (.0009f + depth * .0039f);
            if (z > .72f) glow(c, x, y, 2.7f * r, rgb(0xc4e5ff, .32f));
            c.drawCircle(x, y, r, ink(rgb(0xfffaff, alpha)));
        } else {
            const float fy = h - y + std::cos(phase) * unit * .027f;
            const float r = unit * (.001f + depth * .0027f);
            const float light = alpha * (.55f + .45f * std::sin(phase * .93f));
            glow(c, x, fy, r * 7.f, rgb(0xffc443, .33f * light));
            glow(c, x, fy, r * 2.7f, rgb(0xffeb8a, light));
            c.drawCircle(x, fy, r, ink(rgb(0xfffee4, light)));
        }
    }
}
} // namespace subtitle::skia
