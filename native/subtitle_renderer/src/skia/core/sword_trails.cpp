#include "sword_motion.h"
#include "include/core/SkPathBuilder.h"

namespace subtitle::skia::sword {
namespace {
float taper(float u) {
    return std::sqrt(sat(4 * u * (1 - u)));
}

// 雪晶和花瓣随时间改变朝向，形状与光迹分开画，透明视频也能保留细节。
void snowflake(SkCanvas& canvas, Pt point, float radius, float angle, float opacity) {
    if (opacity < .002f) return;
    for (int arm = 0; arm < 6; arm++) {
        float a = arm * pi / 3.f + angle;
        Pt v = {radius * std::cos(a), radius * std::sin(a)}, n = {-v.y(), v.x()};
        float width = std::max(.55f, .105f * radius);
        needle(canvas, point, point + v, width, 0xffb4f1ff, opacity);
        for (float d : {-1.f, 1.f})
            needle(canvas, point + v * .51f, point + v * .78f + n * (d * .23f), width * .79f, 0xffebfdff, opacity);
    }
}

void petal(SkCanvas& canvas, Pt point, float radius, float turn, float roll, float alpha) {
    if (alpha <= .002f) return;
    static const SkPath shape = SkPathBuilder()
                                    .moveTo(0, 1)
                                    .cubicTo(-.8f, .46f, -.91f, -.63f, -.2f, -1)
                                    .lineTo(0, -.67f)
                                    .lineTo(.2f, -1)
                                    .cubicTo(.91f, -.63f, .8f, .46f, 0, 1)
                                    .close()
                                    .detach();
    SkAutoCanvasRestore save(&canvas, true);
    canvas.translate(point.x(), point.y());
    canvas.rotate(turn);
    canvas.scale(radius * (.22f + .78f * std::abs(std::cos(roll))), radius);
    canvas.drawPath(shape, solid(std::cos(roll) > 0 ? 0xffff85b8 : 0xffffcedc, alpha));
    needle(canvas, {0, .85f}, {0, -.47f}, .073f, 0xfffff2e6, .8f * alpha);
}
} // namespace

void Motion::piercingArrow() const {
    const float start = ink.left() - em * .9f, span = ink.width() + 2.4f * em;
    const float head = sat(p / .70f);
    const auto m = center();
    const Pt tip{start + span * head, m.y()};
    constexpr SkColor aqua = 0xff1fffd6, gold = 0xffffd58b;
    for (int i = 0; i < int(cells.size()); i++) {
        const float x = cells[i].centerX();
        const float t = sat((p - .70f * (x - start) / span) / .31f);
        if (t >= 1) continue;
        const auto section = cellRect(i);
        SkAutoCanvasRestore save(&canvas, true);
        if (t > 0.f) {
            const float kick = std::sin(pi * t);
            const float offset = em * (2.55f * sq(t) + .13f * kick);
            canvas.translate(x + offset, m.y() - .10f * em * kick);
            canvas.scale(1.f + 1.4f * sq(t), 1.f - .92f * smooth(.12f, .90f, t));
            canvas.translate(-x, -m.y());
            for (int k = 1; k <= 3; k++) {
                SkAutoCanvasRestore trail(&canvas, true);
                canvas.translate(-.18f * em * t * k, 0.f);
                canvas.clipRect(section);
                body((.33f - .064f * k) * kick, aqua, 1.f);
            }
        }
        canvas.clipRect(section);
        body(1.f - smooth(.46f, 1.f, t), gold, smooth(0, .48f, t));
    }
    const float light = smooth(0, .05f, p) * (1.f - smooth(.65f, .83f, p));
    if (light <= 0) return;
    // 箭杆穿过主字中心，激波依次向后扩开。箭羽和箭镞沿同一轴运动。
    const auto pos = [&](float x, float y) { return tip + Pt{x * em, y * em}; };
    for (int j = 0; j < 3; j++) {
        const float t = sat((p - .13f - .138f * j) / .28f);
        if (t <= 0 || t >= 1) continue;
        const float x = start + span * (.206f + .207f * j) - em * .54f * t;
        const float radius = em * (.13f + .83f * t);
        auto ring = solid(aqua, .80f * std::sin(pi * t) * light);
        ring.setStyle(SkPaint::kStroke_Style);
        ring.setStrokeWidth(std::max(.7f, .016f * em));
        canvas.drawOval(SkRect::MakeLTRB(x - .22f * radius, m.y() - radius, x + .22f * radius, m.y() + radius),
                        ring);
    }
    for (int j = 0; j < 24; j++) {
        float lag = -.36f - 3.f * rnd(j * 4);
        float y = (rnd(j * 4 + 1) - .5f) * .66f;
        needle(canvas, pos(lag, y), pos(lag - 1.8f * rnd(j * 4 + 2), y * 1.22f), em * .008f, j % 3 ? aqua : gold,
               light * .72f * smooth(.06f, .23f, p));
    }
    beam(canvas, [&](float t) { return pos(2.86f * (t - 1), 0); }, taper, 0, 1, em * .018f, aqua, light);
    for (float side : {1.f, -1.f}) {
        poly(canvas, {tip, pos(-.50f, side * .146f), pos(-.36f, 0)}, side > 0 ? 0xffffca71 : 0xfffff5c8, light);
        for (int i = 0; i < 3; i++) {
            float a = -1.18f - .122f * i;
            poly(canvas, {pos(a, 0), pos(a - .17f, side * .136f), pos(a - .265f, side * .136f), pos(a - .098f, 0)},
                 gold, light);
        }
        needle(canvas, tip, pos(-1.48f, side * .58f), .020f * em, aqua, .80f * light);
    }
    needle(canvas, pos(-1.68f, 0), tip, em * .019f, 0xfffff8df, light);
    star(canvas, tip, .40f * em, gold, light);
}

void Motion::bladeStorm() const {
    const Pt m = center();
    const float width = .5f * ink.width() + .73f * em;
    const float height = std::max(.83f * em, .71f * ink.height());
    const float energy = smooth(0, .14f, p) * (1 - smooth(.69f, 1.f, p));
    const float angle = pi * (1.48f * p + 1.62f * p * p);
    // 前半圈遮住笔画，后半圈在字幕背后。三把弧刃交替扫过字面。
    auto orbit = [&](bool front) {
        for (int blade = 0; blade < 3; blade++) {
            const float phase = angle + blade * 2 * pi / 3.f;
            const float tilt = (blade - 1) * .62f;
            const auto arc = [&](float t) {
                float a = phase + (t - 1) * pi * .78f;
                float r = .66f + .37f * t;
                return m + Pt{width * r * std::cos(a), height * r * (std::sin(a) + tilt * std::cos(a))};
            };
            auto bladeWidth = [&](float t) {
                float z = std::sin(phase + (t - 1) * pi * .78f);
                const float face = smooth(-.06f, .06f, z);
                return taper(t) * (.37f + .63f * t) * (front ? face : 1 - face);
            };
            const auto tint = blade == 1 ? 0xff6cbcff : 0xffa386ff;
            const float alpha = energy * (front ? 1.f : .72f);
            auto edge = [&](float t) { return m + (arc(t) - m) * (1.f - .075f * taper(t)); };
            beam(canvas, arc, bladeWidth, 0, 1, .026f * em, tint, alpha);
            ribbon(canvas, edge, bladeWidth, 0, 1, .012f * em, 0xffcfdeff, alpha);
            if ((std::sin(phase) > 0) == front) star(canvas, arc(1), em * .22f, tint, alpha);
        }
    };
    orbit(false);
    // 分层削去字面，把每一块原始笔画带上不同的椭圆轨道。
    for (int j = 0; j < int(cells.size()); j++) {
        const auto box = cellRect(j);
        for (int k = 0; k < 5; k++) {
            int seed = 47 * j + 5 * k;
            float delay = .12f + .38f * rnd(seed);
            float t = sat((p - delay) / .47f);
            if (t >= 1) continue;
            auto part = box;
            auto edge = [&](int i) { return std::round(ink.top() + ink.height() * i / 5.f); };
            if (k > 0) part.fTop = edge(k);
            if (k < 4) part.fBottom = edge(k + 1);
            SkAutoCanvasRestore save(&canvas, true);
            if (t > 0) {
                auto at = Pt{cells[j].centerX(), ink.top() + ink.height() * (k + .5f) / 5.f};
                float u = (at.x() - m.x()) / width, v = (at.y() - m.y()) / height;
                const float a = t * (1.7f + 2.48f * rnd(seed + 1)), s = std::sin(a), c = std::cos(a);
                auto offset = Pt{width * (u * c - v * s), height * (u * s + v * c)} * (1 + .25f * t);
                canvas.translate(m.x() + offset.x(), m.y() + offset.y());
                canvas.rotate(115.f * t);
                canvas.scale(1.f - .63f * t, 1.f - t);
                canvas.translate(-at.x(), -at.y());
            }
            canvas.clipRect(part);
            body(1 - smooth(.20f, 1.f, t), 0xffc1b3ff, t);
        }
    }
    orbit(true);
}

void Motion::snowMoonFlower() const {
    const float left = ink.left() - .72f * em, span = ink.width() + 1.44f * em;
    const auto m = center();
    const auto point = [&](float u, float y) { return Pt{left + u * span, m.y() + y * em}; };
    auto ice = [&](float u) { return point(u, u * 1.32f - .66f); };
    auto moon = [&](float u) { return point(1 - u, .50f - 1.28f * sq(2 * u - 1)); };
    auto blossom = [&](float u) { return point(u, .54f - u * 1.08f); };
    // 雪、月、花三拍。前两刀留字，直到最后一刀经过每个字才放开它的花瓣。
    for (int i = 0; i < int(cells.size()); i++) {
        auto cell = cells[i];
        const float u = (cell.centerX() - left) / span;
        const float freeze = smooth(0, .09f, p - .17f * u);
        const float shine = smooth(.245f, .34f, p - .19f * (1 - u));
        float t = sat((p - .50f - .185f * u) / .26f);
        if (t >= 1) continue;
        SkAutoCanvasRestore save(&canvas, true);
        auto pivot = cell.center();
        canvas.translate(pivot.x() + em * .26f * t, pivot.y() - .32f * em * t);
        canvas.rotate(15 * t);
        canvas.scale(1.f - .42f * t, 1.f - .58f * t);
        canvas.translate(-pivot.x(), -pivot.y());
        canvas.clipRect(cellRect(i));
        const float bloom = smooth(0, .24f, t);
        const auto channel = [&](float snow, float gold, float pink) {
            return std::round(std::lerp(std::lerp(snow, gold, shine), pink, bloom));
        };
        const auto tint = SkColorSetRGB(channel(144, 255, 255), channel(218, 244, 160), channel(255, 198, 197));
        body(1 - smooth(0, .94f, t), tint, std::lerp(freeze * (.72f - .41f * shine), 1.f, bloom));
    }
    auto sweep = [&](auto path, float begin, float duration, SkColor hue) {
        float u = sat((p - begin) / duration);
        float a = smooth(0, .032f, p - begin) * (1.f - smooth(duration, duration + .17f, p - begin));
        if (a < .001f) return;
        beam(canvas, path, taper, 0, u, .020f * em, hue, a);
        star(canvas, path(u), .35f * em, hue, a * (1 - smooth(.80f, 1.f, u)));
    };
    sweep(ice, 0, .17f, 0xff49b9ff);
    sweep(moon, .245f, .19f, 0xffffda80);
    sweep(blossom, .50f, .185f, 0xffff5998);
    for (int j = 0; j < 26; j++) {
        float u = rnd(j * 8), t = (p - u * .17f) / .37f;
        if (t > 0 && t < 1) {
            Pt v = {(rnd(j * 8 + 1) - .5f) * .45f, (j % 2 ? 1.f : -1.f) * (.23f + .64f * rnd(j * 8 + 2))};
            snowflake(canvas, ice(u) + v * (em * t), em * (.05f + .103f * rnd(j * 8 + 3)), pi * (u + t * .58f),
                      std::sin(t * pi));
        }
    }
    for (int j = 0; j < 69; j++) {
        float u = .07f + .86f * rnd(j * 9);
        float t = (p - .50f - u * .185f) / (.19f + .137f * rnd(j * 9 + 1));
        if (t <= 0 || t >= 1) continue;
        float h = (j % 2 ? -.96f : .72f) * (.41f + 1.23f * rnd(j * 9 + 2));
        Pt offset = {t * (.38f + .80f * rnd(j * 9 + 3)), h * (1 - sq(1 - t)) + .55f * t * t};
        petal(canvas, blossom(u) + offset * em, em * (.045f + .069f * rnd(j * 9 + 4)),
              360.f * rnd(j * 9 + 5) + t * 178.f, t * 6.f + u * pi, smooth(0, .12f, t) * (1 - smooth(.47f, 1, t)));
    }
}
} // namespace subtitle::skia::sword
