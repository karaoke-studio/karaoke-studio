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
    bool along = false;
};

Timing timingFor(VisualExitKind kind) {
    switch (kind) {
    case VisualExitKind::ButterflyFlight: {
        static const auto program = compile(morph::butterfly);
        return {0, .036f, .16f, program};
    }
    case VisualExitKind::DandelionDrift: {
        static const auto program = compile(morph::dandelion);
        return {1, .17f, .16f, program, true};
    }
    case VisualExitKind::BubblePop: {
        static const auto program = compile(morph::bubble);
        return {2, .012f, .11f, program};
    }
    case VisualExitKind::FireflyDance: {
        static const auto program = compile(morph::firefly);
        return {3, 0.f, .16f, program};
    }
    case VisualExitKind::PaperCrane: {
        static const auto program = compile(morph::paper);
        return {4, .125f, .125f, program, true};
    }
    case VisualExitKind::GoldLeaf: {
        static const auto program = compile(morph::foil);
        return {5, .14f, .14f, program, true};
    }
    case VisualExitKind::LightThreads: {
        static const auto program = compile(morph::thread);
        return {6, .155f, .155f, program, true};
    }
    case VisualExitKind::GlassChime: {
        static const auto program = compile(morph::glass);
        return {7, 0.f, .18f, program};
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
// 折纸的三角面使用重心坐标，光丝、翅膀等使用成对的截面。
struct Mesh {
    std::vector<SkPoint> points, tex;
    std::vector<SkColor> colors;
    std::vector<std::uint16_t> indices;

    void vertex(const Mark& mark, SkPoint point, float u, float v, float light) {
        const auto a = unsigned(255.f * std::clamp(mark.opacity, 0.f, 1.f));
        const auto c = unsigned(255.f * std::clamp(light, 0.f, 1.f));
        points.push_back(point);
        tex.push_back({(mark.part ? -1.f : 1.f) * (std::floor(mark.sample.x()) + .5f + .40f * u),
                       (mark.alternate ? -1.f : 1.f) * (std::floor(mark.sample.y()) + .5f + .40f * v)});
        colors.push_back(SkColorSetARGB(a, c, c, c));
    }

    void fold(const Mark& mark, SkPoint a, SkPoint b, SkPoint c, float light) {
        const auto first = points.size();
        vertex(mark, a, 0, 0, light * .91f);
        vertex(mark, b, 1, 0, light);
        vertex(mark, c, 0, 1, light * 1.09f);
        for (int k : {0, 1, 2}) indices.push_back(std::uint16_t(first + k));
    }

    void section(const Mark& mark, SkPoint center, SkVector half, float u, bool first, float light = 1.f) {
        for (float side : {-1.f, 1.f}) vertex(mark, center + half * side, u, side, light);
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
    unsigned index;
    int rank;
    SkPoint start;
    float t, em, size, phase, lateral;
    bool lingering, small, vertical;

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
        trail.quad({f.start, live, true}, center, {r, 0.f}, {0.f, r});
        for (int j = 0; j < 5; ++j) {
            const auto drop = center + direction(f.phase + tau * j * .2f) * (size * (.80f + 1.14f * burst));
            f.spark(trail, drop, std::max(2.f, .14f * size), live);
        }
    }
}

// 先在笔画上逐点亮起，稍停后才升空。余光取自同一条轨迹，任意跳帧无需保存历史。
void firefly(const Flight& f, Mesh& figures) {
    if (f.rank >= (f.small ? 3 : 21)) return;
    const float t = f.t;
    const float loop = 5.1f + 4.5f * f.random(61);
    const float dx = 1.07f * f.lateral + 2.5f * (f.random(62) - .5f);
    const float dy = -.40f - 2.33f * f.random(63);
    const float span = f.em * (f.small ? .49f : 1.f);
    const float rest = .035f + .06f * f.random(67);
    const auto position = [&](float age) {
        const float u = age * ease(rest, rest + .22f, age);
        const float a = f.phase + u * loop;
        const float radius = (.14f + .36f * f.random(64)) * ease(0.f, .36f, u);
        return f.start + SkVector{u * dx + radius * std::sin(a),
                                  u * dy + .73f * radius * std::cos(a)} * span;
    };
    const auto center = position(t);
    const auto tangent = position(t + .012f) - center;
    const auto axis = direction(std::atan2(tangent.y(), tangent.x()));
    const float breath = .5f + .5f * std::cos(f.phase + t * (10.f + 6.f * f.random(65)));
    const bool close = f.rank < 4 && !f.small;
    const float opening = ease(rest, rest + .18f, t);
    const float size = std::max(4.5f, (.25f * f.size + (close ? .21f : .066f) * span)
                                * (.79f + .32f * breath) * (.62f + .38f * opening));
    const float alpha = f.fade(.68f) * std::lerp(.77f, .40f + .60f * breath, opening);
    const bool lime = f.random(66) < .44f;
    if (close && opening > 0.f) {
        for (int i = 3; i >= 1; --i) {
            const float u = t - .018f * i;
            if (u <= 0.f) continue;
            const float r = size * (.59f - .11f * i);
            figures.quad({f.start, alpha * opening * (.43f - .1f * i), false, lime}, position(u), {r, 0}, {0, r});
        }
    }
    figures.quad({f.start, alpha, close, lime}, center, axis * size, normal(axis) * size);
}

// 纸鹤由折面组成。首尾从菱形纸坯中伸出，双翼绕背脊转动，前后翼按视角分别投影。
void crane(const Flight& f, Mesh& figures, SkVector toCenter, bool high) {
    const float t = f.t;
    const bool bird = !f.small && f.rank == 0;
    if (f.rank > (f.small ? 1 : 4)) return;
    const float side = (f.vertical ? high : f.lateral < 0.f) ? -1.f : 1.f;
    const float glide = t * (1.26f - .26f * t) * ease(0.f, .26f, t);
    const float beat = f.phase + tau * (1.24f + .88f * f.random(62)) * t;
    const float reach = f.em * (f.small ? .37f : 1.f);
    // 从各自的笔画起飞后按字心排开。横排相邻两只错开高度，竖排沿两侧飞走。
    const float rise = (high && !f.vertical ? 2.05f : .84f) + .49f * f.random(63);
    const float drift = bird ? .93f + 1.15f * std::abs(f.lateral) + .34f * f.random(64) : .38f + 2.f * f.random(64);
    auto center = f.start + SkVector{side * drift * glide, -rise * glide + .16f * std::sin(beat) * t} * reach;
    if (bird) center += toCenter * ease(0.f, .17f, t);
    const float alpha = f.fade(.62f);
    const float open = ease(.045f, .29f, t);
    const bool red = f.random(65) < .38f;
    const Mark paper{f.start, alpha, red};
    if (!bird) {
        const auto x = direction(beat) * (f.size * .22f);
        const auto y = normal(x) * (.59f * std::sin(beat * .66f));
        figures.fold(paper, center - x, center + x, center + y, 1.f);
        figures.fold(paper, center - x, center + x, center - y, .72f);
        return;
    }
    const float width = f.size * (.62f + .55f * ease(0.f, .22f, t));
    const auto axis = direction(-side * (.12f + .18f * std::sin(beat * .49f)));
    const auto forward = axis * (side * width);
    const auto down = normal(axis) * width;
    const auto at = [&](float x, float y) { return center + forward * x + down * y; };
    const auto tail = at(-.24f - .35f * open, -.04f - .33f * open);
    const auto crest = at(.17f + .20f * open, -.08f - .29f * open);
    const auto chin = at(.19f + .19f * open, -.025f - .27f * open);
    const auto bill = at(.25f + .26f * open, -.045f - .18f * open);
    const auto back = at(-.19f, -.02f), breast = at(.20f, -.025f);
    const auto top = at(-.021f, -.15f), keel = at(.017f, .105f);
    const auto hinge = at(-.02f, .027f);
    const Mark reverse{f.start, alpha, !red};
    const auto wing = [&](float sign) {
        const float theta = .39f + .71f * std::sin(beat);
        const float reachY = -.61f * std::sin(theta) + sign * .40f * std::cos(theta);
        const auto tip = at(-.04f + open * (-.15f + sign * .22f), (.22f + .78f * open) * reachY);
        const auto ridge = at(-.029f + sign * .05f, .04f + .24f * open * reachY);
        const float light = .89f + sign * .09f * std::cos(theta);
        figures.fold(paper, back, tip, ridge, light * .80f);
        figures.fold(paper, ridge, tip, breast, light);
        figures.fold(reverse, back, ridge, hinge, .90f);
        figures.fold(paper, hinge, ridge, breast, light * .73f);
    };
    wing(-1.f);
    figures.fold(paper, tail, back, keel, .86f);
    figures.fold(reverse, tail, back, at(-.071f, -.042f), .94f);
    figures.fold(paper, keel, crest, breast, .88f);
    figures.fold(paper, breast, crest, chin, 1.f);
    figures.fold({f.start, alpha, red, true}, chin, crest, bill, 1.f);
    figures.fold(paper, back, top, hinge, .89f);
    figures.fold(paper, hinge, top, breast, 1.f);
    figures.fold(paper, keel, back, hinge, .63f);
    figures.fold(reverse, keel, hinge, breast, .83f);
    wing(1.f);
}

// 先迸开，再受重力下落。绕两条轴翻转时，投影的宽窄和反光取自同一个倾角。
void gold(const Flight& f, Mesh& figures, Mesh& trail) {
    if (f.small && f.rank > 4) return;
    const float t = f.t;
    const float roll = f.phase + (5.f + 6.f * f.random(62)) * t;
    const float push = 1.f - std::pow(1.f - t, 3.f);
    const float side = .46f * f.lateral + 2.43f * (f.random(61) - .5f);
    const float x = side * push + .38f * t + .23f * t * std::sin(roll);
    const float y = (.43f - 1.96f * f.random(63)) * push + 2.41f * t * t + .13f * t * std::cos(roll);
    const float reach = f.em * (f.small ? .51f : 1.f);
    const auto center = f.start + SkVector{x, y} * reach;
    const float alpha = f.fade(.56f + .18f * f.random(64));
    const float cosTilt = std::cos(roll);
    const float facing = std::abs(std::cos(roll - .39f));
    const float glint = ease(.90f, 1.f, facing) * ease(.035f, .16f, t);
    const float width = std::max(1.9f, (.035f * reach + .143f * f.size) * (.44f + .56f * ease(0.f, .12f, t)));
    if (f.rank > 21 || (f.small && f.rank > 1)) {
        if (glint > 0.f) f.spark(trail, center, width * 1.25f, alpha * glint, true);
        return;
    }
    const auto axis = direction(f.phase + (f.random(65) - .50f) * (9.f * t) + .52f * std::sin(roll));
    const auto bend = normal(axis);
    const float shine = .64f + .23f * std::abs(cosTilt) + .13f * glint;
    const float height = width * (.49f + .63f * f.random(66)) * (.17f + .83f * std::abs(cosTilt));
    const Mark foil{f.start, alpha, false, f.random(67) < .5f};
    for (int i = -1; i <= 1; ++i) {
        const auto pt = center + axis * (width * i) + bend * (i == 0 ? width * .24f * std::sin(roll) : 0.f);
        const float facet = ease(.91f, 1.f, std::abs(std::cos(roll - .39f + .22f * i)));
        figures.section(foil, pt, bend * height, float(i), i == -1, shine + .15f * facet);
    }
    if (glint > 0.f) {
        // 翻到迎光角度，反射带才横过箔面。亮斑随反射带一起滑动。
        const float sweep = -std::sin(2.f * (roll - .39f));
        const auto spot = center + axis * (width * .73f * sweep)
                       + bend * (width * .24f * std::sin(roll) * (1.f - std::abs(.73f * sweep)));
        figures.quad({f.start, glint * alpha, true, true}, spot, axis * (.34f * width), bend * (.76f * height));
        if (f.rank < 5) {
            const float r = 1.46f * width;
            figures.quad({f.start, .83f * glint * alpha, true}, spot, {r, 0}, {0, r});
        }
    }
}

// 丝头随风向前，丝尾较晚离开笔画。每个截面用轨迹的法向量，弯折时也保持细丝的宽度。
void threads(const Flight& f, Mesh& figures, Mesh& trail) {
    if (f.rank >= (f.small ? 1 : 7)) return;
    const float t = f.t;
    const float span = f.em * (f.small ? .52f : 1.f);
    const float drift = 2.55f + 1.55f * f.random(61);
    const float lift = 1.62f * (f.random(62) - .74f);
    const float phase = 2.7f * f.lateral - 4.5f * t + .47f * std::sin(f.phase);
    const float curl = .44f + .43f * f.random(63);
    const auto orient = [&](float x, float y) { return f.vertical ? SkVector{-y, x} : SkVector{x, y}; };
    const auto path = [&](float u) {
        return f.start + orient(drift * u, u * (lift + curl * std::sin(5.9f * u + phase))
                                     + .14f * u * std::sin(13.f * u + f.phase)) * span;
    };
    const float head = t * (1.63f - .63f * t);
    const float alpha = f.fade(.55f);
    const float tail = std::max(0.f, head - (.33f + .32f * f.random(64)) * (1.f - ease(.44f, 1.f, t)));
    const float width = std::max(2.8f, span * .042f + .092f * f.size);
    // 每条丝的光点都在它自己的丝尾和丝头之间移动，入场原路滑回到笔画。
    const float travel = ease(.01f, .56f + .27f * f.random(66), t);
    const float gleam = .08f + .84f * travel;
    const bool primary = f.rank == 0 && !f.small;
    const bool lilac = f.random(65) < .48f;
    constexpr int segments = 19;
    for (int i = 0; i <= segments; ++i) {
        const float s = float(i) / segments;
        const float u = tail + (head - tail) * s;
        const float a = 5.9f * u + phase, b = 13.f * u + f.phase;
        const float slope = lift + curl * (std::sin(a) + 5.9f * u * std::cos(a))
                          + .14f * (std::sin(b) + 13.f * u * std::cos(b));
        const float radius = width * (.36f + .64f * std::sin(3.14159f * s));
        const auto across = orient(-slope, drift) * (radius / std::sqrt(slope * slope + drift * drift));
        const float light = 1.f - .24f * ease(0.f, .23f, std::abs(s - gleam));
        const Mark silk{f.start, alpha * (primary ? .96f : .77f) * light, primary, lilac};
        figures.section(silk, path(u), across, 2.f * s - 1.f, i == 0, light);
    }
    const auto spot = path(std::lerp(tail, head, gleam));
    f.spark(trail, spot, width * (primary ? 1.65f : 1.1f), alpha * .93f);
}

// 每字一只风铃。玻璃罩与纸签在同一个系结点连接，纸签比罩沿晚半拍跟风。
void glassChime(const Flight& f, Mesh& figures, SkVector toCenter, bool high) {
    if (f.rank > (f.small ? 1 : 5)) return;
    const float t = f.t, a = f.phase + 8.45f*t;
    const float alpha = f.fade(f.rank ? .49f : .70f);
    const float drift = t * (1.62f - .62f*t);
    if (f.rank || f.small) {
        const auto pos = f.start + SkVector{(f.random(73) - .39f) * 3.1f * drift,
                                            (.91f - 3.4f * f.random(74)) * drift + .29f*t*t} * f.em;
        const auto axis = direction(f.phase + 5.1f*t);
        const float size = f.em * (.052f + .091f * f.random(75)) * (f.small ? .5f : 1.f);
        const float spin = .08f + .51f*std::abs(std::sin(a));
        figures.quad({f.start, alpha, true, true}, pos, axis * size, normal(axis) * (spin * size));
        return;
    }
    const float r = std::clamp(f.size * .46f, .32f*f.em, .50f*f.em) * (.38f + .62f * ease(0.f, .24f, t));
    const auto axis = direction(.23f * std::sin(a));
    const auto down = normal(axis);
    const auto center = f.start + toCenter * ease(0.f, .19f, t)
        + SkVector{.30f * std::sin(a) * ease(0.f, .27f, t) + (.43f + f.lateral) * drift,
                    -(high ? 2.28f : .93f) * drift + .19f * std::sin(a * .84f) * t} * f.em;
    const auto tail = direction(.56f*std::sin(a - .91f) - .19f);
    const auto knot = center + down * (.43f * r);
    const float width = (.12f + .14f * std::abs(std::sin(a - .7f))) * r;
    figures.quad({f.start, alpha, true}, knot + normal(tail) * r, tail * width, normal(tail) * r);
    figures.quad({f.start, alpha, false, high}, center, axis * r, down * (.91f * r));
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
    shader.uniform("along") = int(timing.along);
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
    if (p <= 0.f) return;

    Mesh figures, trail;
    // 最大的一只蝴蝶在其余蝶群散去后多停留一拍，回拖时不会换位置。
    const auto last = kind == VisualExitKind::ButterflyFlight
        ? std::ranges::max_element(seeds, {}, &BurstSeed::length) : seeds.end();
    bool high = false;
    for (unsigned i = 0; i < seeds.size(); ++i) {
        const auto& seed = seeds[i];
        if (!seed.rank && !seed.small) high = !high;
        const auto start = SkPoint{ink.left(), ink.top()} + seed.offset;
        if (start.x() < 0 || start.y() < 0 || start.x() >= source.width() || start.y() >= source.height()) continue;
        const float lateral = std::clamp((start.x() - center.x) * axis.x + (start.y() - center.y) * axis.y, -1.f, 1.f);
        const float delay = timing.delay + timing.sweep * (timing.along ? lateral : std::abs(lateral));
        // 折面与字面边收边合。萤火先附着在原笔画上，各自错开点亮时间。
        const float jitter = fxUnitHash(i, 50);
        float born = delay + .034f + .072f * jitter;
        if (kind == VisualExitKind::PaperCrane && seed.rank == 0) born = delay + .012f + .026f * jitter;
        if (kind == VisualExitKind::FireflyDance) born = delay + .112f * jitter;
        const bool lingering = last != seeds.end() && &seed == &*last;
        const float end = kind == VisualExitKind::ButterflyFlight
            ? (lingering ? 1.f : .72f + .20f * fxUnitHash(i, 51))
            : (seed.rank == 0 ? .91f + .09f * fxUnitHash(i, 51) : .69f + .28f * fxUnitHash(i, 51));
        if (p <= born || p >= end) continue;
        // 极长的行可能有数千个主形。每个采样点最多添加 64 个顶点，在 16 位索引溢出前分批。
        if (figures.points.size() > 65536 - 64) {
            figures.draw(canvas, timing.program, content, p, em);
            figures = {};
        }
        const Flight f{i, seed.rank, start, (p - born) / (end - born), em, em * seed.length,
                       tau * fxUnitHash(i, 52), lateral, lingering, seed.small, vertical};
        switch (kind) {
        case VisualExitKind::ButterflyFlight: butterfly(f, figures, trail); break;
        case VisualExitKind::DandelionDrift: dandelion(f, figures, trail); break;
        case VisualExitKind::BubblePop: bubble(f, figures, trail); break;
        case VisualExitKind::FireflyDance: firefly(f, figures); break;
        case VisualExitKind::PaperCrane: crane(f, figures, seed.toCenter, high); break;
        case VisualExitKind::GoldLeaf: gold(f, figures, trail); break;
        case VisualExitKind::LightThreads: threads(f, figures, trail); break;
        case VisualExitKind::GlassChime: glassChime(f, figures, seed.toCenter, high); break;
        default: break;
        }
    }
    static const auto accent = compile(morph::accent);
    trail.draw(canvas, accent, content, p, em);
    figures.draw(canvas, timing.program, content, p, em);
}
} // namespace subtitle::skia
