#include "sword_motion.h"

namespace subtitle::skia::sword {
// 去刀留痕，回刀到达交点后才弹开四片。
void Motion::swallowReturn() const {
    const Pt m = center();
    const float rx = .5f * ink.width() + em * .88f, ry = em * 1.06f;
    const float hit = smooth(.31f, .35f, p) * (1.f - smooth(.36f, .53f, p));
    const float snap = smooth(.365f, .535f, p);
    const float spread = sat((p - .365f) / .635f);
    const float fly = .165f * snap + .09f * spread + 1.11f * sq(spread);
    constexpr SkColor red = 0xffff225a, orange = 0xffff753e;
    if (p <= .365f)
        body(1, 0xffffdee1, hit * .5f);
    else {
        const float far = 6.f;
        const Pt corner[] = {{-rx, -ry}, {rx, -ry}, {rx, ry}, {-rx, ry}};
        const Pt v[] = {{-.14f, -.85f}, {1.04f, -.06f}, {.14f, .96f}, {-1.04f, .06f}};
        for (int j = 0; j < 4; j++) {
            SkAutoCanvasRestore pop(&canvas, true);
            auto off = v[j] * (em * fly);
            canvas.translate(off.x(), off.y());
            canvas.rotate((j % 2 ? -1.f : 1.f) * 6.f * sq(spread), m.x(), m.y());
            Pt tri[] = {m, m + corner[j] * far, m + corner[(j + 1) % 4] * far};
            canvas.clipPath(SkPath::Polygon(tri, true), SkClipOp::kIntersect, true);
            body(1 - smooth(.18f, 1.f, spread), 0xffff8487, .48f * hit + .46f * spread);
        }
    }
    for (int k = 0; k < 2; k++) {
        float dt = p - (k ? .22f : 0.f), head = sat(dt / .20f);
        float a = smooth(.0f, .034f, dt) * (1 - smooth(k ? .20f : .35f, k ? .48f : .61f, dt));
        if (a <= .001f) continue;
        const auto line = [&](float t) { return m + Pt{(k ? -rx : rx) * (t * 2.f - 1), ry * (1.f - 2 * t)}; };
        const auto taper = [&](float t) { return std::pow(sat(4 * t * (1 - t)), .65f); };
        for (int j : {-1, 1}) {
            auto edge = [&](float t) { return line(t) + Pt{0, j * (.05f + .11f * std::abs(t - .5f)) * em}; };
            ribbon(canvas, edge, taper, .04f, head, .008f * em, k ? orange : red, .55f * a);
        }
        beam(canvas, line, taper, .0f, head, em * (.0165f + hit * .006f), k ? orange : red, a);
        star(canvas, line(head), .42f * em, k ? orange : red, a * (1 - smooth(.91f, 1.f, head)), k ? .20f : -.20f);
    }
    const float boom = std::max(0.f, (p - .317f) / .683f);
    if (boom > 0.f) {
        for (int j = 0; j < 57; j++) {
            float b = boom / (.45f + .54f * rnd(8 * j)), angle = rnd(8 * j + 1) * 2.f * pi;
            if (b >= 1) continue;
            Pt dir = {std::cos(angle) * 1.75f, std::sin(angle) * .81f};
            Pt center =
                m + dir * (em * (.35f + 2.15f * rnd(8 * j + 2)) * (1.f - sq(1.f - b))) + Pt{0, .19f * b * b * em};
            needle(canvas, center, center - dir * (em * (.024f + .28f * rnd(8 * j + 4)) * (1.f - b)),
                   em * (.005f + .014f * rnd(8 * j + 3)), j % 4 ? 0xffff9257 : 0xffffe8b8,
                   1 - smooth(.27f, 1.f, b));
        }
    }
    gleam(canvas, m, em * 2.6f, red, .85f * hit, .24f);
    star(canvas, m, em * 1.16f, orange, hit, .04f);
    star(canvas, m, em * .72f, red, hit, pi * .49f);
}

// 双刀同一时刻从左右上方落下，刀光和切片共用相对书写轴的 25° 斜率。
void Motion::twinBlades() const {
    const Pt m = center();
    constexpr float angle = 25.f * pi / 180.f;
    const float ry = 1.94f * em;
    const float rx = ry / std::tan(angle);
    const float sweep = sat((p - .014f) / .235f);
    const float head = std::lerp(sweep, smooth(0, 1, sweep), .34f);
    const float strike = smooth(.10f, .139f, p) * (1.f - smooth(.145f, .295f, p));

    // 刀尖交错、整道刀痕亮起后，再沿两个切面弹开。注音随所在的切片移动。
    constexpr float release = .322f;
    if (p <= release) {
        body(1.f, 0xffffedcf, .20f * strike);
    } else {
        const float kick = smooth(release, .485f, p);
        const float flight = sat((p - release) / .678f);
        const float drift = em * (.175f * kick + .24f * flight + .925f * sq(flight));
        const float fade = 1.f - smooth(.49f, 1.f, p);
        const Pt corners[] = {{-rx, -ry}, {rx, -ry}, {rx, ry}, {-rx, ry}};
        const Pt directions[] = {{.075f, -.965f}, {.93f, .20f}, {-.085f, 1.11f}, {-.93f, -.20f}};
        const float far = std::max(frame.width() / rx, frame.height() / ry) + 2.f;
        for (int i = 0; i < 4; ++i) {
            SkAutoCanvasRestore save(&canvas, true);
            const auto shift = directions[i] * drift;
            canvas.translate(shift.x(), shift.y() + .23f * em * sq(flight));
            canvas.rotate((i % 2 ? 1 : -1) * 5.4f * sq(flight), m.x(), m.y());
            const Pt tri[] = {m, m + corners[i] * far, m + corners[(i + 1) % 4] * far};
            canvas.clipPath(SkPath::Polygon(tri, true), SkClipOp::kIntersect, true);
            body(fade, (i == 3 || i == 0) ? 0xffbce6ff : 0xffffd5ad, .18f * kick);
        }
    }

    const float glow = smooth(.005f, .041f, p) * (1.f - smooth(.32f, .731f, p));
    if (glow > .001f) {
        const float edge = 1.f - .29f * smooth(.37f, .7f, p);
        const float energy = glow * (1.f - smooth(.42f, .71f, p) * .45f);
        const float core = em * (.030f + .008f * strike) * (.44f + .56f * energy);
        const float tip = smooth(0, .044f, p) * (1.f - smooth(.205f, .274f, p));
        const float length = std::hypot(ry, rx);
        const auto slim = [](float u) { return sat(4.f * u * (1 - u)); };
        const auto taper = [&](float u) { return std::sqrt(slim(u)); };
        for (float side : {-1.f, 1.f}) {
            const SkColor hue = side > 0 ? 0xff128cff : 0xffff641a;
            const SkColor rim = side > 0 ? 0xff84eaff : 0xffffc264;
            const auto at = [&](float u) { return m + Pt{side * rx, ry} * ((2 * u - 1) * edge); };
            const Pt normal = {side * ry / length, -rx / length};
            const auto flank = [&](float u) { return at(u) + normal * (em * .050f * sq(taper(u))); };
            const auto rimline = [&](float u) {
                return at(u) + normal * (em * (.106f + .036f * u) * sq(taper(u)));
            };
            ribbon(canvas, flank, slim, 0, head, em * .074f, hue, .58f * energy);
            ribbon(canvas, rimline, slim, 0, head, em * .008f, rim, .87f * energy);
            beam(canvas, at, taper, 0, head, core, hue, glow);
            gleam(canvas, at(head), em * .58f, rim, tip);
            needle(canvas, at(std::max(0.f, head - .20f)), at(head), em * .033f, 0xfffaffff, tip * .96f);
        }
    }
    gleam(canvas, m, em * 1.47f, 0xfffff2ca, .85f * strike);
    gleam(canvas, m, em * .62f, 0xfffff7d5, .56f * glow * smooth(.10f, .14f, p));

    // 从交锋点向外溅出蓝金火花，回拖到同一帧时轨迹保持一致。
    for (int j = 0; j < 61; ++j) {
        const int k = 11 * j;
        const float t = (p - .131f - .049f * rnd(k)) / (.25f + .50f * rnd(k + 1));
        if (t <= 0 || t >= 1) continue;
        const float theta = 2 * pi * rnd(k + 2);
        const Pt dir = {std::cos(theta), std::sin(theta)};
        const float speed = .34f + sq(rnd(k + 3)) * 1.89f;
        const Pt pos = m + dir * (speed * em * (1.f - sq(1 - t))) + Pt{0, em * .39f * t * t};
        const SkColor tint = j % 2 ? 0xffffbc69 : 0xff80dfff;
        const float alpha = (1.f - smooth(.15f, 1.f, t)) * .94f;
        needle(canvas, pos - dir * (em * (.055f + .22f * rnd(k + 4)) * (1 - t)), pos,
               em * (.006f + .010f * rnd(k + 5)), tint, alpha);
        if (j % 8 == 0) gleam(canvas, pos, .066f * em, tint, .64f * alpha);
    }
}

// 字面沿弧线的切向压扁，再由刀尾从起点逐渐收光。
void Motion::crescentSlash() const {
    const auto m = center();
    const float span = ink.width() + em * 2.f;
    const float head = sat(p / .54f);
    const float tail = smooth(.48f, 1.f, p);
    constexpr SkColor amber = 0xffffa523, sun = 0xffffd86a, straw = 0xfffff4bf;
    const auto arc = [&](float u) {
        float t = 2 * u - 1;
        return m + Pt{span * (u - .5f), em * (.45f - 1.46f * t * t - .32f * t)};
    };
    const auto taper = [&](float u) {
        return std::sqrt(sat(4.f * (u - tail) * (1.f - u) / (sq(1 - tail) + .000001f)));
    };
    for (int j = 0; j < int(cells.size()); j++) {
        auto cell = cells[j];
        auto anchor = cell.centerX();
        const float u = (anchor - m.x()) / span + .5f;
        const float t = sat((p - std::max(0.f, u * .54f - .038f)) / .226f), fold = smooth(.07f, .97f, t);
        const float ang = std::atan2((-5.84f * (2 * u - 1) - .64f) * em, span) * 57.2958f;
        if (t >= .997f) continue;
        const auto to = arc(u + .05f * sq(t));
        const float lift = em * .12f * std::sin(t * pi);
        const float alpha = 1.f - smooth(.60f, 1.f, t);
        SkAutoCanvasRestore save(&canvas, true);
        canvas.translate(std::lerp(anchor, to.x(), fold), std::lerp(m.y(), to.y(), fold) - lift);
        canvas.rotate(ang * fold);
        canvas.scale(1.f + .16f * fold, 1.f - .975f * fold);
        canvas.translate(-anchor, -m.y());
        canvas.clipRect(cellRect(j));
        body(alpha, sun, smooth(.02f, .71f, t));
    }
    const float light = smooth(0, .046f, p) * (1.f - smooth(.85f, 1.f, p));
    const float a0 = tail, a1 = head;
    if (a0 >= a1 || light < .003f) return;
    auto reflect = [&](float u) { return arc(u) + Pt{0, -.084f * em * sq(taper(u))}; };
    auto inside = [&](float u) { return arc(u) + Pt{0, -.042f * em * sq(taper(u))}; };
    ribbon(canvas, inside, [&](float u) { return sq(taper(u)); }, a0, a1, .049f * em, amber, .79f * light);
    ribbon(canvas, inside, [&](float u) { return sq(taper(u)); }, a0, a1, .033f * em, sun, .77f * light);
    beam(canvas, arc, taper, a0, a1, .016f * em, amber, light);
    ribbon(canvas, reflect, taper, a0, a1, .010f * em, straw, .97f * light);
    for (int j = 0; j < 4; j++) {
        const float d = (.14f + .065f * j) * (j == 1 || j == 3 ? 1.f : -1.f);
        auto edge = [&](float t) {
            return arc(t) + Pt{0, em * d * sq(taper(t)) * (.75f + .17f * std::sin(6 * t + 2 * j + p * 8.f))};
        };
        ribbon(canvas, edge, taper, std::min(1.f, a0 + .022f * j), std::max(0.f, a1 - .014f * j),
               .010f * em / (j * .41f + 1.f), j % 2 ? sun : straw, light * (.78f - .1f * j));
    }
    for (int j = 0; j < 135; j++) {
        float u = .025f + .94f * rnd(j * 11), birth = u * .54f + .085f * rnd(j * 11 + 1);
        float t = (p - birth) / (.20f + .25f * rnd(j * 11 + 2));
        if (t <= 0 || t >= 1) continue;
        float b = 1.f - sq(1 - t), q = u + (.015f + .071f * rnd(11 * j + 3)) * b;
        const float height = .16f + .77f * rnd(j * 11 + 4);
        Pt pos = arc(q) + Pt{0, em * ((j % 5 == 0 ? .34f : -1.f) * height * b + .185f * t * t)};
        const float alpha = smooth(0, .1f, t) * (1.f - smooth(.38f, 1.f, t));
        if (j % 8 == 0)
            star(canvas, pos, em * (.048f + .114f * rnd(j * 11 + 6)) * alpha, amber, alpha, .25f + .8f * t);
        else {
            float r = em * (.0048f + .013f * rnd(j * 11 + 7));
            canvas.drawCircle(pos.x(), pos.y(), r, solid(j % 3 ? sun : straw, alpha));
            if (j % 4 == 0) gleam(canvas, pos, em * .115f, amber, alpha * .78f);
        }
    }
    star(canvas, arc(head), em * .50f, amber, (1.f - smooth(.50f, .61f, p)) * light, -.36f);
    if (tail > .001f) star(canvas, arc(tail), .29f * em, sun, light * smooth(0, .18f, tail), -.43f);
}

// 剑尖、字形切片和落点水纹使用同一时钟，少量字也走完整段动作。
void Motion::swordRain() const {
    constexpr SkColor aqua = 0xff21e5fa, blue = 0xff2397ff, ice = 0xffdbffff;
    const int count = int(cells.size());
    const float ground = ink.bottom() + em * .076f;
    for (int j = 0; j < count; j++) {
        const float delay = .50f * j / std::max(count - 1, 1);
        const float age = (p - delay) * (count == 1 ? .5f : 1.f);
        const float q = sat((age - .135f) / .32f);
        const auto cell = cellRect(j);
        const float x = std::round(cells[j].centerX());
        if (q > .998f || cell.isEmpty()) continue;
        if (q <= 0) {
            SkAutoCanvasRestore sc(&canvas, true);
            canvas.clipRect(cell);
            body(1, ice, smooth(.075f, .135f, age) * .83f);
            continue;
        }
        for (int d : {-1, 1}) {
            SkAutoCanvasRestore sc(&canvas, true);
            float spread = 1.f - sq(1.f - q);
            const float y = em * (1.35f * sq(q) - .095f * std::sin(pi * q));
            canvas.translate(d * em * (.14f * spread + .12f * q), y);
            canvas.rotate(19.f * d * spread, x, ink.centerY());
            auto part = cell;
            const float split = std::clamp(x, cell.left(), cell.right());
            if (d < 0)
                part.fRight = split;
            else
                part.fLeft = split;
            canvas.clipRect(part, SkClipOp::kIntersect, true);
            body(1 - smooth(.14f, .94f, q), aqua, .27f + .56f * q);
        }
    }
    for (int j = 0; j < count; j++) {
        float age = (p - .50f * j / std::max(count - 1, 1)) * (count == 1 ? .5f : 1.f);
        if (age < 0 || age >= .50f) continue;
        float x = std::round(cells[j].centerX());
        const float t = sat(age / .17f);
        const float tip = ground - em * 2.78f * (1.f - t * (.68f + .32f * t));
        const float focus = smooth(.004f, .053f, age) * (1 - smooth(.176f, .315f, age));
        if (focus > .001f) {
            auto spine = [&](float u) { return Pt{x, tip - u * em * (2.5f - .62f * t)}; };
            auto taper = [](float u) { return std::sqrt(sat(3.5f * u * (1 - u))); };
            beam(canvas, spine, taper, 0.f, 1.f, .021f * em, blue, focus);
            float width = em * .054f * focus;
            auto sword = [&](float u, float v) { return Pt{x + u * width, tip - em * v}; };
            poly(canvas,
                 {sword(0, 0), sword(-1, .29f), sword(-.68f, 1.26f), sword(0, 1.31f), sword(.68f, 1.26f),
                  sword(1, .29f)},
                 ice, focus);
            poly(canvas, {sword(0, 0), sword(.98f, .29f), sword(.67f, 1.26f), sword(0, 1.23f)}, aqua, focus);
            poly(canvas,
                 {sword(0, 1.17f), sword(-3.58f, 1.35f), sword(-.62f, 1.28f), sword(0, 1.39f), sword(.62f, 1.28f),
                  sword(3.58f, 1.35f)},
                 aqua, focus);
            needle(canvas, sword(-2.96f, 1.34f), sword(0, 1.235f), em * .011f, ice, focus);
            needle(canvas, sword(2.96f, 1.34f), sword(0, 1.235f), em * .011f, ice, focus);
            needle(canvas, sword(0, 1.235f), sword(0, 1.71f), em * .023f, ice, focus);
            star(canvas, sword(0, 1.27f), em * .18f, aqua, focus, 0);
            star(canvas, sword(0, .018f), em * .27f, aqua, focus, .014f);
        }
        const float k = (age - .168f) / .33f;
        if (k <= 0 || k >= 1) continue;
        const Pt point = {x, ground};
        const float burst = 1.f - smooth(.0f, .56f, k);
        gleam(canvas, point, em * .91f, aqua, burst, .30f);
        star(canvas, point, .44f * em, blue, burst, 0);
        const float wave = em * (.10f + .51f * (1.f - sq(1.f - k)));
        auto ring = solid(aqua, (1.f - smooth(.05f, .77f, k)) * .93f);
        ring.setStyle(SkPaint::kStroke_Style);
        ring.setStrokeWidth(1.6f);
        canvas.drawOval(SkRect::MakeLTRB(x - wave, ground - wave * .105f, x + wave, ground + wave * .105f), ring);
        for (int i = 0; i < 18; i++) {
            const int seed = 213 * j + 8 * i;
            float b = k / (.46f + .53f * rnd(seed));
            if (b >= 1) continue;
            const float vx = (i % 2 ? -1.f : 1.f) * (.08f + .68f * rnd(seed + 1));
            const float vy = -.22f - .93f * rnd(seed + 2);
            Pt at = point + Pt{vx * b, vy * b + .69f * b * b} * em;
            Pt vec = Pt{vx, vy + 1.38f * b} * (em * (.035f + .13f * rnd(seed + 3)));
            needle(canvas, at - vec, at, em * (.006f + .012f * rnd(seed + 4)), i % 3 ? aqua : ice,
                   1.f - smooth(.5f, 1.f, b));
        }
    }
}

} // namespace subtitle::skia::sword
