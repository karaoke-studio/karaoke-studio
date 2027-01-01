#include "sword_motion.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkRuntimeEffect.h"
#include <stdexcept>

namespace subtitle::skia::sword {
SkPaint solid(SkColor c, float a) {
    SkPaint p;
    p.setAntiAlias(true);
    p.setColor(c);
    p.setAlphaf(sat(a));
    return p;
}
void poly(SkCanvas& c, std::initializer_list<Pt> vs, SkColor color, float a) {
    if (a > .001f) c.drawPath(SkPath::Polygon({vs.begin(), vs.size()}, true), solid(color, a));
}
void needle(SkCanvas& c, Pt a, Pt b, float radius, SkColor hue, float opacity) {
    if (opacity <= .001f) return;
    auto d = b - a;
    if (!d.normalize()) return;
    auto mid = a * .55f + b * .45f;
    Pt n = {-d.y() * radius, d.x() * radius};
    poly(c, {a, mid + n, b, mid - n}, hue, opacity);
}
void gleam(SkCanvas& c, Pt at, float size, SkColor tint, float opacity, float ratio) {
    if (opacity < .005f || size < .1f) return;
    static const auto halo = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform float3 color;
        half4 main(float2 pt){
            float d=length(pt);
            float hot=exp(-d*12.0);
            float a=clamp(hot*0.9+exp(-d*4.0)*0.82,0.0,1.0)*(1.0-smoothstep(0.72,1.0,d));
            return half4(mix(color,float3(1.0),min(1.0,hot*1.7))*a,a);
        })"));
    if (!halo.effect) throw std::runtime_error(halo.errorText.c_str());
    SkRuntimeShaderBuilder b(halo.effect);
    b.uniform("color") = SkV3{SkColorGetR(tint) / 255.f, SkColorGetG(tint) / 255.f, SkColorGetB(tint) / 255.f};
    SkAutoCanvasRestore back(&c, true);
    c.translate(at.x(), at.y());
    c.scale(size, size * ratio);
    auto p = solid(0xffffffff, opacity);
    p.setShader(b.makeShader());
    c.drawRect(SkRect::MakeLTRB(-1, -1, 1, 1), p);
}
void star(SkCanvas& c, Pt pt, float r, SkColor tint, float opacity, float angle) {
    if (r < .3f || opacity < .002f) return;
    gleam(c, pt, r * 1.18f, tint, opacity);
    Pt u = {std::cos(angle) * r, std::sin(angle) * r}, v = {-u.y(), u.x()};
    for (int k = 0; k < 2; k++) {
        const auto color = k ? 0xfffffff6 : tint;
        float thick = r * (k ? .032f : .092f);
        needle(c, pt - u, pt + u, thick, color, opacity * (k ? 1.f : .46f));
        needle(c, pt - v * .69f, pt + v * .69f, thick, color, opacity * (k ? 1.f : .46f));
    }
}

void Stroke::draw(SkCanvas& canvas, float radius, SkColor color, float opacity) const {
    std::array<Pt, 2 * (segments + 1)> points;
    std::array<SkColor, 2 * (segments + 1)> colors;
    int i = 0;
    for (const auto& sample : samples) {
        const float w = radius * sample.width;
        const auto delta = sample.normal * std::max(.54f, w);
        const auto tint = SkColorSetA(color, static_cast<unsigned>(255.f * sat(opacity * std::min(1.f, w * 1.7f))));
        points[i] = sample.at + delta;
        points[i + 1] = sample.at - delta;
        colors[i] = colors[i + 1] = tint;
        i += 2;
    }
    auto mesh =
        SkVertices::MakeCopy(SkVertices::kTriangleStrip_VertexMode, i, points.data(), nullptr, colors.data());
    canvas.drawVertices(mesh, SkBlendMode::kModulate, solid(SK_ColorWHITE));
}
void Stroke::light(SkCanvas& canvas, float radius, SkColor tint, float opacity) const {
    for (int i = 9; i >= 1; i--)
        draw(canvas, radius * (1.f + i * i * .22f), tint, opacity * (.025f + .17f * (1.f - i * .1f)));
    draw(canvas, radius * 1.9f, tint, .7f * opacity);
    draw(canvas, radius, SK_ColorWHITE, opacity);
}

