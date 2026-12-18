#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/core/SkSurface.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <vector>

namespace subtitle::skia {
namespace {
sk_sp<SkRuntimeEffect> compile(const char* body) {
    SkString code(R"(
        uniform shader content;
        uniform float2 center;
        uniform float2 axis;
        uniform float span;
        uniform float p;
        // p 从零到一表示退场，入场沿同一条时间轴回放。行尾先散，行首先聚。
        float delay(float2 pos) {
            return clamp(0.5 - dot(pos - center, axis) / span, 0.0, 1.0);
        }
    )");
    code.append(body);
    auto result = SkRuntimeEffect::MakeForShader(code);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

// 先将字面低通成连续的雾，再扭曲采样坐标。这样水流能拉出细亮边，字的轮廓却不会透出来。
sk_sp<SkShader> mistLayer(SkCanvas& canvas, const SkImage& source, float em) {
    const float sigma = .32f * em;
    const int pad = int(std::ceil(3.f * sigma));
    const int w = (source.width() + 2 * pad + 1) / 2;
    const int h = (source.height() + 2 * pad + 1) / 2;
    auto surface = canvas.makeSurface(SkImageInfo::MakeN32Premul(w, h));
    if (!surface) throw std::runtime_error("Skia 水波凝聚图层分配失败");
    auto* layer = surface->getCanvas();
    layer->clear(SK_ColorTRANSPARENT);
    layer->scale(.5f, .5f);
    SkPaint blur;
    blur.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
    layer->drawImage(&source, float(pad), float(pad), SkSamplingOptions(SkFilterMode::kLinear), &blur);
    auto image = surface->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia 水波凝聚快照生成失败");
    auto local = SkMatrix::Scale(2.f, 2.f);
    local.postTranslate(-float(pad), -float(pad));
    return image->makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions(SkFilterMode::kLinear), &local);
}

const sk_sp<SkRuntimeEffect>& waterMist() {
    static const auto program = compile(R"(
        uniform shader mist;
        uniform float em;
        half4 main(float2 pos) {
            float phase = p - 0.33 * delay(pos);
            // Raster 只在循环入口跳过整组像素，两支各用单次循环包住：尚未起雾的像素只取原字，
            // 已经起雾的像素才计算水波；完全打湿后不再取被雾盖住的原字。
            half4 result = half4(0.0);
            if (phase <= 0.0) {
                for (int once = 0; once < 1; ++once) result = content.eval(pos);
            } else {
                for (int once = 0; once < 1; ++once) {
                    float wet = smoothstep(0.0, 0.075, phase);
                    float flow = smoothstep(0.0, 0.29, phase);
                    float2 q = (pos - center) / em;
                    float a = sin(dot(q, float2(1.36, 1.03)) + 5.6 * p);
                    float b = sin(dot(q, float2(-1.19, 1.95)) - 6.7 * p + 1.45 * a);
                    float c = sin(dot(q, float2(2.24, 0.72)) + 4.5 * p + 1.7 * b);
                    float d = sin(dot(q, float2(3.75, -2.67)) - 7.8 * p + 2.8 * c);
                    float e = sin(dot(q, float2(-4.2, 2.15)) + 6.2 * p + 1.9 * b);
                    float2 bend = float2(0.69 * b + 0.38 * c, 0.68 * a + 0.36 * c) + 0.17 * float2(d, e);
                    float2 uv = pos + em * bend * (0.13 * wet + 0.87 * flow);
                    // 厚雾的内层运动慢些，水波拉开的间隙仍有一层淡淡的散射光。
                    float density = 0.76 * mist.eval(uv).a + 0.24 * mist.eval(mix(pos, uv, 0.42)).a;
                    float ridge = 1.0 - smoothstep(0.0, 0.16, abs(b + 0.51 * c + 0.13 * d));
                    float light = clamp(density * (1.38 + 0.35 * a + 0.32 * ridge), 0.0, 1.0);
                    half3 tint = mix(half3(0.36, 0.49, 0.62), half3(0.61, 0.93, 1.0), half(light));
                    tint += half3(0.12, 0.055, 0.0) * half(ridge);
                    float alpha = min(0.9, density * (1.85 + 0.55 * a + 0.4 * ridge));
                    result = half4(tint, 1.0) * half(alpha * (1.0 - smoothstep(0.63, 1.0, p)));
                    if (wet < 1.0) {
                        for (int partly = 0; partly < 1; ++partly) result = mix(content.eval(uv), result, half(wet));
                    }
                }
            }
            return result;
        }
    )");
    return program;
}

const sk_sp<SkRuntimeEffect>& dustWipe() {
    static const auto program = compile(R"(
        half4 main(float2 pos) {
            float age = p - 0.425 * delay(pos);
            half4 ink = content.eval(pos);
            float fade = smoothstep(0.0, 0.055, age);
            ink.rgb = mix(ink.rgb, half3(0.74, 0.93, 1.0) * ink.a, half(fade));
            return ink * half(1.0 - fade);
        }
    )");
    return program;
}

// 纹理坐标的整数部分定位发射像素，小数部分定位光点内部。一次提交整行，直接从
// GPU/Raster 原图采样透明度，空格和笔画间隙不发光，也无需把 GPU 图层读回 CPU。
void drawDust(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
              SkV2 axis, float span) {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        half4 main(float2 uv) {
            float coverage = content.eval(floor(uv) + 0.5).a;
            float2 offset = (fract(uv) - 0.5) * 2.5;
            float r2 = dot(offset, offset);
            float core = 1.0 - smoothstep(0.012, 0.095, r2);
            float halo = 0.52 * exp(-5.8 * r2);
            half3 color = mix(half3(0.52, 0.76, 1.0), half3(1.0), half(core));
            return half4(color, 1.0) * half(coverage * (core + halo * (1.0 - core)));
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    const int count = int(std::clamp(ink.width() * ink.height() * 98.f / (em * em), 64.f, 5000.f));
    std::vector<SkPoint> positions, coords;
    std::vector<SkColor> colors;
    positions.reserve(6 * count);
    coords.reserve(6 * count);
    colors.reserve(6 * count);
    for (int i = 0; i < count; ++i) {
        const auto rand = [i](unsigned salt) { return krok::subtitle::native::effects::fxUnitHash(i, salt); };
        const float x = ink.left() + rand(1) * ink.width();
        const float y = ink.top() + rand(2) * ink.height();
        const float delay = .5f - ((x - ink.centerX()) * axis.x + (y - ink.centerY()) * axis.y) / span;
        const float age = (p - .425f * delay - .032f * rand(3)) / (.32f + .22f * rand(4));
        if (age <= 0.f || age >= 1.f) continue;
        const float angle = 6.283185f * rand(5);
        const float distance = em * age * (.48f + 2.5f * rand(6));
        const float drift = em * age * 1.28f;
        const float cx = x + distance * std::cos(angle) - axis.x * drift;
        const float cy = y + distance * std::sin(angle) - axis.y * drift;
        const float size = rand(7);
        const float radius = std::max(2.8f, em * (.065f + .19f * size * size)) * (1.f - .44f * age);
        const float pulse = .79f + .21f * std::sin(age * 14.f + rand(8) * 6.283185f);
        const float alpha = pulse * std::min({1.f, age * 13.f, (1.f - age) * 4.f});
        const auto color = SkColorSetARGB(unsigned(255.f * alpha), 255, 255, 255);
        for (int corner : {0, 1, 2, 2, 1, 3}) {
            const float u = corner & 1 ? 1.f : -1.f, v = corner & 2 ? 1.f : -1.f;
            positions.push_back({cx + u * radius, cy + v * radius});
            coords.push_back({std::floor(x) + .5f + .4f * u, std::floor(y) + .5f + .4f * v});
            colors.push_back(color);
        }
    }
    if (positions.empty()) return;
    auto mesh = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(positions.size()),
                                     positions.data(), coords.data(), colors.data());
    SkRuntimeShaderBuilder shader(program.effect);
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions());
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawVertices(mesh, SkBlendMode::kModulate, paint);
}
} // namespace

