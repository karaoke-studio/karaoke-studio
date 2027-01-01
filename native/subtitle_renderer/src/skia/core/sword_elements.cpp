#include "sword_motion.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"
#include <stdexcept>

namespace subtitle::skia::sword {
void Motion::riftSlash() const {
    // 沿倾斜裂隙反查原字幕。两侧按距裂隙的远近扭曲，外端最后才被吸入。
    const auto m = center();
    const float pull = smooth(.17f, .79f, p);
    const float shut = smooth(.72f, .97f, p);
    const float open = smooth(.11f, .41f, p) * (1.f - shut);
    const float slice = sat(p / .18f);
    const float height = em * (1.58f + .24f * open) * (1.f - .98f * shut);
    const float gap = em * .38f * open;
    const float light = smooth(0.f, .04f, p) * (1.f - smooth(.89f, 1.f, p));
    constexpr SkColor purple = 0xff9d51ff, lilac = 0xffddb4ff;
    if (pull <= 0.f)
        body();
    else if (pull < 1.f) {
        static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader text;
            uniform float2 middle;
            uniform float pull;
            uniform float em;
            uniform float radius;
            half4 main(float2 pos){
                float2 d=pos-middle;
                float axis=d.x+0.34*d.y;
                float f=exp(-abs(axis)/(1.45*em));
                float shift=sign(axis)*radius*pull*0.55;
                float q=axis/(1.0-pull*0.70)+shift*(1.0-f*0.89);
                float y=d.y*(1.0+pull*1.12*f)+sign(axis)*em*0.58*f*pull;
                half4 col=text.eval(middle+float2(q-0.34*y,y));
                col.rgb=mix(col.rgb,half3(0.74,0.38,1.0)*col.a,half(pull*f));
                return col;
            }
        )"));
        if (!program.effect) throw std::runtime_error(program.errorText.c_str());
        SkRuntimeShaderBuilder builder(program.effect);
        builder.child("text") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                  SkSamplingOptions(SkFilterMode::kLinear), &imageToLocal);
        builder.uniform("middle") = SkV2{m.x(), m.y()};
        builder.uniform("pull") = pull;
        builder.uniform("em") = em;
        builder.uniform("radius") = ink.width() * .5f;
        SkPaint paint;
        paint.setShader(builder.makeShader());
        paint.setAlphaf(1.f - smooth(.73f, 1.f, pull));
        canvas.drawRect(frame, paint);
    }
    auto rim = [&](float u, float sign) {
        const float y = (2 * u - 1) * height;
        return m + Pt{-.34f * y + sign * gap * 4 * u * (1 - u), y};
    };
    const auto taper = [](float u) { return 4 * u * (1 - u); };
    if (gap > 0.f) {
        std::array<Pt, 66> lens;
        for (int i = 0; i <= 32; i++) {
            lens[i] = rim(i / 32.f, 1);
            lens[65 - i] = rim(i / 32.f, -1);
        }
        canvas.drawPath(SkPath::Polygon(lens, true), solid(0xff0a0218, open));
    }
    // 冲向裂口的短光丝指示吸入方向，合拢时只留下中央星芒。
    for (int i = 0; i < 68; i++) {
        float t = (p - .125f - .40f * rnd(4 * i)) / .305f;
        if (t <= 0 || t >= 1) continue;
        float sign = i % 2 ? 1.f : -1.f;
        auto at = rim(.15f + .70f * rnd(4 * i + 1), sign);
        Pt v = {sign * (.45f + 1.95f * rnd(4 * i + 2)), rnd(4 * i + 3) - .5f};
        needle(canvas, at + v * (em * (1.f - t)), at + v * (em * (1.f - t * t)), .011f * em, i % 3 ? purple : lilac,
               std::sin(pi * t));
    }
    for (float side : {-1.f, 1.f}) {
        if (!open && side < 0) continue;
        auto edge = [&](float u) { return rim(u, side); };
        beam(canvas, edge, taper, 0, slice, .020f * em, purple, light);
        auto arc = [&](float u) {
            return edge(u) + Pt{side * em * open * taper(u) * (.12f + .06f * std::sin(13.f * u - 14.f * p)), 0};
        };
        ribbon(canvas, arc, taper, 0, slice, .009f * em, lilac, .77f * open);
    }
    star(canvas, rim(slice, 1.f), .54f * em, lilac, light * (1.f - smooth(.15f, .24f, p)));
    star(canvas, m, .81f * em, purple, smooth(.80f, .92f, p) * light);
}

