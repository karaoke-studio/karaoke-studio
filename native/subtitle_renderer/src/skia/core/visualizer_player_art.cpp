// Player objects use the same 400-unit working height as the record sleeve.
// Dials and screens leave space for the independently editable spectrum.
#include "visualizer_player_art.h"

#include "include/core/SkCanvas.h"
#include "include/core/SkRRect.h"
#include "include/effects/SkGradient.h"

#include <cmath>

namespace subtitle::skia::viz::player {
namespace {
using Shape = CoverElement::Shape;

SkPaint metal(float y, float h) {
    return wash(linear({0, y}, {0, y + h},
        {rgb(0xfffcf1), rgb(0xbdbbb4), rgb(0xebe9df), rgb(0x827e77)}, {0, .32f, .76f, 1}));
}

void knob(SkCanvas& c, float x, float y, float r, float angle) {
    c.drawCircle(x, y + 2, r + 4, ink(rgb(0x17191c)));
    c.drawCircle(x, y, r, metal(y - r, r * 2));
    c.drawCircle(x, y, r - 4, ink(rgb(0x55514a), 1));
    c.drawLine(polar({x, y}, r * .58f, angle), polar({x, y}, r - 1, angle), ink(rgb(0x291e1a), 3));
}

void reel(SkCanvas& c, const CoverElement& cover, const SkImage* image, float turn) {
    const auto body = SkRect::MakeXYWH(0, 0, 520, 400);
    const auto black = rgb(0x1b2024);
    panel(c, body, 16, ink(rgb(0x643d30)));
    panel(c, SkRect::MakeXYWH(6, 1, 508, 394), 13, metal(0, 397));
    panel(c, SkRect::MakeXYWH(16, 10, 488, 277), 10, ink(black));
    c.drawPath(SkPathBuilder().moveTo(65, 179).lineTo(160, 259).lineTo(360, 259)
               .lineTo(455, 179).detach(), ink(rgb(0xb48761), 5));
    for (float x : {142.f, 378.f}) {
        SkAutoCanvasRestore save(&c, true);
        c.translate(x, 126);
        c.drawCircle(0, 0, 113, ink(rgb(0x090d11)));
        c.drawCircle(0, 0, 110, metal(-110, 220));
        c.drawCircle(0, 0, 99, ink(rgb(0x392d28)));
        for (float r = 85; r >= 42; r -= 6) c.drawCircle(0, 0, r, ink(rgb(0x694039), 2));
        c.rotate(turn);
        // Slots on a common spindle. The brushed metal reflection stays fixed.
        for (int i = 0; i < 3; ++i) {
            c.drawPath(SkPathBuilder().moveTo(-21, -25).lineTo(-13, -95).quadTo(0, -112, 13, -95)
                       .lineTo(21, -25).close().detach(), ink(rgb(0xe1ded5)));
            c.drawCircle(0, -83, 6, ink(black));
            c.rotate(120);
        }
        c.drawCircle(0, 0, 42, metal(-42, 84));
        c.drawCircle(0, 0, 32, ink(rgb(0x423d3c)));
        for (int i = 0; i < 3; ++i) {
            c.drawLine(0, -5, 0, -22, ink(rgb(0xf5eadd), 10));
            c.rotate(120);
        }
    }
    knob(c, 151, 250, 13, .7f);
    knob(c, 369, 250, 13, 2.f);
    panel(c, SkRect::MakeXYWH(190, 222, 140, 52), 6, metal(222, 52));
    if (image) {
        artwork(c, image, SkRect::MakeXYWH(194, 226, 132, 44), 5);
    } else {
        for (int i = 0; i < 12; ++i) c.drawLine(205 + i * 10, 240, 205 + i * 10, 256, ink(black, 4));
    }
    for (float x : {85.f, 210.f}) {
        panel(c, SkRect::MakeXYWH(x - 57, 302, 114, 70), 9, ink(black));
        panel(c, SkRect::MakeXYWH(x - 51, 308, 102, 58), 5, ink(rgb(0xffda91)));
        for (int i = 0; i <= 16; ++i) {
            const float angle = kPi * (1.26f + .03f * i);
            const SkPoint base{x, 373};
            c.drawLine(polar(base, i % 4 ? 51 : 46, angle), polar(base, 55, angle),
                       ink(i < 12 ? black : rgb(0xb83829), 2));
        }
        c.drawLine(x, 364, x + (x < 100 ? -20 : 11), 317, ink(rgb(0xb33120), 3));
    }
    knob(c, 311, 337, 27, 4.2f);
    knob(c, 378, 337, 27, 5.05f);
    for (int i = 0; i < 4; ++i)
        panel(c, SkRect::MakeXYWH(425 + 19 * i, 310, 16, 55), 3, ink(i == 3 ? rgb(0xd94b30) : black));
    edge(c, cover, body, 16);
}

void radio(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const auto body = SkRect::MakeXYWH(0, 0, 848, 400);
    const auto brass = rgb(0xeec485), shell = rgb(0x3b211b);
    panel(c, body, 48, wash(linear({0, 0}, {80, 400},
          {rgb(0xf6b16d), rgb(0x9b4c2c), rgb(0x522722)}, {0, .35f, 1})));
    for (int i = 0; i < 48; ++i) {
        const float y = 25 + i * 7.3f;
        c.drawLine(17, y, 831, y + hash01(i, 9) * 6, ink(rgb(0x331512, .2f), 1 + hash01(i, 5) * 3));
    }
    panel(c, SkRect::MakeXYWH(13, 12, 822, 371), 37, ink(brass, 4));
    panel(c, SkRect::MakeXYWH(23, 22, 802, 350), 32, ink(shell));
    c.drawCircle(205, 197, 155, ink(brass));
    c.drawCircle(205, 197, 146, ink(rgb(0x24161b)));
    if (image) {
        artwork(c, image, SkRect::MakeXYWH(63, 55, 284, 284), 142);
    } else {
        for (int i = -15; i <= 15; ++i) {
            const float x = i * 9.f, span = std::sqrt(141 * 141 - x * x);
            c.drawLine(205 + x, 197 - span, 205 + x, 197 + span, ink(rgb(0xa6784c), 4));
        }
        for (int i = -3; i <= 3; ++i) {
            const float y = i * 34.f, span = std::sqrt(144 * 144 - y * y);
            c.drawLine(205 - span, 197 + y, 205 + span, 197 + y, ink(shell, 16));
            c.drawLine(205 - span, 195 + y, 205 + span, 195 + y, ink(brass, 8));
        }
        knob(c, 205, 197, 38, 4.95f);
    }
    const auto display = SkRect::MakeLTRB(386, 54, 793, 235);
    panel(c, display, 14, wash(linear({0, 54}, {0, 235},
        {rgb(0x081619), rgb(0x284945), rgb(0x101d1c)}, {0, .64f, 1})));
    panel(c, display, 14, ink(brass, 5));
    for (int i = 0; i <= 60; ++i) {
        const float x = 410 + i * 6;
        c.drawLine(x, 194, x, i % 5 ? 202 : 211, ink(brass, 2));
    }
    c.drawLine(409, 189, 770, 189, ink(brass, 2));
    c.drawLine(633, 178, 633, 221, ink(rgb(0xff583f), 5));
    for (float x : {440.f, 739.f}) {
        c.drawCircle(x, 302, 48, ink(brass, 3));
        knob(c, x, 302, 37, x < 500 ? 4.05f : 5.83f);
    }
    for (int i = 0; i < 6; ++i) {
        const float x = 505 + i * 29;
        panel(c, SkRect::MakeXYWH(x, 282, 24, 56), 4, ink(i == 1 ? rgb(0xe36039) : brass));
        panel(c, SkRect::MakeXYWH(x, 282, 24, 43), 4, ink(i == 1 ? rgb(0xff8e62) : rgb(0xffedbf)));
    }
    edge(c, cover, body, 48);
}

void pocket(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const auto body = SkRect::MakeXYWH(0, 0, 256, 400);
    const auto dark = rgb(0x242935);
    panel(c, body, 26, metal(0, 400));
    panel(c, SkRect::MakeXYWH(4, 2, 248, 390), 24, wash(linear({0, 0}, {238, 357},
        {rgb(0xfffefd), rgb(0xf0eff5), rgb(0xcccbd2)}, {0, .5f, 1})));
    panel(c, SkRect::MakeXYWH(16, 17, 224, 169), 12, ink(dark));
    artwork(c, image, SkRect::MakeXYWH(23, 24, 210, 155), 6, true);
    panel(c, SkRect::MakeXYWH(23, 24, 210, 17), 4, ink(rgb(0x18192b, .58f)));
    for (int i = 0; i < 4; ++i) c.drawLine(32 + i * 5, 37, 32 + i * 5, 35 - 2 * i, ink(rgb(0xffffff), 3));
    panel(c, SkRect::MakeXYWH(199, 28, 22, 9), 2, ink(rgb(0xffffff), 1.5f));
    c.drawRect(SkRect::MakeXYWH(201, 30, 15, 5), ink(rgb(0x8af698)));
    c.drawCircle(128, 289, 89, ink(rgb(0xa2a3b1)));
    c.drawCircle(128, 288, 87, ink(rgb(0xfefeff)));
    c.drawCircle(128, 288, 34, metal(254, 68));
    c.drawCircle(128, 288, 31, ink(rgb(0xe3e5eb)));
    for (int i = -1; i <= 1; ++i) c.drawLine(119, 227 + 5 * i, 137, 227 + 5 * i, ink(dark, 2.5f));
    const auto triangle = SkPathBuilder().moveTo(-4, -6).lineTo(5, 0).lineTo(-4, 6).close().detach();
    for (int sign : {-1, 1}) {
        SkAutoCanvasRestore save(&c, true);
        c.translate(128 + sign * 62, 288);
        c.scale(float(sign), 1);
        c.drawPath(triangle, ink(dark));
        c.translate(-9, 0);
        c.drawPath(triangle, ink(dark));
    }
    c.translate(121, 349);
    c.drawPath(triangle, ink(dark));
    for (int i : {8, 13}) c.drawLine(i, -5, i, 5, ink(dark, 3));
    c.translate(-121, -349);
    edge(c, cover, body, 26);
}

void arcade(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const auto body = SkRect::MakeXYWH(0, 0, 860, 400);
    const auto black = rgb(0x151733), blue = rgb(0x58ebff), red = rgb(0xff536e);
    panel(c, body, 112, ink(rgb(0x443584)));
    panel(c, SkRect::MakeXYWH(3, 1, 854, 384), 107, wash(linear({0, 0}, {85, 370},
        {rgb(0xb8b4ff), rgb(0x8176ed), rgb(0x6b5bc1)}, {0, .3f, 1})));
    panel(c, SkRect::MakeXYWH(174, 19, 512, 344), 34, ink(black));
    const auto screen = SkRect::MakeXYWH(200, 46, 460, 276);
    if (image) {
        artwork(c, image, screen, 2);
    } else {
        c.drawRect(screen, wash(linear({0, 46}, {0, 253},
            {rgb(0x3c247d), rgb(0xeb5588), rgb(0xffbc73)}, {0, .65f, 1})));
        for (int i = 0; i < 44; ++i)
            c.drawRect(SkRect::MakeXYWH(204 + int(111 * hash01(i, 92)) * 4, 50 + int(31 * hash01(i, 13)) * 4, 4, 4),
                       ink(rgb(0xffddda)));
        for (int i = -12; i <= 12; ++i) {
            const float dx = std::round(std::sqrt(float(144 - i * i))) * 4;
            c.drawRect(SkRect::MakeXYWH(430 - dx, 119 + i * 4, 2 * dx, 4), ink(rgb(0xffed91)));
        }
        for (int layer : {0, 1}) {
            for (int i = 0; i < 115; ++i) {
                const float altitude = 22 * smoothNoise(i * .11, 73 + layer) + std::abs(i - 57) * 1.15f;
                const float y = 206 + layer * 29 - 4 * std::round(altitude * .25f);
                c.drawRect(SkRect::MakeLTRB(200 + i * 4, y, 204 + i * 4, 322),
                           ink(layer ? rgb(0x282257) : rgb(0x764084)));
            }
        }
    }
    c.drawRect(screen, wash(linear({0, 125}, {0, 322}, {rgb(0x15143e, 0), rgb(0x15143e, .97f)}, {0, .67f})));
    for (int i = 0; i < 68; ++i) c.drawLine(201, 47 + i * 4, 659, 47 + i * 4, ink(rgb(0x07071f, .19f), 1));
    c.drawCircle(91, 180, 70, ink(rgb(0x614fbb)));
    panel(c, SkRect::MakeXYWH(70, 120, 42, 120), 6, ink(black));
    panel(c, SkRect::MakeXYWH(31, 159, 120, 42), 6, ink(black));
    c.drawCircle(91, 180, 15, ink(rgb(0x313455)));
    for (int i = 0; i < 4; ++i) {
        const auto p = polar({770, 180}, 48, i * kPi * .5f);
        c.drawCircle(p.x(), p.y(), 31, ink(black));
        c.drawCircle(p.x(), p.y() - 2, 25, ink(i == 0 ? red : i == 1 ? rgb(0xffe076) : i == 2 ? blue : rgb(0x95f5c8)));
        c.drawCircle(p.x() - 6, p.y() - 10, 6, ink(rgb(0xffffff, .63f)));
    }
    for (float x : {76.f, 766.f}) {
        for (int i = -2; i <= 2; ++i) c.drawLine(x + i * 12, 313, x + i * 12 + 12, 289, ink(black, 5));
    }
    c.drawCircle(91, 68, 8, ink(blue));
    edge(c, cover, body, 112);
}

// A film contact print. With a replacement photo, the centre frame shows the
// full composition and the two neighbouring frames use closer crops.
void film(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const auto body = SkRect::MakeXYWH(0, 0, 1296, 400);
    const auto dark = rgb(0x131218), stock = rgb(0xffdc94);
    panel(c, body, 8, ink(dark));
    panel(c, SkRect::MakeXYWH(1, 1, 1294, 398), 7, ink(rgb(0x564c43), 2));
    for (int i = 0; i < 27; ++i) {
        for (float y : {10.f, 369.f})
            panel(c, SkRect::MakeXYWH(12 + i * 48, y, 24, 21), 4, ink(rgb(0xf6ebd1)));
    }
    for (int j = 0; j < 3; ++j) {
        const float x = j * 428 + 16;
        const auto frame = SkRect::MakeXYWH(x, 48, 408, 304);
        SkAutoCanvasRestore clip(&c, true);
        c.clipRRect(SkRRect::MakeRectXY(frame, 5, 5), true);
        if (j == 1) {
            artwork(c, image, frame, 5);
        } else if (image) {
            artwork(c, image, SkRect::MakeXYWH(x - (j == 0 ? 0 : 244), -76, 652, 552), 0);
        } else if (!j) {
            artwork(c, nullptr, SkRect::MakeXYWH(x - 85, -75, 580, 560), 0, true);
        } else {
            c.drawPaint(wash(linear({x, 48}, {x, 352},
                {rgb(0x191f4f), rgb(0x523875), rgb(0xfc9577)}, {0, .58f, 1})));
            c.drawCircle(x + 243, 142, 45, ink(stock));
            c.drawCircle(x + 259, 125, 41, ink(rgb(0x32285f)));
            for (int i = 0; i < 74; ++i) c.drawCircle(x + 408 * hash01(i, 29), 48 + hash01(i, 27) * 190,
                                                      i % 8 ? 1.4f : 3, ink(stock));
            for (int i = 0; i < 22; ++i) {
                const float a = x + i * 20, y = 205 + hash01(i, 90) * 120;
                c.drawRect(SkRect::MakeLTRB(a, y, a + 21, 352), ink(rgb(0x19142e)));
                for (int k = 0; k < 11; ++k)
                    if (hash01(i * 11 + k, 16) < .4f)
                        c.drawRect(SkRect::MakeXYWH(a + 6, y + 5 + k * 14, 8, 6), ink(stock));
            }
        }
    }
    edge(c, cover, body, 8);
}

void fan(SkCanvas& c, const CoverElement& cover, const SkImage* image) {
    const SkPoint pivot{400, 396};
    const auto gold = rgb(0xf7ca7d), dark = rgb(0x582535);
    const auto tip = [&](int i, float r) { return polar(pivot, r, kPi * (1.025f + i * .95f / 32)); };
    SkPathBuilder leaf;
    leaf.moveTo(tip(0, 396));
    for (int i = 1; i <= 32; ++i) leaf.lineTo(tip(i, 396));
    for (int i = 32; i >= 0; --i) leaf.lineTo(tip(i, 144));
    const auto shape = leaf.close().detach();
    for (int i = 0; i <= 32; i += 2) {
        c.drawLine(pivot, tip(i, 177), ink(dark, 7));
        c.drawLine(pivot, tip(i, 165), ink(gold, 2));
    }
    {
        SkAutoCanvasRestore clip(&c, true);
        c.clipPath(shape, true);
        if (image) {
            artwork(c, image, SkRect::MakeXYWH(0, 0, 800, 400), 0);
        } else {
            c.drawPaint(wash(linear({0, 0}, {0, 380},
                {rgb(0xfff1c8), rgb(0xffc896), rgb(0xba3345)}, {0, .59f, 1})));
            c.drawCircle(508, 134, 73, ink(rgb(0xcc3343)));
            for (int j = 0; j < 3; ++j) {
                SkPathBuilder ridge;
                ridge.moveTo(0, 400);
                for (int i = 0; i <= 200; ++i) {
                    const float y = 174 + j * 50 + 78 * smoothNoise(i * .032, 72 + j)
                        + 14 * smoothNoise(i * .13, 34 + j);
                    ridge.lineTo(i * 4, y);
                }
                c.drawPath(ridge.lineTo(800, 400).close().detach(),
                           ink(mix(rgb(0xb04a51), rgb(0x3e1836), j * .5f)));
            }
            for (int i = 0; i < 37; ++i) {
                const float a = 800 * hash01(i, 65), b = hash01(i, 17) * 367;
                c.drawLine(a, b, a + 110 * hash01(i, 93), b, ink(withAlpha(gold, .85f), 3.f));
            }
        }
        for (int i = 0; i < 32; ++i) {
            c.drawPath(SkPathBuilder().moveTo(pivot).lineTo(tip(i, 401)).lineTo(tip(i + 1, 401)).close().detach(),
                       ink(i % 2 ? rgb(0x421522, .19f) : rgb(0xffffcf, .15f)));
        }
        for (float r : {152.f, 373.f, 382.f})
            c.drawCircle(400, 396, r, ink(gold, 3));
        if (cover.border > 0) c.drawPath(shape, ink(cover.borderColor, 40 * cover.border));
    }
    c.drawPath(shape, ink(gold, 3));
    for (int i : {0, 32}) c.drawLine(pivot, tip(i, 396), ink(dark, 9));
    c.drawCircle(400, 390, 10, ink(gold));
    c.drawCircle(400, 390, 4, ink(dark));
}

void disc(SkCanvas& c, const CoverElement& cover, const SkImage* image, float turn) {
    c.translate(200, 200);
    const auto frost = rgb(0xe1ebff), steel = rgb(0x576697);
    const SkColor4f colors[] = {steel, rgb(0xbc99ff), frost, rgb(0x88fcff), frost, rgb(0xf6a4cd), steel,
                                rgb(0x97b7ef), frost, rgb(0xffd499), rgb(0xffa7d1), frost, steel};
    const float stops[] = {0, .08f, .158f, .19f, .23f, .34f, .5f, .61f, .66f, .71f, .75f, .84f, 1};
    c.drawCircle(0, 0, 199, wash(SkShaders::SweepGradient({0, 0},
        SkGradient({colors, stops, SkTileMode::kClamp}, {}))));
    for (float r : {199.f, 191.f, 187.f, 127.f, 111.f})
        c.drawCircle(0, 0, r, ink(frost, 2));
    c.rotate(turn);
    if (image) {
        artwork(c, image, SkRect::MakeLTRB(-152, -152, 152, 152), 152);
    } else {
        for (int i = 0; i < 28; ++i) {
            const float r = 153 + hash01(i, 8) * 30;
            c.drawArc(SkRect::MakeLTRB(-r, -r, r, r), 360 * hash01(i, 14), 18, false,
                      ink(rgb(0xffffff, .68f), 1));
        }
        c.drawCircle(0, 0, 105, ink(rgb(0x243979)));
        for (int j = 0; j < 8; ++j) {
            c.drawOval(SkRect::MakeXYWH(-12, -92, 24, 64), ink(j % 2 ? rgb(0xffcabb) : rgb(0x88f3fa)));
            c.rotate(45);
        }
    }
    c.drawCircle(0, 0, 48, ink(frost, 5));
    c.drawCircle(0, 0, 36, ink(rgb(0x92a5dd)));
    c.drawCircle(0, 0, 25, ink(rgb(0x1e1731)));
    c.drawCircle(0, 0, 25, ink(frost, 3));
    edge(c, cover, SkRect::MakeLTRB(-200, -200, 200, 200), 200);
}
} // namespace

float objectWidth(CoverElement::Shape shape) {
    switch (shape) {
    case Shape::Sleeve: return 584;
    case Shape::Cassette: return 632;
    case Shape::Print: return 360;
    case Shape::Reel: return 520;
    case Shape::Radio: return 848;
    case Shape::Pocket: return 256;
    case Shape::Arcade: return 860;
    case Shape::Film: return 1296;
    case Shape::Fan: return 800;
    default: return 400;
    }
}

void drawObject(SkCanvas& c, const CoverElement& cover, const SkImage* image, float turn) {
    switch (cover.shape) {
    case Shape::Reel: return reel(c, cover, image, turn);
    case Shape::Radio: return radio(c, cover, image);
    case Shape::Pocket: return pocket(c, cover, image);
    case Shape::Arcade: return arcade(c, cover, image);
    case Shape::Film: return film(c, cover, image);
    case Shape::Fan: return fan(c, cover, image);
    case Shape::Disc: return disc(c, cover, image, turn);
    default: return;
    }
}
} // namespace subtitle::skia::viz::player