void VisualExit::drawMistTransition(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                                    float progress, float em, bool vertical, bool reverse) const {
    const bool water = kind == VisualExitKind::WaterMist;
    const float sign = reverse ? -1.f : 1.f;
    const SkV2 axis = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    const float span = std::max(1.f, vertical ? ink.height() : ink.width());
    SkRuntimeShaderBuilder shader(water ? waterMist() : dustWipe());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("axis") = axis;
    shader.uniform("span") = span;
    shader.uniform("p") = progress;
    auto bounds = SkRect::MakeWH(float(source.width()), float(source.height()));
    if (water) {
        shader.uniform("em") = em;
        shader.child("mist") = mistLayer(canvas, source, em);
        // 雾层比原图多出 3σ，水波把采样点最多推开 1.24 个字高，乘以当前的打湿和流动程度。
        // 再留半分辨率雾层双线性采样的余量；区域外的像素原本就输出全透明。
        const auto ramp = [progress](float end) {
            const float t = std::clamp(progress / end, 0.f, 1.f);
            return t * t * (3.f - 2.f * t);
        };
        const float pad = std::ceil(3.f * .32f * em) + 1.24f * em * (.13f * ramp(.075f) + .87f * ramp(.29f)) + 4.f;
        bounds.outset(std::min(2.4f * em, pad), std::min(2.4f * em, pad));
    }
    if (water || progress < .48f) {
        SkPaint paint;
        paint.setShader(shader.makeShader());
        canvas.drawRect(bounds, paint);
    }
    if (!water) drawDust(canvas, source, ink, progress, em, axis, span);
}
} // namespace subtitle::skia
