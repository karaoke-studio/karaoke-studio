#include "visual_exit.h"
#include "glyph_morph_shaders.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;
constexpr float tau = 6.2831853f;

float ease(float a, float b, float x) {
    const float t = std::clamp((x - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

SkVector direction(float angle) { return {std::cos(angle), std::sin(angle)}; }
SkVector normal(SkVector v) { return {-v.y(), v.x()}; }

sk_sp<SkRuntimeEffect> compile(const char* body) {
    SkString code(morph::common);
    code.append(body);
    auto result = SkRuntimeEffect::MakeForShader(code);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

// delay 和 sweep 均按动画总时长归一化，供文字变形和粒子轨迹共用。
struct Timing {
    int mode;
    float delay, sweep;
    const sk_sp<SkRuntimeEffect>& program;
};

Timing timingFor(VisualExitKind kind) {
    switch (kind) {
    case VisualExitKind::ButterflyFlight: {
        static const auto program = compile(morph::butterfly);
        return {0, .036f, .16f, program};
    }
    case VisualExitKind::DandelionDrift: {
        static const auto program = compile(morph::dandelion);
        return {1, .17f, .16f, program};
    }
    case VisualExitKind::BubblePop: {
        static const auto program = compile(morph::bubble);
        return {2, .012f, .11f, program};
    }
    case VisualExitKind::KoiSwim: {
        static const auto program = compile(morph::koi);
        return {3, .02f, .19f, program};
    }
    default: throw std::logic_error("Unknown glyph morph");
    }
}

struct Mark {
    SkPoint sample;
    float opacity;
    bool part = false;
    bool alternate = false;
};

// 纹理坐标的整数部分定位原笔画，小数部分沿曲面连续插值，一次提交整行。
// 每个采样点最多 30 个顶点（锦鲤的 15 对脊柱截面），2048 个点可用 16 位索引。
struct Mesh {
    std::vector<SkPoint> points, tex;
    std::vector<SkColor> colors;
    std::vector<std::uint16_t> indices;

    void section(const Mark& mark, SkPoint center, SkVector half, float u, bool first, float light = 1.f) {
        const auto a = unsigned(255.f * std::clamp(mark.opacity, 0.f, 1.f));
        const auto c = unsigned(255.f * std::clamp(light, 0.f, 1.f));
        for (float side : {-1.f, 1.f}) {
            points.push_back(center + half * side);
            tex.push_back({(mark.part ? -1.f : 1.f) * (std::floor(mark.sample.x()) + .5f + .40f * u),
                           (mark.alternate ? -1.f : 1.f) * (std::floor(mark.sample.y()) + .5f + .40f * side)});
            colors.push_back(SkColorSetARGB(a, c, c, c));
        }
        if (!first)
            for (int k : {4, 2, 3, 3, 2, 1}) indices.push_back(std::uint16_t(points.size() - k));
    }

    void quad(const Mark& mark, SkPoint center, SkVector x, SkVector y) {
        section(mark, center - x, y, -1.f, true);
        section(mark, center + x, y, 1.f, false);
    }

    void draw(SkCanvas& canvas, const sk_sp<SkRuntimeEffect>& program, const sk_sp<SkShader>& source,
              float p, float em) const {
        if (points.empty()) return;
        auto mesh = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(points.size()), points.data(),
                                       tex.data(), colors.data(), int(indices.size()), indices.data());
        SkRuntimeShaderBuilder shader(program);
        shader.child("content") = source;
        shader.uniform("p") = p;
        shader.uniform("em") = em;
        SkPaint paint;
        paint.setShader(shader.makeShader());
        canvas.drawVertices(mesh, SkBlendMode::kModulate, paint);
    }
};

struct Flight {
    unsigned index, glyph;
    int rank;
    SkPoint start;
    float t, em, size, phase, lateral;
    bool lingering;

    float random(unsigned salt) const { return fxUnitHash(index, salt); }
    float fade(float end) const { return ease(0.f, .10f, t) * (1.f - ease(end, 1.f, t)); }
    void spark(Mesh& trail, SkPoint center, float radius, float alpha, bool gold = false) const {
        trail.quad({start, alpha, false, gold}, center, {radius, 0}, {0, radius});
    }
};

void butterfly(const Flight& f, Mesh& figures, Mesh& trail) {
    const float t = f.t;
    const float side = f.random(42) + .35f * f.lateral < .5f ? -1.f : 1.f;
    const float beat = f.phase + tau * (2.8f + 2.6f * f.random(43)) * t;
    const float sway = f.phase + 6.f * t;
    const float travel = t * (1.55f - .55f * t);
    const float x = side * (.39f + 1.65f * f.random(44)) * travel
                  + .33f * (std::sin(sway) - std::sin(f.phase)) * t;
    const float y = -(.6f + 2.23f * f.random(45)) * travel + .32f * std::sin(sway) * t
                  + .061f * std::cos(beat) * ease(0.f, .22f, t);
    const auto center = f.start + SkVector{x, y} * f.em;
    const float alpha = f.fade(f.lingering ? .85f : f.rank == 0 ? .66f : .50f);
    if (f.rank > 3) {
        f.spark(trail, center, std::max(2.f, f.size * .41f), alpha * (.65f + .31f * std::sin(beat)));
        return;
    }
    const float span = f.size * (.22f + .47f * ease(0.f, .21f, t));
    const auto across = direction(.59f * side + .44f * std::sin(sway));
    const auto down = normal(across);
    const bool lilac = f.random(46) < .43f;
    f.spark(trail, center, span * 1.30f, alpha * .32f);
    // 两翼绕胸部拍动，翼尖稍微滞后。侧倾时两边的投影宽度不同，身体和触角保持稳定。
    for (float sign : {-1.f, 1.f}) {
        const float bank = .22f * sign * std::sin(sway);
        const Mark wing{f.start, alpha, false, lilac};
        for (int j = 0; j <= 5; ++j) {
            const float u = .20f * j;
            const float opening = .5f + .5f * std::cos(beat - .48f * u + bank);
            const float extent = (.15f + .85f * opening) * (1.f + .47f * bank);
            const float lift = (.29f * (1.f - opening) + .075f * std::sin(beat)) * u;
            const auto hinge = center + (across * (sign * u * extent) - down * lift) * span;
            figures.section(wing, hinge, down * (.79f * span), 2.f * u - 1.f, j == 0, .66f + .34f * opening);
        }
    }
    figures.quad({f.start, alpha, true}, center, across * (span * .19f), down * (span * .68f));
}

void dandelion(const Flight& f, Mesh& figures, Mesh& trail) {
    const float t = f.t;
    const float sway = f.phase + t * (4.1f + 1.3f * f.random(42));
    const float x = (.64f + 2.01f * f.random(43)) * t + .30f * t * std::sin(sway);
    const float y = -(1.82f + 1.43f * f.random(44)) * t + 1.28f * t * t + .39f * t * std::cos(sway);
    const auto center = f.start + SkVector{x, y} * f.em;
    const float alpha = f.fade(.55f + .17f * f.random(45));
    if (f.rank > 4) {
        f.spark(trail, center, std::max(2.2f, f.size * .34f), alpha * .70f, true);
        return;
    }
    const float size = std::max(3.5f, f.size * (.16f + .43f * ease(0.f, .22f, t)));
    const auto axis = direction(.21f + .42f * std::sin(sway) + .18f * std::cos(f.phase + 10.f * t));
    const auto stem = normal(axis);
    const float tilt = .84f + .15f * std::cos(sway);
    figures.quad({f.start, alpha, f.rank > 1, f.rank == 1}, center, axis * size, stem * (size * tilt));
    f.spark(trail, center - stem * (.50f * size), size * .88f, alpha * .24f, true);
}

void bubble(const Flight& f, Mesh& figures, Mesh& trail) {
    const float t = f.t;
    const float drift = f.phase + 6.f * t;
    const float x = (.61f * f.lateral + 1.42f * f.random(42) - .71f) * t
                  + .21f * (std::sin(drift) - std::sin(f.phase));
    const float y = -(.96f + 2.16f * f.random(43)) * t * (.71f + .29f * t);
    const auto center = f.start + SkVector{x, y} * f.em;
    const float alpha = ease(0.f, .11f, t);
    const float size = std::max(2.6f, f.size * (.10f + .30f * ease(0.f, .24f, t) + .075f * t));
    if (f.rank > 7 || f.size < 8.f) {
        f.spark(trail, center, size, f.fade(.61f));
        return;
    }
    const float wobble = 1.f + .045f * std::sin(f.phase + 17.f * t);
    if (t < .90f) {
        figures.quad({f.start, alpha * (1.f - ease(.84f, .90f, t)), f.rank >= 2, f.random(44) < .5f},
                     center, {size * wobble, 0.f}, {0.f, size / wobble});
    }
    if (t > .84f) {
        const float burst = (t - .84f) / .16f;
        const float live = ease(0.f, .21f, burst) * (1.f - ease(.28f, 1.f, burst));
        const float r = size * (1.f + .54f * burst);
        trail.quad({f.start, live, true, true}, center, {r, 0.f}, {0.f, r});
        for (int j = 0; j < 5; ++j) {
            const auto drop = center + direction(f.phase + tau * j * .2f) * (size * (.80f + 1.14f * burst));
            f.spark(trail, drop, std::max(2.f, .14f * size), live);
        }
    }
}

void koi(const Flight& f, Mesh& figures, Mesh& trail, bool vertical) {
    const float t = f.t;
    const float side = f.lateral < 0.f ? -1.f : 1.f;
    // 相邻文字的主鱼走相反的弧线，伴游的小鱼在内侧错开。
    const float speed = side * (1.89f + .94f * std::abs(f.lateral) + .34f * f.random(42));
    const float lane = (f.glyph + f.rank) % 2 ? -1.f : 1.f;
    const float arc = lane * ((f.rank == 0 ? 1.49f : .29f) + .57f * f.random(44));
    const float turn = 1.56f + 1.25f * f.random(45);
    const float y = arc * (std::sin(turn * t) + .18f * t);
    const float dy = arc * (turn * std::cos(turn * t) + .18f);
    const auto center = f.start + (vertical ? SkVector{-y, speed * t} : SkVector{speed * t, y}) * f.em;
    const auto heading = direction(std::atan2(dy, speed) + (vertical ? .25f * tau : 0.f));
    const auto across = normal(heading);
    const float alpha = f.fade(.68f);
    if (f.rank > 1) {
        const float lag = t * (1.1f + .62f * f.random(46));
        const auto foam = center - heading * (f.em * lag) + across * (t * f.em * .31f * std::sin(f.phase));
        f.spark(trail, foam, std::max(2.f, f.size * .29f), alpha * .69f);
        return;
    }

    const float length = f.size * (.40f + 1.04f * ease(0.f, .24f, t));
    const float beat = f.phase + tau * (1.73f + 1.08f * f.random(47)) * t;
    const float scale = length * .244f;
    const Mark fish{f.start, alpha, f.random(48) < .33f, f.random(49) < .38f};
    // 沿弧线的切向游动。摆幅从头到尾逐渐增大，截面随局部脊柱旋转，斑纹不会滑动。
    SkPoint tail = center;
    for (int j = 0; j <= 14; ++j) {
        const float u = float(j) / 14.f;
        const float wave = beat - 5.3f * u;
        const float amplitude = .014f + .174f * u * u;
        const float offset = amplitude * std::sin(wave);
        const float slope = .348f * u * std::sin(wave) - 5.3f * amplitude * std::cos(wave);
        const auto spine = center + (heading * (.42f - u) + across * offset) * length;
        const auto fin = (across + heading * (.51f * slope)) * (scale / std::sqrt(1.f + .26f * slope * slope));
        figures.section(fish, spine, fin, 2.f * u - 1.f, j == 0);
        if (j == 10) tail = spine;
    }
    const float ripple = f.em * (.18f + 1.14f * t);
    trail.quad({f.start, alpha * (1.f - ease(.20f, .73f, t)) * .56f, true}, f.start,
               {ripple, 0.f}, {0.f, ripple * .56f});
    trail.quad({f.start, alpha * .55f, true}, tail, heading * (length * .45f), across * (length * .27f));
}

void dissolve(SkCanvas& canvas, const SkImage& source, const sk_sp<SkShader>& content, const Timing& timing,
              SkV2 center, SkV2 axis, float p, float em) {
    if (p > timing.delay + timing.sweep + .24f) return;
    static const auto program = compile(morph::releaseInk);
    SkRuntimeShaderBuilder shader(program);
    shader.child("content") = content;
    shader.uniform("p") = p;
    shader.uniform("em") = em;
    shader.uniform("mode") = timing.mode;
    shader.uniform("delay") = timing.delay;
    shader.uniform("sweep") = timing.sweep;
    shader.uniform("axis") = axis;
    shader.uniform("center") = center;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawRect(SkRect::MakeWH(source.width(), source.height()).makeOutset(.24f * em, .24f * em), paint);
}
} // namespace

void VisualExit::drawGlyphMorph(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
                                bool vertical, std::span<const BurstSeed> seeds) const {
    const auto timing = timingFor(kind);
    const SkV2 center{ink.centerX(), ink.centerY()};
    const float scale = 2.f / std::max(1.f, vertical ? ink.height() : ink.width());
    const SkV2 axis = vertical ? SkV2{0.f, scale} : SkV2{scale, 0.f};
    auto content = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions(SkFilterMode::kLinear));
    dissolve(canvas, source, content, timing, center, axis, p, em);

    Mesh figures, trail;
    // 最大的一只蝴蝶在其余蝶群散去后多停留一拍，回拖时不会换位置。
    const auto last = kind == VisualExitKind::ButterflyFlight
        ? std::ranges::max_element(seeds, {}, &BurstSeed::length) : seeds.end();
    unsigned glyph = 0;
    for (unsigned i = 0; i < seeds.size(); ++i) {
        const auto& seed = seeds[i];
        if (!seed.rank) ++glyph;
        const auto start = SkPoint{ink.left(), ink.top()} + seed.offset;
        if (start.x() < 0 || start.y() < 0 || start.x() >= source.width() || start.y() >= source.height()) continue;
        const float lateral = std::clamp((start.x() - center.x) * axis.x + (start.y() - center.y) * axis.y, -1.f, 1.f);
        const float delay = timing.delay + timing.sweep * (kind == VisualExitKind::DandelionDrift ? lateral : std::abs(lateral));
        const float born = delay + .034f + .072f * fxUnitHash(i, 50);
        const bool lingering = last != seeds.end() && &seed == &*last;
        const float end = kind == VisualExitKind::ButterflyFlight
            ? (lingering ? 1.f : .72f + .20f * fxUnitHash(i, 51))
            : (seed.rank == 0 ? .91f + .09f * fxUnitHash(i, 51) : .69f + .28f * fxUnitHash(i, 51));
        if (p <= born || p >= end) continue;
        const Flight f{i, glyph, seed.rank, start, (p - born) / (end - born), em, em * seed.length,
                       tau * fxUnitHash(i, 52), lateral, lingering};
        switch (kind) {
        case VisualExitKind::ButterflyFlight: butterfly(f, figures, trail); break;
        case VisualExitKind::DandelionDrift: dandelion(f, figures, trail); break;
        case VisualExitKind::BubblePop: bubble(f, figures, trail); break;
        case VisualExitKind::KoiSwim: koi(f, figures, trail, vertical); break;
        default: break;
        }
    }
    static const auto accent = compile(morph::accent);
    trail.draw(canvas, accent, content, p, em);
    figures.draw(canvas, timing.program, content, p, em);
}
} // namespace subtitle::skia
