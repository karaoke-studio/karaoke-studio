// Decorative layers under the player and the subtitles. Reconstruct each particle
// from the presentation time so seeking and out-of-order exports give the same view.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkVertices.h"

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
void paintLandscape(SkCanvas& c, float w, float h, float unit, bool autumn) {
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
        const auto tone = autumn ? mix(rgb(0xe8a04f), rgb(0x882d25), j / 3.f)
                                 : mix(rgb(0xb192ab), rgb(0x514168), j / 3.f);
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

// A folded maple leaf, also used on the tips of the autumn branches.
void maple(SkCanvas& c, float x, float y, float size, float angle, float fold, float tint, float alpha) {
    static const SkPath leaf = [] {
        SkPathBuilder blades;
        constexpr float radii[] = {.51f, .81f, .94f, 1.18f, .94f, .81f, .51f};
        blades.moveTo(0, .1f);
        for (int j = 0; j < 7; ++j) {
            const float a = (j - 3) * .63f - kPi / 2;
            for (float side : {-1.f, 1.f}) {
                if (side > 0) blades.lineTo(polar({}, radii[j], a));
                blades.lineTo(polar({}, radii[j] * .60f, a + side * .16f));
                blades.lineTo(polar({}, radii[j] * .65f, a + side * .22f));
                blades.lineTo(polar({}, radii[j] * .32f, a + side * .29f));
            }
        }
        return blades.close().detach();
    }();
    SkAutoCanvasRestore save(&c, true);
    c.translate(x, y);
    c.rotate(angle);
    c.scale(size * fold, size);
    const auto red = mix(rgb(0xa32123, alpha), rgb(0xeb5620, alpha), tint);
    const auto gold = mix(rgb(0xff6e24, alpha), rgb(0xffda58, alpha), tint);
    c.drawPath(leaf, wash(linear({-.7f, .18f}, {.7f, -.8f}, {red, gold}, {0, 1})));
    c.drawLine(0, 0, .09f, .69f, ink(red, .05f));
    for (int j = -2; j <= 2; ++j)
        c.drawLine({}, polar({}, .83f - .15f * std::abs(j), j * .63f - kPi / 2),
                   ink(rgb(0xffeb8e, alpha * .61f), .024f));
}

void mapleCanopy(SkCanvas& c, float w, float unit) {
    SkAutoCanvasRestore save(&c, true);
    c.translate(w, 0);
    c.scale(unit, unit);
    SkPathBuilder limb;
    limb.moveTo(.02f, .02f).quadTo(-.14f, .13f, -.41f, .044f)
        .quadTo(-.16f, .104f, .02f, -.012f).close();
    c.drawPath(limb.detach(), ink(rgb(0x6c2824)));
    for (int i = 0; i < 24; ++i) {
        const float u = hash01(i, 68), x = -.37f * u, y = .037f + .135f * u - .13f * u * u;
        const float tipX = x - hash01(i, 71) * .18f;
        const float tipY = y + (hash01(i, 58) - .44f) * .24f;
        c.drawLine(x, y, tipX, tipY, ink(rgb(0x803424), .002f));
        for (int j = 0; j < 6; ++j) {
            const int n = i * 6 + j;
            const float a = 6.28f * hash01(n, 82);
            const float r = .014f + .036f * hash01(n, 93);
            const float xx = tipX + r * std::cos(a), yy = tipY + r * std::sin(a);
            c.drawLine(tipX, tipY, xx, yy, ink(rgb(0xad4624), .0012f));
            maple(c, xx, yy, .013f + hash01(n, 18) * .021f, a * 57.3f + 90.f,
                  .56f + .44f * hash01(n, 5), hash01(n, 47), i < 10 ? .53f : .95f);
        }
    }
}

// Night skies are transparent tints on the user's colour. On top of media
// only the water's edge or the pine silhouettes are drawn.
void night(SkCanvas& c, float w, float h, float unit, bool winter, bool landscape) {
    const float shore = h - unit * .092f;
    if (landscape) {
        c.drawPaint(wash(linear({0, 0}, {0, h}, {rgb(0x09102d, .55f), rgb(0x10183b, .06f),
            rgb(winter ? 0x7296dc : 0x218879, .54f), rgb(0x081130, .46f)}, {0, .5f, .91f, 1})));
        const float mx = w * (winter ? .81f : (w < h ? .095f : .195f)), my = .138f * unit;
        glow(c, mx, my, unit * .32f, rgb(winter ? 0x91c7ff : 0xa8ffce, .22f));
        for (int i = 0; i < 140; ++i) {
            const float x = w * hash01(i, 114), y = shore * hash01(i, 116);
            c.drawCircle(x, y, unit * (.0004f + .0011f * hash01(i, 91)), ink(rgb(0xe7f4ff, .54f)));
        }
        SkAutoCanvasRestore saved(&c, true);
        c.translate(mx, my);
        c.scale(unit, unit);
        c.rotate(-32);
        SkPathBuilder moon;
        moon.moveTo(0, -.049f).cubicTo(-.066f, -.049f, -.066f, .049f, 0, .049f)
            .cubicTo(-.034f, .038f, -.034f, -.038f, 0, -.049f).close();
        c.drawPath(moon.detach(), ink(rgb(winter ? 0xe3f3ff : 0xfff4cb, .95f)));
    }
    if (landscape) {
        for (int j = 0; j < 3; ++j) {
            SkPathBuilder ridge;
            ridge.moveTo(0, shore);
            const float ridgeHeight = (winter ? .138f : .068f) * (1.f - .3f * j);
            for (int k = 0; k <= 240; ++k) {
                const float u = k / 240.f, x = u * w / unit;
                const float height = .72f + .33f * smoothNoise(10 * x, 25 + j)
                    + .15f * smoothNoise(41 * x, 55 + j) + .055f * smoothNoise(136 * x, 5 + j);
                ridge.lineTo(u * w, shore - unit * ridgeHeight * height);
            }
            ridge.lineTo(w, shore).close();
            const auto snow = mix(rgb(0xcde8ff), rgb(0x355481), j * .5f);
            c.drawPath(ridge.detach(), wash(linear({0, shore - unit * ridgeHeight}, {0, shore},
                {winter ? snow : rgb(0x135353), rgb(winter ? 0x1d325a : 0x081f2c)},
                {0, 1})));
        }
        for (int i = 0; i < 150; ++i) {
            const float x = w * hash01(i, 212), y = shore + unit * .09f * hash01(i, 158);
            const float r = unit * (.004f + .057f * hash01(i, 66));
            c.drawLine(x - r, y, x + r, y, ink(rgb(winter ? 0xaad1ff : 0x8edbbb, .17f), .0012f * unit));
        }
    }
    for (int side = 0; side < 2; ++side) {
        SkAutoCanvasRestore edge(&c, true);
        c.translate(side * w, h);
        c.scale((side ? -1.f : 1.f) * unit, -unit);
        const auto dark = rgb(winter ? 0x081734 : 0x041d25, landscape ? .94f : .66f);
        for (int i = 0; i < 64; ++i) {
            const int seed = side * 64 + i;
            const float x = hash01(seed, 32) * .39f;
            const float size = (.06f + .166f * hash01(seed, 884)) * (1.f - x * 2.4f);
            if (winter) {
                SkPathBuilder pine;
                for (int j = 0; j < 5; ++j) {
                    float y = size * (.13f * j - .06f), r = size * (.19f - .025f * j);
                    pine.moveTo(x - r, y).lineTo(x, y + size * .53f).lineTo(x + r, y).close();
                }
                c.drawPath(pine.detach(), ink(dark));
            } else {
                const float dx = (hash01(seed, 64) - .4f) * size * .54f;
                SkPathBuilder reed;
                reed.moveTo(x - .003f, 0).quadTo(x, size * .78f, x + dx, size)
                    .quadTo(x + .006f, size * .78f, x + .004f, 0).close();
                c.drawPath(reed.detach(), ink(dark));
                if (i % 4 == 0) c.drawLine(x + dx, size, x + dx * 1.38f, size * 1.18f, ink(dark, .008f));
            }
        }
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

void rain(SkCanvas& c, float w, float h, float unit, double seconds, float amount) {
    // The last part of each drop's lifetime is the ripple at its point of impact.
    forEachParticle(int(136 * amount), seconds, 1.28f * h / unit, .28f, 28, [&](Particle p) {
        const float z = hash01(p.seed, 83);
        const float endX = hash01(p.seed, 56) * (w + h * .13f) - h * .13f;
        const float endY = h - .185f * unit * hash01(p.seed, 47);
        const float stroke = unit * (.00055f + .001f * z);
        if (p.age < .74f) {
            const float fall = (1.f - p.age / .74f) * (endY + unit * .06f);
            const float x = endX + .13f * fall, y = endY - fall;
            const float length = unit * (.014f + .046f * z);
            c.drawLine(x, y, x + .13f * length, y - length, ink(rgb(0xbfe5ff, .09f + .31f * z), stroke));
        } else {
            const float u = (p.age - .74f) / .26f;
            const float r = unit * (.002f + .024f * std::sqrt(u)) * (.52f + .48f * z);
            c.drawOval(SkRect::MakeLTRB(endX - r, endY - .19f * r, endX + r, endY + .19f * r),
                       ink(rgb(0xcdedff, .42f * (1.f - u)), stroke));
        }
    });
}

void meteors(SkCanvas& c, float w, float h, float unit, double seconds, float amount) {
    for (int i = 0; i < int(88 * amount); ++i) {
        const float x = hash01(i, 41) * w, y = hash01(i, 42) * h;
        const float light = .5f + .43f * std::sin(float(seconds * (1 + hash01(i, 52))) + 13.f * i);
        const float r = (.0006f + hash01(i, 56) * .00125f) * unit;
        c.drawCircle(x, y, r, ink(rgb(0xf4faff, light)));
        if (i % 9 == 0) {
            glow(c, x, y, 8 * r, rgb(0x91beff, light * .5f));
            c.drawLine(x, y - 5*r, x, y + 5*r, ink(rgb(0xd4f8ff, light), r * .6f));
            c.drawLine(x - 3*r, y, x + 3*r, y, ink(rgb(0xd4f8ff, light), r * .6f));
        }
    }
    forEachParticle(std::max(1, int(4 * amount)), seconds, 3.95f, .28f, 713, [&](Particle p) {
        const float t = p.age * 3.2f;
        if (t >= 1.f) return;
        const float length = unit * (.105f + .18f * hash01(p.seed, 18));
        const float x = w * hash01(p.seed, 1) + (.5f - t) * length * 2;
        const float y = h * (.02f + .69f * hash01(p.seed, 2)) + t * length;
        const float light = std::sin(kPi * t);
        const float thick = unit * .0017f * light;
        const SkPoint tail{x + length, y - length * .5f};
        SkPathBuilder trail;
        trail.moveTo(x, y - thick).lineTo(tail).lineTo(x, y + thick).close();
        c.drawPath(trail.detach(), wash(linear({x, y}, tail, {rgb(0xffffff, light), rgb(0x8eeaff, light * .78f),
            rgb(0xb393ff, 0)}, {0, .26f, 1})));
        glow(c, x, y, unit * .017f, rgb(0x83cbff, light));
        c.drawCircle(x, y, 1.38f * thick, ink(rgb(0xffffff, light)));
    });
}

void lanterns(SkCanvas& c, float w, float h, float unit, double seconds, float amount) {
    static const auto paper = SkPathBuilder().moveTo(-.42f, -.49f).quadTo(0, -.68f, .42f, -.49f)
        .quadTo(.52f, .01f, .26f, .54f).quadTo(0, .65f, -.26f, .54f)
        .quadTo(-.52f, .01f, -.42f, -.49f).close().detach();
    forEachParticle(int(29 * amount), seconds, 17.f * h / unit, .38f, 509, [&](Particle p) {
        const float z = hash01(p.seed, 60);
        const float phase = float(seconds * .74) + 8 * z;
        const float x = w * hash01(p.seed, 5) + (.045f * std::sin(phase) + .16f * (p.age - .5f)) * unit;
        const float y = h - p.age * (h + .21f * unit) + .11f * unit;
        const float r = unit * (.006f + z * z * .041f);
        const float flicker = .91f + .08f * std::cos(phase * 5);
        const float alpha = (.41f + .56f * z) * std::clamp((p.age - .07f) * 11.f, 0.f, 1.f);
        glow(c, x, y, r * 2.f, rgb(0xff6c16, .45f * alpha * flicker));
        SkAutoCanvasRestore saved(&c, true);
        c.translate(x, y);
        c.scale(r, r);
        c.rotate(10.f * std::cos(phase));
        c.drawPath(paper, wash(radial({0, .43f}, 1.08f, {rgb(0xfff3c7, alpha), rgb(0xffad36, alpha),
            rgb(0xf44423, alpha)}, {0, .48f * flicker, 1})));
        c.drawLine(-.24f, -.52f, -.13f, .54f, ink(rgb(0xfff6b3, .38f * alpha), .041f));
        c.drawLine(.24f, -.52f, .13f, .54f, ink(rgb(0xd94715, .41f * alpha), .046f));
        c.drawOval(SkRect::MakeLTRB(-.25f, .47f, .25f, .6f), ink(rgb(0xfff7cc, alpha * flicker)));
    });
}

void bokeh(SkCanvas& c, float w, float h, float unit, double seconds, float amount) {
    constexpr unsigned hues[] = {0xffde90, 0xffb1a6, 0xb3f9ff, 0xd1c3ff};
    forEachParticle(int(54 * amount), seconds, 13.f, .38f, 570, [&](Particle p) {
        const float z = hash01(p.seed, 26);
        const float x = w * hash01(p.seed, 25) + unit * .065f * std::sin(p.age * 5 + 6 * z);
        const float y = h * hash01(p.seed, 27) - unit * .27f * (p.age - .5f);
        const float r = unit * (.003f + z * z * .068f);
        const float alpha = std::sin(p.age * kPi) * (.48f - .31f * z);
        const auto tint = hues[p.seed % 4];
        c.drawCircle(x, y, r, wash(radial({x, y}, r, {rgb(tint, .45f * alpha), rgb(tint, .62f * alpha),
            rgb(tint, alpha), rgb(tint, 0)}, {0, .66f, .88f, 1})));
    });
}

// Sample a curtain along its luminous lower edge. Each strip fades towards
// the sky and is bent by the same slow wind, with finer ripples down the fold.
void aurora(SkCanvas& c, float w, float h, float unit, double seconds, float density) {
    constexpr int n = 256;
    SkPoint points[2 * (n + 1)];
    SkColor colors[2 * (n + 1)];
    for (int j = 0; j < 3; ++j) {
        const float phase = float(.32 * seconds) + j * 2.f;
        for (int band = 0; band < 2; ++band) {
            for (int i = 0; i <= n; ++i) {
                // Extend past both edges so the slanted outermost rays don't get cut off.
                const float u = 1.2f * float(i) / n - .1f, x = u * w;
                const float wave = u * 6.f + phase;
                const float fold = .5f + .5f * std::sin(wave * 1.41f + 1.9f * std::sin(wave));
                const float y = unit * (.081f + j * .09f + .17f * fold + .048f * std::sin(2.7f * wave - phase));
                const float intensity = .6f + .4f * smoothNoise(95 * density * u + 2 * phase, 37 + j);
                const float a = std::min(.82f, (.18f + density * .25f) * intensity);
                const auto hue = mix(rgb(j == 0 ? 0x8280f7 : 0x6caaff), rgb(0x50ffd9), fold);
                const float reach = band == 0 ? -.38f : .055f;
                points[2*i] = {x, y};
                points[2*i+1] = {x + unit * reach * .22f, y + unit * reach};
                colors[2*i] = withAlpha(hue, a).toSkColor();
                colors[2*i+1] = withAlpha(hue, 0).toSkColor();
            }
            c.drawVertices(SkVertices::MakeCopy(SkVertices::kTriangleStrip_VertexMode, 2 * (n + 1),
                           points, nullptr, colors), SkBlendMode::kDst, SkPaint());
        }
    }
}
} // namespace

void BackgroundMotion::draw(SkCanvas& c, int tMs, float w, float h) const {
    const float unit = std::min(w, h);
    if (scenery == Scenery::Hanami || scenery == Scenery::Autumn) {
        if (landscape) paintLandscape(c, w, h, unit, scenery == Scenery::Autumn);
        if (scenery == Scenery::Autumn) mapleCanopy(c, w, unit);
        else branch(c, w, unit);
    } else if (scenery == Scenery::Alpine || scenery == Scenery::Wetland) {
        night(c, w, h, unit, scenery == Scenery::Alpine, landscape);
    }
    const double seconds = (tMs - startMs) * .001 * speed;
    const float amount = density * std::sqrt(w * h) / unit;
    switch (kind) {
    case Kind::Still: return;
    case Kind::Rain: return rain(c, w, h, unit, seconds, amount);
    case Kind::Meteors: return meteors(c, w, h, unit, seconds, amount);
    case Kind::Lanterns: return lanterns(c, w, h, unit, seconds, amount);
    case Kind::Bokeh: return bokeh(c, w, h, unit, seconds, amount);
    case Kind::Aurora: return aurora(c, w, h, unit, seconds, density);
    case Kind::Maple: case Kind::Sakura: case Kind::Snow: case Kind::Fireflies: break;
    }
    const bool leaves = kind == Kind::Sakura || kind == Kind::Maple;
    const int count = int(std::round((kind == Kind::Snow ? 85 : kind == Kind::Maple ? 23 : 40) * amount));
    const float margin = .105f * unit, span = w + 2 * margin;
    const float wind = .024f * unit * std::sin(float(seconds * .64));
    for (int i = 0; i < count; ++i) {
        const float z = hash01(i, 42);
        const float depth = z * z;
        const double travel = seconds * (.032 + depth * .067 + hash01(i, 85) * .018) * unit / h + hash01(i, 95);
        const float u = float(travel - std::floor(travel));
        const float phase = float(seconds * (1.1 + hash01(i, 36)) + hash01(i, 72) * 2 * kPi);
        const float y = (1.12f * u - .06f) * h;
        const float sway = unit * (leaves ? .046f : .024f) * std::sin(phase * .68f) + wind;
        const float start = hash01(i, 76) * span - margin;
        const float rawX = start - (leaves ? .47f * h * u : .09f * h * u);
        const float x = rawX - std::floor((rawX + margin) / span) * span + sway;
        const float alpha = .35f + .45f * z;
        if (kind == Kind::Maple) {
            maple(c, x, y, unit * (.008f + .023f * depth), phase * 28.f + 45.f * std::sin(phase * .72f),
                  .14f + .85f * std::abs(std::cos(phase)), hash01(i, 24), alpha);
        } else if (kind == Kind::Sakura) {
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