void Motion::body(float opacity, SkColor tint, float mix) const {
    if (opacity <= .001f) return;
    SkPaint paint;
    paint.setAlphaf(sat(opacity));
    if (mix > .001f)
        paint.setColorFilter(
            SkColorFilters::Blend(SkColorSetA(tint, static_cast<unsigned>(sat(mix) * 255)), SkBlendMode::kSrcATop));
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(imageToLocal);
    canvas.drawImage(&source, 0.f, 0.f, SkSamplingOptions(SkFilterMode::kLinear), &paint);
}

SkRect Motion::cellRect(int index) const {
    // 分界取相邻主字间隙的中点。包含上下注音，首尾两列保留伸出正文的描边和阴影。
    const auto edge = [&](int i) {
        const auto& a = cells[i - 1];
        const auto& b = cells[i];
        const float mid = std::clamp((a.right() + b.left()) * .5f, a.centerX(), b.centerX());
        // 长行可能只截取了视口附近的部分，屏外单元仍参与计时，但不能产生反向裁剪框。
        return std::clamp(std::round(mid), frame.left(), frame.right());
    };
    const float left = index ? edge(index) : frame.left();
    const float right = index + 1 < int(cells.size()) ? edge(index + 1) : frame.right();
    return SkRect::MakeLTRB(left, frame.top(), right, frame.bottom());
}
} // namespace subtitle::skia::sword

namespace subtitle::skia {
void VisualExit::drawSwordMotion(SkCanvas& canvas, const SkImage& source, const SkRect& paintBounds, float progress,
                                 float em, bool vertical, bool reverse, std::span<const SkRect> cells) const {
    if (cells.empty()) {
        // 没有可切开的主字时，独立装饰按整行进度淡出。
        SkPaint paint;
        paint.setAlphaf(1.f - sword::sat(progress));
        canvas.drawImage(&source, 0.f, 0.f, SkSamplingOptions(), &paint);
        return;
    }
    const float w = float(source.width()), h = float(source.height());
    SkMatrix imageToLocal = SkMatrix::I();
    SkMatrix localToImage = SkMatrix::I();
    if (vertical) {
        imageToLocal = SkMatrix::MakeAll(0, 1, 0, -1, 0, w, 0, 0, 1);
        localToImage = SkMatrix::MakeAll(0, -1, w, 1, 0, 0, 0, 0, 1);
    } else if (reverse) {
        imageToLocal = localToImage = SkMatrix::MakeAll(-1, 0, w, 0, 1, 0, 0, 0, 1);
    }
    // 正文字形决定刀痕位置。注音、阴影、发光只随图层运动，不偏移刀口。
    std::vector<SkRect> boxes;
    boxes.reserve(cells.size());
    auto ink = SkRect::MakeEmpty();
    for (const auto& box : cells) {
        boxes.push_back(imageToLocal.mapRect(box.makeOffset(paintBounds.left(), paintBounds.top())));
        ink.join(boxes.back());
    }
    if (ink.isEmpty()) return;
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(localToImage);
    const sword::Motion motion{
        canvas, source, progress, em, imageToLocal, imageToLocal.mapRect(SkRect::MakeWH(w, h)), ink, boxes};
    switch (kind) {
    case VisualExitKind::IaiSlash:
        motion.iaiSlash();
        break;
    case VisualExitKind::SwallowReturn:
        motion.swallowReturn();
        break;
    case VisualExitKind::TwinBlades:
        motion.twinBlades();
        break;
    case VisualExitKind::CrescentSlash:
        motion.crescentSlash();
        break;
    case VisualExitKind::SwordRain:
        motion.swordRain();
        break;
    case VisualExitKind::RiftSlash:
        motion.riftSlash();
        break;
    case VisualExitKind::InkSlash:
        motion.inkSlash();
        break;
    case VisualExitKind::LightningCut:
        motion.lightningCut();
        break;
    case VisualExitKind::PiercingArrow:
        motion.piercingArrow();
        break;
    case VisualExitKind::BladeStorm:
        motion.bladeStorm();
        break;
    case VisualExitKind::SnowMoonFlower:
        motion.snowMoonFlower();
        break;
    default:
        break;
    }
}
} // namespace subtitle::skia
