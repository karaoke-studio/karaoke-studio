// Static illustrations behind the player. One thousand units on the short edge:
// small details keep their proportions and the horizon follows the aspect ratio.
#include "visualizer_scenery.h"

#include <algorithm>
#include <cmath>

namespace subtitle::skia::backdrop {
namespace {
using namespace viz;

void stars(SkCanvas& c, float w, float h, int count) {
    for (int i = 0; i < count; ++i) {
        const float x = w * hash01(i, 301), y = h * hash01(i, 303);
        const float z = hash01(i, 305);
        const float r = .6f + 1.8f * z * z;
        const auto tone = mix(rgb(0x97cbff), rgb(0xffdfcf), hash01(i, 309));
        if (z > .966f) {
            glow(c, x, y, 14, withAlpha(tone, .45f));
            c.drawLine(x, y - 8, x, y + 8, ink(withAlpha(tone, .6f), 1));
            c.drawLine(x - 6, y, x + 6, y, ink(withAlpha(tone, .6f), 1));
        }
        c.drawCircle(x, y, r, ink(withAlpha(tone, .25f + .74f * z)));
    }
}

void birds(SkCanvas& c, float x, float y, SkColor4f color) {
    static const SkPath wings = SkPathBuilder().moveTo(-28, -8)
        .quadTo(-9, -10, 0, 0).quadTo(11, -12, 27, -11)
        .quadTo(10, -8, 1, 5).quadTo(-10, -5, -28, -8).close().detach();
    for (int i = 0; i < 7; ++i) {
        SkAutoCanvasRestore save(&c, true);
        c.translate(x + i * 42.f, y + std::abs(i - 3) * 23.f + hash01(i, 3) * 25.f);
        const float size = .33f + .6f * hash01(i, 7);
        c.scale(size, size);
        c.rotate(-24 + 43 * hash01(i, 5));
        c.drawPath(wings, ink(color));
    }
}

void sunset(SkCanvas& c, float w, float h) {
    const float x = .74f * w, horizon = h * .68f;
    c.drawPaint(wash(linear({0, 0}, {0, horizon},
        {rgb(0x413f79, .95f), rgb(0xbc7b9a, .7f), rgb(0xff9466, .86f), rgb(0xffdd97)},
        {0, .48f, .84f, 1})));
    glow(c, x, horizon - 80, 565, rgb(0xffae5a, .83f));
    glow(c, x, horizon - 65, 226, rgb(0xffef9d, .94f));
    c.drawCircle(x, horizon - 64, 103, ink(rgb(0xfff5bc)));
    for (int i = 0; i < 26; ++i) {
        const float a = hash01(i, 7) * w, b = hash01(i, 11) * horizon;
        const float length = 35 + hash01(i, 9) * 223;
        const auto color = rgb(0xffccb5, .08f + .22f * b / horizon);
        c.drawPath(SkPathBuilder().moveTo(a - length, b).quadTo(a, b - 11, a + length, b)
                   .quadTo(a - 42, b + 4, a - length, b).close().detach(), ink(color));
    }
    birds(c, .085f * w, horizon - 293, rgb(0x482f54, .82f));
    for (int layer = 0; layer < 3; ++layer) {
        SkPathBuilder ridge;
        ridge.moveTo(0, horizon);
        for (int i = 0; i <= 200; ++i) {
            const float u = i / 200.f;
            const float coast = std::max(.52f - u - .11f * layer, u - .84f - .06f * layer);
            const float elevation = 380 * coast + 30 * smoothNoise(17 * u, 12 + layer)
                + 7 * smoothNoise(82 * u, 19 + layer);
            ridge.lineTo(w * u, horizon - std::max(0.f, elevation));
        }
        ridge.lineTo(w, horizon).close();
        c.drawPath(ridge.detach(), ink(mix(rgb(0xa35267), rgb(0x402f57), layer * .5f)));
    }
    c.drawRect(SkRect::MakeLTRB(0, horizon, w, h), wash(linear({0, horizon}, {0, h},
        {rgb(0xe68771), rgb(0xad5971), rgb(0x403456)}, {0, .25f, 1})));
    for (int i = 0; i < 275; ++i) {
        const float z = hash01(i, 26);
        const float y = horizon + z * z * (h - horizon);
        const bool gold = i < 135;
        const float a = gold ? x + (hash01(i, 21) - .5f) * (174 + 265 * z) : w * hash01(i, 21);
        const float dx = (6 + 37 * hash01(i, 23)) * (.6f + 1.7f * z);
        c.drawLine(a - dx, y, a + dx, y, ink(gold ? rgb(0xffdf86, .77f - .56f * z)
                                                   : rgb(0xffc9ac, .17f), .9f + 2.3f * z));
    }
    SkAutoCanvasRestore save(&c, true);
    c.translate(x - 208, horizon + 33);
    c.drawPath(SkPathBuilder().moveTo(-35, -7).lineTo(39, -7).lineTo(23, 1).lineTo(-26, 1).close()
               .moveTo(-3, -94).quadTo(-9, -42, -33, -13).lineTo(-3, -13).close()
               .moveTo(1, -84).lineTo(35, -11).lineTo(1, -13).close().detach(), ink(rgb(0x593451)));
    c.drawPath(SkPathBuilder().moveTo(-30, 6).lineTo(30, 6).lineTo(2, 43).close().detach(),
               ink(rgb(0x572f51, .3f)));
}

void city(SkCanvas& c, float w, float h) {
    const float skyline = h * .87f;
    c.drawPaint(wash(linear({0, 0}, {0, skyline}, {rgb(0x0c1032, .84f), rgb(0x242560, .76f),
                     rgb(0x794488), rgb(0xff806e)}, {0, .53f, .8f, 1})));
    glow(c, w * .2f, skyline, 550, rgb(0x319ff4, .92f));
    stars(c, w, h * .52f, 108);
    const float moon = w - 192;
    glow(c, moon, 155, 175, rgb(0xec8ee4, .45f));
    c.drawCircle(moon, 155, 56, ink(rgb(0xffc5ea, .92f)));
    // Recessed office windows are batched by colour, including the unlit gaps.
    for (int layer = 0; layer < 3; ++layer) {
        const float step = 32 + layer * 31.f;
        SkPathBuilder windows[3];
        for (int i = 0; i * step < w; ++i) {
            const int id = i + 131 * layer;
            const float x = i * step, side = std::abs(2 * x / w - 1);
            const float tower = hash01(id, 11) * (160 + 456 * side * side);
            const float y = skyline - tower * (.55f + layer * .16f) - 34 + layer * 21.f;
            const auto body = mix(rgb(0x56417c), rgb(0x101331), layer * .5f);
            const auto neon = i % 3 ? rgb(0x54cbfa) : rgb(0xff65be);
            c.drawRect(SkRect::MakeXYWH(x, y, step - 2, h - y), ink(body));
            c.drawRect(SkRect::MakeXYWH(x + 6, y - 9, step * .48f, 9), ink(body));
            if (i % 3 == 1) {
                c.drawLine(x + 10, y, x + 10, y - 81, ink(body, 3));
                glow(c, x + 10, y - 81, 16, rgb(0xff3f65, .7f));
                c.drawCircle(x + 10, y - 81, 2.5f, ink(rgb(0xff97af)));
            }
            if (layer == 0) continue;
            if (tower > 250) {
                c.drawLine(x + 3, y, x + 3, y + 148, ink(withAlpha(neon, .17f), 10));
                c.drawLine(x + 3, y, x + 3, y + 148, ink(neon, 2));
            }
            const int cols = layer == 1 ? 4 : 6;
            const float dx = (step - 12) / cols;
            for (int row = 0; y + row * 13 + 10 < h; ++row) {
                for (int k = 0; k < cols; ++k) {
                    const float light = hash01(id * 500 + row * cols + k, 73);
                    if (light < .56f) continue;
                    windows[light < .75f ? 0 : light < .92f ? 1 : 2].addRect(
                        SkRect::MakeXYWH(x + 7 + k * dx, y + row * 13 + 8, dx * .56f, 5));
                }
            }
        }
        c.drawPath(windows[0].detach(), ink(rgb(0x5880e8, .45f)));
        c.drawPath(windows[1].detach(), ink(rgb(0x57e6fe, .7f)));
        c.drawPath(windows[2].detach(), ink(rgb(0xff9586, .83f)));
    }
    c.drawRect(SkRect::MakeLTRB(0, skyline - 70, w, h),
               wash(linear({0, skyline - 70}, {0, h}, {rgb(0x080923, 0), rgb(0x080923)}, {0, 1})));
    for (int i = 0; i < 6; ++i) {
        const auto lane = SkPathBuilder().moveTo(-10, h - 115 + i * 8)
            .cubicTo(.45f * w, h - 207, .58f * w, h + 106, w + 10, h - 186 + i * 14).detach();
        const auto light = i < 3 ? rgb(0xff2d98) : rgb(0x4ddafa);
        c.drawPath(lane, ink(withAlpha(light, .11f), 17));
        c.drawPath(lane, ink(withAlpha(light, .8f), 2 + i % 3));
    }
}

void cosmos(SkCanvas& c, float w, float h) {
    c.drawPaint(wash(linear({0, 0}, {w * .25f, h},
        {rgb(0x060924, .84f), rgb(0x272252, .69f), rgb(0x0e112a, .93f)}, {0, .55f, 1})));
    for (int i = 0; i < 64; ++i) {
        const float u = hash01(i, 81);
        const float y = h * (.96f - u) + (hash01(i, 84) - .5f) * 325.f;
        const auto tint = mix(rgb(0x278be6), rgb(0xd56edb), hash01(i, 91));
        glow(c, w * u, y, 37 + hash01(i, 82) * 257, withAlpha(tint, .14f));
    }
    stars(c, w, h, 445);
    SkAutoCanvasRestore save(&c, true);
    c.translate(w - 257, 205);
    c.rotate(-23);
    for (float r : {465.f, 513.f, 1037.f}) {
        c.drawCircle(0, 0, r, ink(rgb(0xc3c7ff, .25f), 1));
        const auto p = polar({0, 0}, r, r * .001f + 2.26f);
        c.drawCircle(p.x(), p.y(), 5, ink(rgb(0xf0ebff, .85f)));
    }
    glow(c, 0, 0, 305, rgb(0x8c5fff, .7f));
    const auto rings = [&](float angle) {
        for (int i = 0; i < 11; ++i) {
            const float a = 180 + i * 8.f, b = a * .21f;
            c.drawArc(SkRect::MakeLTRB(-a, -b, a, b), angle, 180, false,
                      ink(rgb(i < 4 ? 0xffccbf : 0xbac1ff, i % 3 ? .72f : .34f), i % 4 ? 2 : 6));
        }
    };
    rings(180);
    c.drawCircle(0, 0, 115, wash(radial({-71, -95}, 217,
        {rgb(0xfff6d5), rgb(0xf8a0c1), rgb(0xa559bc), rgb(0x442774), rgb(0x150f3c)},
        {0, .19f, .4f, .62f, 1})));
    c.drawCircle(0, 0, 115, ink(rgb(0xffd7cd, .62f), 1.5f));
    rings(0);
    c.drawCircle(-326, 32, 22, wash(radial({-340, 18}, 39,
        {rgb(0xffebea), rgb(0x9e9ce6), rgb(0x35265b)}, {0, .4f, 1})));
}

void mountains(SkCanvas& c, float w, float h) {
    c.drawPaint(wash(linear({0, 0}, {0, h}, {rgb(0xc3cfc8, .53f), rgb(0xfffdf4, .82f),
                     rgb(0xe6e2d6, .77f), rgb(0xadbfbc, .75f)}, {0, .4f, .8f, 1})));
    c.drawCircle(w - 233, 179, 78, ink(rgb(0xcf4936, .88f)));
    birds(c, w - 441, 148, rgb(0x283735, .92f));
    // Ink washes fade into a band of river mist below each ridge.
    for (int layer = 0; layer < 5; ++layer) {
        const float base = h * (.63f + .081f * layer);
        const auto color = mix(rgb(0x829d99), rgb(0x102f34), layer * .25f);
        SkPathBuilder path;
        path.moveTo(0, base);
        for (int i = 0; i <= 480; ++i) {
            const float u = i / 480.f, x = u * w;
            const float side = std::abs(u * 2 - 1);
            const float profile = .73f + .5f * smoothNoise(x / 121, 55 + layer)
                + .15f * smoothNoise(x / 39, 99 + layer) + .04f * smoothNoise(x / 7, 39 + layer);
            const float elevation = 27 + (237 - layer * 24) * side * side + 48 * (4 - layer);
            const float y = base - profile * elevation + hash01(i, layer) * 5;
            path.lineTo(x, y);
            if (layer >= 2 && y < base - 63 && hash01(i, 68) > .62f) {
                const float tip = y - 7 - 15 * hash01(i, 56);
                path.lineTo(x + 1, tip).lineTo(x + 4, y);
            }
        }
        path.lineTo(w, base).close();
        c.drawPath(path.detach(), wash(linear({0, base - 224}, {0, base},
            {withAlpha(color, .38f + .14f * layer), withAlpha(color, .12f + .11f * layer),
             rgb(0xf5f1e9, .22f)}, {0, .74f, 1})));
    }
    for (int i = 0; i < 57; ++i) {
        const float x = hash01(i, 111) * w, y = h * (.58f + hash01(i, 12) * .42f);
        c.drawOval(SkRect::MakeXYWH(x - 144, y, hash01(i, 64) * 393, 5),
                   ink(rgb(0xfffdf3, .37f)));
    }
    SkAutoCanvasRestore save(&c, true);
    c.translate(.66f * w, .89f * h);
    c.drawOval(SkRect::MakeXYWH(-70, 4, 140, 4), ink(rgb(0x355555, .24f)));
    c.drawPath(SkPathBuilder().moveTo(-67, -13).quadTo(-9, 1, 65, -14)
               .lineTo(48, -2).quadTo(-14, 5, -54, -4).close()
               .moveTo(-34, -9).quadTo(-30, -42, 6, -27).lineTo(16, -8).close().detach(), ink(rgb(0x203a37)));
    c.drawLine(34, -10, 28, -39, ink(rgb(0x152729), 5));
    c.drawLine(24, -33, 56, 7, ink(rgb(0x152729), 2));
    c.drawPath(SkPathBuilder().moveTo(17, -36).lineTo(28, -45).lineTo(40, -39).close().detach(),
               ink(rgb(0x8f402c)));
}

void synth(SkCanvas& c, float w, float h) {
    const float x = .5f * w, y = .69f * h;
    c.drawPaint(wash(linear({0, 0}, {0, y},
        {rgb(0x10062a, .8f), rgb(0x471271, .86f), rgb(0xee428e)}, {0, .62f, 1})));
    stars(c, w, y, 158);
    glow(c, x, y - 128, 484, rgb(0xff427d, .75f));
    {
        SkAutoCanvasRestore sun(&c, true);
        c.clipPath(SkPathBuilder().addCircle(x, y - 149, 212).detach(), true);
        const auto heat = wash(linear({x, y - 361}, {x, y},
            {rgb(0xffed76), rgb(0xff7643), rgb(0xfa1685)}, {0, .43f, 1}));
        c.drawRect(SkRect::MakeLTRB(x - 216, y - 361, x + 216, y - 231), heat);
        for (int i = 0; i < 10; ++i)
            c.drawRect(SkRect::MakeXYWH(x - 216, y - 229 + i * 24.f, 432, 22 - i * 1.7f), heat);
    }
    for (int j = 0; j < 3; ++j) {
        SkPathBuilder path, wire;
        path.moveTo(0, y);
        for (int i = 0; i <= 36; ++i) {
            const float a = w * i / 36, edge = std::abs(a - x) / x;
            const float altitude = (32 + edge * (267 - j * 55)) * (.59f + .68f * hash01(i, 57 + j));
            path.lineTo(a, y - altitude);
            if (i == 0) wire.moveTo(a, y - altitude);
            else wire.lineTo(a, y - altitude);
            if (j == 2) {
                const float b = x + (a - x) * 1.36f;
                c.drawLine(a, y - altitude, b, y, ink(rgb(0x8944f2, .7f), 1));
            }
        }
        c.drawPath(path.lineTo(w, y).close().detach(), ink(rgb(0x160d3a, j == 2 ? .68f : .75f)));
        c.drawPath(wire.detach(), ink(rgb(0xb962fa, .78f), 2));
    }
    c.drawRect(SkRect::MakeLTRB(0, y, w, h), wash(linear({0, y}, {0, h},
        {rgb(0x731883), rgb(0x270a4e), rgb(0x100825)}, {0, .15f, 1})));
    const auto grid = ink(rgb(0x6160ff, .86f), 1.6f);
    for (int i = -30; i <= 30; ++i)
        c.drawLine(x + i * 43, y, x + i * 162, h, grid);
    for (int i = 0; i < 14; ++i) {
        const float row = y + (h - y) * std::pow(i / 14.f, 2.55f);
        c.drawLine(0, row, w, row, grid);
    }
    c.drawLine(0, y, w, y, ink(rgb(0xff87e1), 3));
}

void ocean(SkCanvas& c, float w, float h) {
    const float light = .67f * w;
    c.drawPaint(wash(linear({0, 0}, {0, h},
        {rgb(0x58dccf, .96f), rgb(0x097e94, .86f), rgb(0x073750, .72f), rgb(0x011831, .95f)},
        {0, .18f, .6f, 1})));
    glow(c, light, -43, 620, rgb(0xb8fff0, .74f));
    for (int i = 0; i < 29; ++i) {
        const float u = hash01(i, 19) - .5f, a = light + 544 * u;
        const float end = (.3f + hash01(i, 41) * .56f) * h;
        const float b = a + (u - .23f) * end;
        const float width = 3 + 44 * hash01(i, 33);
        c.drawPath(SkPathBuilder().moveTo(a, 0).lineTo(b, end).lineTo(b + width * 2, end)
                   .lineTo(a + width, 0).close().detach(), wash(linear({0, 0}, {0, end},
                   {rgb(0xc3fffd, .21f), rgb(0x93f7fe, 0)}, {0, 1})));
    }
    for (int i = 0; i < 145; ++i) {
        const float x = hash01(i, 123) * w, y = hash01(i, 45) * h, z = hash01(i, 65);
        c.drawCircle(x, y, 1 + 2 * z, ink(rgb(0xa3edff, .16f + .48f * z)));
        if (z > .92f) {
            c.drawCircle(x - 3, y + 4, 7, ink(rgb(0xc2ffff, .44f), 1));
            glow(c, x, y, 18, rgb(0x95f9ff, .22f));
        }
        c.drawOval(SkRect::MakeXYWH(x - 55, z * z * 67, hash01(i, 13) * 172, z * 6),
                   ink(rgb(0xebfffb, .38f - .29f * z)));
    }
    const auto fish = SkPathBuilder().moveTo(-26, 0).lineTo(-31, -12).lineTo(-14, -2)
        .quadTo(9, -17, 28, -1).quadTo(13, 12, -14, 2).lineTo(-31, 11).close().detach();
    for (int i = 0; i < 32; ++i) {
        SkAutoCanvasRestore save(&c, true);
        const float u = hash01(i, 84), size = .18f + hash01(i, 52) * .77f;
        c.translate(w * (.52f + .51f * u), h * (.78f - u * .21f) + hash01(i, 23) * 123);
        c.scale(size, size);
        c.rotate(-21 + hash01(i, 3) * 12);
        c.drawPath(fish, ink(rgb(0x02152b, .55f + .43f * size)));
        c.drawPath(SkPathBuilder().moveTo(-14, -2).quadTo(9, -17, 28, -1).detach(),
                   ink(rgb(0x8eedeb, .42f), 1.8f));
    }
    for (int i = 0; i < 46; ++i) {
        const float a = hash01(i, 72), x = i % 2 ? a * 258 - 12 : w - a * 159;
        const float length = (1 - a * .78f) * (93 + hash01(i, 55) * 312);
        c.drawPath(SkPathBuilder().moveTo(x, h)
                   .cubicTo(x + 63, h - length * .3f, x - 42, h - length * .55f, x + 13, h - length)
                   .cubicTo(x - 16, h - length * .56f, x + 80, h - length * .42f, x + 21, h).close().detach(),
                   ink(rgb(i % 3 ? 0x021124 : 0x035061, .69f)));
    }
}

void washi(SkCanvas& c, float w, float h) {
    c.drawPaint(wash(linear({0, 0}, {w, h},
        {rgb(0x0f1d3c, .84f), rgb(0x20506b, .65f), rgb(0x101830, .91f)}, {0, .54f, 1})));
    const auto foil = wash(linear({w - 344, 31}, {w - 125, 255},
        {rgb(0xab743b), rgb(0xffe1a1), rgb(0xc48b41)}, {0, .45f, 1}));
    c.drawCircle(w - 236, 145, 106, foil);
    c.drawCircle(w - 236, 145, 114, ink(rgb(0xf9d393, .85f), 1.5f));
    for (int i = 0; i < 12; ++i) {
        const float x = i < 6 ? w - 322 : 81, y = i < 6 ? 173 : 59;
        const float a = x + hash01(i, 3) * 213 - 149;
        c.drawLine(a - hash01(i, 18) * 142, y + i % 6 * 12, a + 128, y + i % 6 * 12,
                   ink(rgb(i % 3 ? 0x1a3850 : 0xffdea0, .9f), i % 3 ? 14 : 2));
    }
    // Overlapping, concentric half-circles form the seigaiha pattern.
    for (int row = 0; row < 7; ++row) {
        for (float x = -76 * (row % 2); x < w + 76; x += 152) {
            const float edge = std::abs(x * 2 / w - 1);
            if (row < 4 - 4 * edge * edge) continue;
            const float y = h - 216 + row * 38;
            c.drawCircle(x, y, 76, ink(mix(rgb(0x23556e), rgb(0x0a1d36), row / 6.f)));
            for (int k = 0; k < 6; ++k)
                c.drawCircle(x, y, 75 - k * 12, ink(rgb(0xf8d394, k ? .45f : .85f), k ? 1.3f : 2.4f));
        }
    }
    for (int i = 0; i < 12; ++i) {
        c.drawPath(SkPathBuilder().moveTo(0, h - 434 + i * 15)
            .cubicTo(w * .23f, h + 27, w * .66f, h - 4 - i * 14, w, h - 394 + i * 8).detach(),
            ink(rgb(0xfcd196, .79f), i == 0 ? 3 : 1));
    }
    for (int i = 0; i < 110; ++i) {
        const float x = hash01(i, 41) * w, side = std::abs(2 * x / w - 1);
        const float y = (133 + side * 372) * hash01(i, 51);
        const float r = 1 + 5 * hash01(i, 61);
        c.drawPath(SkPathBuilder().moveTo(x, y - r).lineTo(x + r, y).lineTo(x, y + r)
                   .lineTo(x - r, y).close().detach(), ink(rgb(0xfbd080, .8f)));
    }
}

void paper(SkCanvas& c, float w, float h) {
    c.drawPaint(wash(linear({0, 0}, {0, h}, {rgb(0xfffcf4, .83f), rgb(0xf4e0d1, .58f)}, {0, 1})));
    const auto grid = ink(rgb(0x897a5b, .16f), 1);
    for (float x = 19; x < w; x += 42) c.drawLine(x, 0, x, h, grid);
    for (float y = 19; y < h; y += 42) c.drawLine(0, y, w, y, grid);
    // Two deckle edges, one per sheet, with a pale torn margin.
    for (int corner = 0; corner < 2; ++corner) {
        SkAutoCanvasRestore save(&c, true);
        if (corner) {
            c.translate(w, h);
            c.rotate(180);
        }
        SkPathBuilder torn;
        torn.moveTo(0, 0).lineTo(504, 0);
        for (int i = 0; i <= 154; ++i) {
            const float u = i / 154.f;
            torn.lineTo(490 * (1 - u), 212.f * u + smoothNoise(u * 12, 7 + corner) * 16 + hash01(i, 19) * 10);
        }
        const auto sheet = torn.close().detach();
        c.translate(0, 11);
        c.drawPath(sheet, ink(rgb(0xfffdf5)));
        c.translate(0, -11);
        c.drawPath(sheet, ink(rgb(corner ? 0x97bdb6 : 0xf0ac85)));
        c.translate(221, 104);
        c.rotate(-12);
        c.drawRect(SkRect::MakeXYWH(-77, -21, 154, 42), ink(rgb(0xebb349, .66f)));
        for (int i = 0; i < 7; ++i)
            c.drawLine(-71 + i * 21, 19, -58 + i * 21, -18, ink(rgb(0xfff8db, .57f), 4));
    }
    c.drawCircle(w - 141, 136, 84, ink(rgb(0xffbc4f, .87f)));
    for (int i = 0; i < 23; ++i) {
        const float t = kPi * 2 * i / 23;
        c.drawLine(polar({w - 141, 136}, 96, t), polar({w - 141, 136}, 117, t),
                   ink(rgb(0xd18334, .84f), 3));
    }
    const auto leaf = SkPathBuilder().moveTo(0, 0).quadTo(-16, -39, 8, -79)
        .quadTo(28, -32, 0, 0).close().detach();
    for (int j = 0; j < 3; ++j) {
        SkAutoCanvasRestore save(&c, true);
        c.translate(107, h + 17);
        c.rotate(-15 + j * 35);
        const float length = j == 1 ? 267 : 186;
        c.drawLine(0, 0, 0, -length, ink(rgb(0x44665d), 3));
        for (int i = 0; i < 10; ++i) {
            SkAutoCanvasRestore local(&c, true);
            c.translate(0, -length * (.2f + .087f * i));
            c.rotate(i == 9 ? 0 : i % 2 ? -48 : 52);
            c.drawPath(leaf, ink(rgb((i + j) % 3 ? 0x397d70 : 0x8bac84, .88f)));
            c.drawLine(0, 0, 6, -53, ink(rgb(0xfff4d2, .81f), 1.5f));
        }
    }
}

} // namespace

void drawScenery(SkCanvas& c, BackgroundMotion::Scenery scenery, float width, float height) {
    using Scenery = BackgroundMotion::Scenery;
    SkAutoCanvasRestore save(&c, true);
    const float scale = std::min(width, height) / 1000.f;
    if (scale <= 0) return;
    c.scale(scale, scale);
    const float w = width / scale, h = height / scale;
    switch (scenery) {
    case Scenery::Sunset: return sunset(c, w, h);
    case Scenery::City: return city(c, w, h);
    case Scenery::Cosmos: return cosmos(c, w, h);
    case Scenery::Ink: return mountains(c, w, h);
    case Scenery::Synth: return synth(c, w, h);
    case Scenery::Ocean: return ocean(c, w, h);
    case Scenery::Washi: return washi(c, w, h);
    case Scenery::Paper: return paper(c, w, h);
    default: return;
    }
}
} // namespace subtitle::skia::backdrop