void Motion::inkSlash() const {
    const float start = ink.left() - em * .72f, span = ink.width() + em * 1.44f;
    const float head = sat(p / .57f), tail = smooth(.31f, .94f, p);
    const float alpha = smooth(0, .07f, p) * (1.f - smooth(.65f, .94f, p));
    const auto stroke = [&](float u) {
        return Pt{start + span * u, ink.centerY() + em * (.51f - 1.19f * u + .15f * std::sin(4.6f * u))};
    };
    // 笔触从正文中穿过，上下注音随主字一同溶入墨迹。
    for (int i = 0; i < int(cells.size()); ++i) {
        const float u = (cells[i].centerX() - start) / span;
        const float cover = smooth(0, .065f, p) * smooth(-.09f, .065f, p - u * .57f);
        if (cover >= 1) continue;
        SkAutoCanvasRestore save(&canvas, true);
        canvas.translate(0, stroke(u).y() * (cover * .73f));
        canvas.scale(1.f, 1.f - cover * .73f);
        canvas.clipRect(cellRect(i));
        body(1.f - smooth(.56f, 1.f, cover), 0xff13121b, cover);
    }
    if (head > tail) {
        // 落笔时侧锋铺开，行笔中提锋。每束笔毫有自己的起止点，扫过后留下断续飞白。
        const auto pressure = [](float u) {
            return (1.f - .83f * smooth(.14f, 1.f, u)) * (.85f + .13f * std::sin(12.f * u));
        };
        for (int i = 0; i < 60; i++) {
            const float offset = .64f * (2.f * float(i % 30) / 29.f - 1.f);
            const float begin = .05f - .072f * offset + .084f * rnd(5 * i);
            const float end = 1.f - std::abs(offset) * .25f - .17f * rnd(5 * i + 1);
            const float from = std::max(begin, tail + .10f * rnd(5 * i + 2));
            const float to = std::min(end, head - .076f * rnd(5 * i + 3));
            if (from >= to) continue;
            const auto bristle = [&](float t) {
                const float jitter = .027f * std::sin(22.f * t + i) + .014f * std::sin(73.f * t + i);
                return stroke(t) + Pt{0, em * (offset * pressure(t) + jitter)};
            };
            const auto width = [&](float t) {
                const float dry = .77f + .18f * std::sin(85.f * t + i) + .13f * std::sin(45.f * t + i);
                return pressure(t) * dry * smooth(from, from + .016f, t) * (1.f - smooth(to - .14f, to, t));
            };
            const float radius = em * (.026f + .066f * rnd(5 * i + 4));
            if (i < 30) ribbon(canvas, bristle, width, from, to, radius * 1.41f, 0xfff3e7cd, .78f * alpha);
            if (i > 30 && i % 6 == 2)
                ribbon(canvas, bristle, width, from, to, radius * .31f, 0xfff5dfbf, .79f * alpha);
            else
                ribbon(canvas, bristle, width, from, to, radius, i == 39 ? 0xffed3923 : 0xff080910, alpha);
        }
        const auto tip = [&](float u) {
            return smooth(tail, tail + .09f, u) * (1.f - smooth(head - .13f, head, u)) * (1.f - u);
        };
        ribbon(canvas, stroke, tip, tail, head, .085f * em, 0xff0b0b12, alpha);
    }
    for (int i = 0; i < 116; i++) {
        const float u = rnd(i * 7);
        float t = (p - u * .57f) / (.25f + .18f * rnd(i * 7 + 1));
        if (t <= 0.f || t >= 1.f) continue;
        auto v = Pt{.17f + .95f * rnd(i * 7 + 2), (i % 2 ? -1.f : 1.f) * (.28f + 1.15f * rnd(i * 7 + 3))};
        auto pos = stroke(u) + v * (em * (1.f - sq(1 - t))) + Pt{0, em * .38f * t * t};
        auto radius = em * (.008f + .062f * sq(rnd(i * 7 + 4))) * (1.f - .65f * t);
        float fade = 1.f - smooth(.44f, 1.f, t);
        SkColor shade = i % 6 ? 0xff080911 : 0xffd83522;
        canvas.drawCircle(pos.x(), pos.y(), radius * 1.33f, solid(0xfff0dfcc, .72f * fade));
        canvas.drawCircle(pos.x(), pos.y(), radius, solid(shade, fade));
        if (i % 4 == 0) needle(canvas, pos - v * (.17f * em * (1.f - t)), pos, radius * .82f, shade, fade);
    }
}

