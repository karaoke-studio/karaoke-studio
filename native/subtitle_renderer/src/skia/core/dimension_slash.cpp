#include "visual_exit.h"
#include "sword_motion.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkRuntimeEffect.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <vector>

namespace subtitle::skia {
namespace {
float ramp(float a, float b, float t) {
    const float u = std::clamp((t - a) / (b - a), 0.f, 1.f);
    return u * u * (3.f - 2.f * u);
}

struct Cut {
    SkPoint start, end;
    float delay;
    SkVector direction() const {
        auto v = end - start;
        v.normalize();
        return v;
    }
};

// 两轮交错短斩穿插长斩，最后横贯整行。短斩按字高定倾角，防止长句变成一束平行线。
using Cuts = std::array<Cut, 9>;
Cuts planCuts(const SkRect& ink, float em, bool vertical) {
    const float w = vertical ? ink.height() : ink.width();
    const float h = vertical ? ink.width() : ink.height();
    const auto point = [&](float x, float y) -> SkPoint {
        return vertical ? SkPoint{ink.right() - y, ink.top() + x} : SkPoint{ink.left() + x, ink.top() + y};
    };
    const auto cross = [&](float x, float slope, float delay, bool backwards) {
        const float dy = h * .5f + em * .36f;
        const float dx = slope * std::min(dy, w * .44f);
        const auto a = point(w * x - dx, h * .5f - dy);
        const auto b = point(w * x + dx, h * .5f + dy);
        return backwards ? Cut{b, a, delay} : Cut{a, b, delay};
    };
    const float pad = em * .50f;
    return {{
        cross(.32f, -.86f, .00f, false),
        cross(.73f, .57f, .035f, true),
        {point(-pad, h * .16f), point(w + pad, h * .89f), .072f},
        cross(.10f, .42f, .155f, true),
        cross(.56f, -1.32f, .18f, false),
        cross(.91f, -.68f, .206f, true),
        cross(.44f, 1.02f, .24f, false),
        cross(.63f, -.28f, .27f, true),
        {point(w + pad, h * .11f), point(-pad, h * .84f), .34f},
    }};
}

struct Piece {
    std::vector<SkPoint> polygon;
    SkVector slide{0, 0};
};

// 逐刀切分凸多边形。相邻碎片共享交点，切线两侧叠加相反的滑移和少量法向分离。
void splitPieces(std::vector<Piece>& pieces, const Cut& cut, float impulse) {
    const auto along = cut.direction();
    const SkVector normal{-along.y(), along.x()};
    const auto delta = along * impulse + normal * .075f;
    const auto distance = [&](SkPoint p) { return SkPoint::DotProduct(p - cut.start, normal); };
    const auto count = pieces.size();
    for (std::size_t i = 0; i < count; ++i) {
        const auto& polygon = pieces[i].polygon;
        bool above = false, below = false;
        for (auto v : polygon) {
            const float d = distance(v);
            above |= d > .001f;
            below |= d < -.001f;
        }
        if (!above || !below) continue;
        Piece a{{}, pieces[i].slide + delta}, b{{}, pieces[i].slide - delta};
        auto prev = polygon.back();
        float d0 = distance(prev);
        for (auto v : polygon) {
            const float d1 = distance(v);
            if (d0 * d1 < 0.f) {
                const auto joint = prev + (v - prev) * (d0 / (d0 - d1));
                a.polygon.push_back(joint);
                b.polygon.push_back(joint);
            }
            if (d1 >= 0.f) a.polygon.push_back(v);
            if (d1 <= 0.f) b.polygon.push_back(v);
            prev = v;
            d0 = d1;
        }
        pieces[i] = std::move(a);
        pieces.push_back(std::move(b));
    }
}

void drawPieces(SkCanvas& canvas, const SkImage& source, const Cuts& cuts, float em, float p) {
    if (p <= .40f) {
        canvas.drawImage(&source, 0.f, 0.f);
        return;
    }
    if (p >= .96f) return;
    const float w = float(source.width()), h = float(source.height());
    std::vector<Piece> pieces;
    pieces.push_back({{{0, 0}, {w, 0}, {w, h}, {0, h}}});
    for (std::size_t i = 0; i < cuts.size(); ++i)
        splitPieces(pieces, cuts[i], i % 2 ? -.19f : .21f);

    // 合刃前短暂停顿，随后加速分离。所有三角形一次提交，保留原字面、描边和注音。
    const float travel = em * (.23f * ramp(.40f, .53f, p) + 1.18f * ramp(.54f, 1.f, p));
    std::vector<SkPoint> vertices, uv;
    for (const auto& piece : pieces) {
        const auto& poly = piece.polygon;
        const auto offset = piece.slide * travel;
        for (std::size_t k = 2; k < poly.size(); ++k) {
            for (auto v : {poly.front(), poly[k - 1], poly[k]}) {
                uv.push_back(v);
                vertices.push_back(v + offset);
            }
        }
    }
    auto mesh = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(vertices.size()),
                                     vertices.data(), uv.data(), nullptr);
    SkPaint paint;
    paint.setShader(source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                      SkSamplingOptions(SkFilterMode::kLinear)));
    paint.setAlphaf(1.f - ramp(.59f, .96f, p));
    canvas.drawVertices(mesh, SkBlendMode::kModulate, paint);
}