void Motion::lightningCut() const {
    // 电弧和裂口共用折线采样点，换帧或回拖不会换一条裂缝。
    const float left = ink.left() - .58f * em, span = ink.width() + 1.16f * em;
    const int n = std::clamp(int(span / em * 6.f), 12, 84);
    std::vector<Pt> points;
    points.reserve(n + 3);
    for (int j = 0; j <= n; j++) {
        float y = (rnd(j * 2) - .50f) * .47f + .093f * std::sin(float(j) * .85f);
        points.push_back({left + span * float(j) / n, ink.centerY() + y * em});
    }
    const float head = sat(p / .23f);
    const float release = sat((p - .28f) / .72f);
    const float strike = smooth(.14f, .23f, p) * (1.f - smooth(.23f, .43f, p));
    constexpr SkColor blue = 0xff5369ff, white = 0xffb6f6ff;
    if (release <= 0)
        body(1, white, strike * .81f);
    else {
        auto seam = points;
        seam.insert(seam.begin(), {std::min(left, frame.left()), points.front().y()});
        seam.push_back({std::max(left + span, frame.right()), points.back().y()});
        for (int side : {-1, 1}) {
            SkAutoCanvasRestore save(&canvas, true);
            float y = side < 0 ? frame.top() : frame.bottom();
            seam.resize(n + 3);
            seam.push_back({seam.back().x(), y});
            seam.push_back({seam.front().x(), y});
            float impulse = smooth(0, .24f, release);
            canvas.translate(side * em * (.08f * impulse + .25f * release),
                             side * em * (.13f * impulse + .69f * sq(release)));
            canvas.rotate(side * 5.f * sq(release), ink.centerX(), ink.centerY());
            canvas.clipPath(SkPath::Polygon(seam, true), SkClipOp::kIntersect, true);
            body(1.f - smooth(.25f, 1.f, release), 0xff8cbbff, .43f * impulse);
        }
    }
    const float charge = smooth(0, .02f, p) * (1.f - smooth(.32f, .72f, p));
    if (charge <= 0) return;
    auto bolt = [&](float t) {
        const float v = sat(t) * n;
        int i = std::min(n - 1, int(v));
        return points[i] + (points[i + 1] - points[i]) * (v - i);
    };
    auto width = [](float t) { return std::sqrt(sat(4.f * t * (1.f - t))); };
    beam(canvas, bolt, width, 0, head, .021f * em, blue, charge);
    star(canvas, bolt(head), .58f * em, white, charge * (1.f - smooth(.20f, .30f, p)));
    for (int j = 1; j < int(head * n); j += 2) {
        const float t = sat((p - .23f * j / n) / .50f);
        auto a = points[j];
        float side = j % 4 == 1 ? -1.f : 1.f;
        for (int k = 0; k < 5; k++) {
            float x = (rnd(19 * j + 3 * k) - .36f) * .38f;
            float y = side * (.08f + .19f * rnd(19 * j + 3 * k + 1));
            Pt b = a + Pt{x, y} * (em * smooth(0, .27f, t));
            float glow = charge * (1.f - smooth(.39f, 1.f, t));
            needle(canvas, a, b, em * .031f, blue, glow * .77f);
            needle(canvas, a, b, em * .012f, white, glow);
            if (k == 2) needle(canvas, b, b + Pt{-x, 1.28f * y} * em, .009f * em, white, glow);
            a = b;
        }
    }
}
} // namespace subtitle::skia::sword