// 刀锋快速扫过，留下两端收尖的白芯、蓝紫余光和移动的十字高光。
void drawBlade(SkCanvas& canvas, const Cut& cut, float time, float em, bool violet, bool finisher) {
    const float age = time - cut.delay;
    const float life = finisher ? .40f : .43f;
    if (age <= 0.f || age >= life) return;
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform float span;
        uniform float radius;
        uniform float head;
        uniform float3 tint;
        half4 main(float2 pos) {
            float u = pos.x / span;
            float taper = clamp(4.0 * u * (1.0 - u), 0.0, 1.0);
            float d = abs(pos.y) / radius;
            float front = (head - pos.x) / radius;
            float trail = smoothstep(-0.5, 1.5, front) * smoothstep(0.0, 0.36, taper);
            float core = 1.0 - smoothstep(0.15, 0.45 + 0.90 * taper, d);
            float halo = 0.70 * exp(-0.39 * d);
            float spark = exp(-abs(front) * 0.32 - d * 0.12) + exp(-abs(front) * 0.05 - d * 0.57);
            spark *= 1.0 - smoothstep(0.83, 1.0, head / span);
            float light = clamp(max(core, halo) * trail + spark, 0.0, 1.0);
            float edge = max(d, max(-pos.x, pos.x - span) / radius);
            light *= 1.0 - smoothstep(10.0, 18.0, edge);
            float3 rgb = mix(tint, float3(1.0), clamp(core * trail + spark, 0.0, 1.0));
            return half4(rgb * light, light);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    const auto v = cut.end - cut.start;
    const float length = v.length();
    const float radius = std::max(.83f, em * .012f) * (finisher ? 1.65f : 1.f);
    const float head = length * std::min(1.f, age / (finisher ? .08f : .105f));
    SkRuntimeShaderBuilder shader(program.effect);
    shader.uniform("span") = length;
    shader.uniform("radius") = radius;
    shader.uniform("head") = head;
    shader.uniform("tint") = violet ? SkV3{.52f, .25f, 1.f} : SkV3{.09f, .65f, 1.f};
    SkPaint paint;
    paint.setShader(shader.makeShader());
    paint.setAlphaf(ramp(0.f, .025f, age) * (1.f - ramp(.10f, life, age)));
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.translate(cut.start.x(), cut.start.y());
    canvas.rotate(std::atan2(v.y(), v.x()) * (180.f / SK_ScalarPI));
    const float pad = 18.f * radius;
    canvas.drawRect(SkRect::MakeLTRB(-pad, -pad, length + pad, pad), paint);
}
} // namespace

void sword::Motion::iaiSlash() const {
    const float mid = std::round(ink.centerY());
    const float pad = .62f * em;
    const Cut swipe{{ink.left() - pad, mid}, {ink.right() + pad, mid}, 0.f};
    // 刀光先横贯整行，停顿后沿同一切线错开，再让下半截加速掉落。
    if (p <= .34f) {
        body();
    } else {
        const float kick = ramp(.34f, .515f, p);
        const float fall = sat((p - .46f) / .54f);
        const float slip = sat((p - .34f) / .66f);
        const float dx = em * (.145f * kick + .34f * slip);
        const float lift = em * (.024f * kick + .050f * slip);
        const float drop = em * (.032f * kick + .55f * fall * fall);
        for (bool lower : {false, true}) {
            SkAutoCanvasRestore layer(&canvas, true);
            canvas.translate(lower ? -.79f * dx : dx, lower ? drop : -lift);
            auto rect = frame;
            if (lower) rect.fTop = mid;
            else rect.fBottom = mid;
            canvas.clipRect(rect, SkClipOp::kIntersect, true);
            body(1.f - ramp(lower ? .62f : .55f, 1.f, p));
        }
    }
    const float age = p < .18f ? p * (.08f / .18f) : .08f + (p - .18f) * 1.03f;
    drawBlade(canvas, swipe, age, em * .84f, false, true);
}

void VisualExit::drawSlashes(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                             float progress, float em, bool vertical) const {
    const auto cuts = planCuts(ink, em, vertical);
    drawPieces(canvas, source, cuts, em, progress);
    // 入场与退场的刀光都按正序挥出，入场终斩略晚，落在碎片合拢时。
    const float time = entering ? (1.f - progress) * .82f : progress;
    for (std::size_t i = 0; i < cuts.size(); ++i)
        drawBlade(canvas, cuts[i], time, em, i % 2 != 0, i + 1 == cuts.size());
}
} // namespace subtitle::skia
