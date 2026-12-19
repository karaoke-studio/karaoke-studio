#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkBitmap.h"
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

// 同一个噪声图在不同尺度下控制侵蚀、云团和细粒。跳转时间时不依赖上一帧。
const sk_sp<SkShader>& dustNoise() {
    static const auto shader = [] {
        SkBitmap tile;
        constexpr int side = 128;
        tile.allocPixels(SkImageInfo::MakeA8(side, side));
        for (int y = 0; y < side; ++y)
            for (int x = 0; x < side; ++x)
                *tile.getAddr8(x, y) = uint8_t(255.f * krok::subtitle::native::effects::fxUnitHash(y * side + x, 73));
        tile.setImmutable();
        return SkImages::RasterFromBitmap(tile)->makeShader(SkTileMode::kRepeat, SkTileMode::kRepeat,
                                                             SkSamplingOptions(SkFilterMode::kLinear));
    }();
    return shader;
}

// 低分辨率笔画辉光决定光云的密度。扰动随时间连续移动，侵蚀边缘则固定在字面上。
const sk_sp<SkRuntimeEffect>& iridescentCloud() {
    static const auto program = compile(R"(
        uniform shader mist;
        uniform shader grain;
        uniform float em;
        uniform float intensity;
        half4 main(float2 pos) {
            float age = p - 0.53 * delay(pos);
            if (age <= 0.0) return content.eval(pos);
            float2 q = (pos - center) / em;
            float edge = 0.065 * (grain.eval(q*5.0).a - 0.5) + 0.033 * (grain.eval(q*28.0).a - 0.5);
            float erosion = smoothstep(0.05, 0.145, age + edge);
            half4 ink = content.eval(pos);
            ink.rgb = mix(ink.rgb, half3(0.78, 0.98, 1.0)*ink.a, half(erosion));
            ink *= half(1.0 - erosion);

            float flow = smoothstep(0.0, 0.53, age);
            float2 drift = q - axis * (0.46 * flow);
            float a = 2.0 * grain.eval(2.7*drift + float2(0.0, 2.0*p)).a - 1.0;
            float b = 2.0 * grain.eval(3.9*drift - float2(p, 0.6*a)).a - 1.0;
            float2 cloud = drift + flow * float2(0.22*b, 0.31*a);
            float c = grain.eval(12.0*cloud + p).a - 0.5;
            float grainLight = grain.eval(drift*min(em, 84.0) + 2.0*float2(a,b)).a;
            float density = mist.eval(center + em*cloud).a * (1.0 + 0.42*b + 0.7*c + 0.78*(grainLight-0.5));
            float glow = density * smoothstep(0.0, 0.135, age) * intensity;
            half3 tint = mix(half3(0.22, 0.42, 1.0), half3(0.32, 1.0, 1.0), half(clamp(0.68 + a, 0.0, 1.0)));
            tint = mix(tint, half3(1.0, 0.43, 0.89), half(smoothstep(0.19, 0.82, -b + 0.35*c)));
            tint = mix(tint, half3(1.0), half(smoothstep(0.42, 1.2, glow)));
            half alpha = half(min(1.0, glow));
            return half4(tint * alpha, alpha) + ink * (1.0 - alpha);
        }
    )");
    return program;
}

enum class DustLayer { Classic, Powder, Stars };

const sk_sp<SkRuntimeEffect>& dustSprite(DustLayer layer) {
    if (layer == DustLayer::Stars) {
        static const auto star = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader content;
            half4 main(float2 uv) {
                float2 v = (fract(uv) - 0.5) * 2.5;
                float r2 = dot(v, v);
                float d = abs(abs(v.x) - abs(v.y));
                float rays = (1.0 - smoothstep(0.0, 0.11, d)) * (1.0 - smoothstep(0.0, 1.0, r2));
                float core = 1.0 - smoothstep(0.0, 0.055, r2);
                float halo = 0.42 * exp(-4.6 * r2);
                float light = min(1.0, max(core, rays) + halo);
                half3 tint = mix(half3(0.39, 0.83, 1.0), half3(1.0), half(max(core, rays)));
                return half4(tint, 1.0) * half(content.eval(floor(uv) + 0.5).a * light);
            }
        )"));
        if (!star.effect) throw std::runtime_error(star.errorText.c_str());
        return star.effect;
    }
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
    return program.effect;
}

// 纹理坐标的整数部分定位发射像素，小数部分定位光点内部。每层一次提交整行，直接从
// GPU/Raster 原图采样透明度，空格和笔画间隙不发光，也无需把 GPU 图层读回 CPU。
void drawDust(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
              SkV2 axis, float span, DustLayer layer) {
    const bool stars = layer == DustLayer::Stars;
    const bool classic = layer == DustLayer::Classic;
    const float area = ink.width() * ink.height();
    // 分别限制每层的发射数，长行或字号很小时也不会按画布像素分配顶点。
    const auto budget = [area, em](float density, float low, float high) {
        return int(std::clamp(area * density / (em * em), low, high));
    };
    const int count = stars ? budget(22, 24, 600) : classic ? budget(98, 64, 5000) : budget(690, 160, 15000);
    std::vector<SkPoint> positions, coords;
    std::vector<SkColor> colors;
    positions.reserve(6 * count);
    coords.reserve(6 * count);
    colors.reserve(6 * count);
    for (int i = 0; i < count; ++i) {
        const auto rand = [i, stars](unsigned salt) {
            return krok::subtitle::native::effects::fxUnitHash(i, stars ? salt + 23 : salt);
        };
        const float x = ink.left() + rand(1) * ink.width();
        const float y = ink.top() + rand(2) * ink.height();
        const float delay = .5f - ((x - ink.centerX()) * axis.x + (y - ink.centerY()) * axis.y) / span;
        float age;
        if (classic) {
            age = (p - .425f * delay - .032f * rand(3)) / (.32f + .22f * rand(4));
        } else {
            // 早散的字也留有星芒，最后一批在动画窗口内全部熄灭。
            const float birth = .53f * delay + .095f * rand(3);
            const float death = stars ? .83f + .17f * rand(4) : .69f + .20f * rand(4);
            age = (p - birth) / (death - birth);
        }
        if (age <= 0.f || age >= 1.f) continue;
        const float angle = 6.283185f * rand(5);
        const float distance = em * age * (classic ? .48f + 2.5f * rand(6) : .12f + 1.14f * rand(6));
        const float drift = em * age * (classic ? -1.28f : .54f);
        const float cx = x + distance * std::cos(angle) + axis.x * drift;
        const float cy = y + distance * std::sin(angle) + axis.y * drift;
        const float size = rand(7);
        const float wave = std::sin(age * 14.f + rand(8) * 6.283185f);
        const float pulse = stars ? .62f + .38f * wave : .79f + .21f * wave;
        float radius;
        if (stars) radius = std::max(4.f, em * (.10f + .22f * size)) * (.6f + .6f * pulse);
        else if (classic) radius = std::max(2.8f, em * (.065f + .19f * size * size)) * (1.f - .44f * age);
        else radius = std::max(1.9f, em * (.016f + .049f * size * size));
        const float alpha = pulse * std::min({1.f, age * 13.f, (1.f - age) * 4.f});
        constexpr SkColor palette[] = {0xffc9ffff, 0xffffffff, 0xff7ceaff, 0xffafa5ff, 0xffff9bde};
        const auto tint = classic ? SK_ColorWHITE : palette[std::min(4, int(rand(9) * 5.f))];
        const auto color = SkColorSetA(tint, unsigned(255.f * alpha));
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
    SkRuntimeShaderBuilder shader(dustSprite(layer));
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions());
    SkPaint paint;
    paint.setShader(shader.makeShader());
    if (!classic) paint.setBlendMode(SkBlendMode::kScreen);
    canvas.drawVertices(mesh, SkBlendMode::kModulate, paint);
}

void drawMistBody(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float progress, float em,
                  SkV2 axis, float span, const VisualExit& effect) {
    const bool water = effect.kind == VisualExitKind::WaterMist;
    const bool iridescent = effect.kind == VisualExitKind::IridescentDust;
    if ((iridescent && progress >= .86f) || (effect.kind == VisualExitKind::Stardust && progress >= .48f)) return;
    SkRuntimeShaderBuilder shader(water ? waterMist() : iridescent ? iridescentCloud() : dustWipe());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("axis") = axis;
    shader.uniform("span") = span;
    shader.uniform("p") = progress;
    auto bounds = SkRect::MakeWH(float(source.width()), float(source.height()));
    if (water || iridescent) {
        shader.uniform("em") = em;
        shader.child("mist") = mistLayer(canvas, source, em);
        // 雾层比原图多出 3σ，按各效果的最大采样偏移扩展绘制区域。
        // 再留半分辨率雾层双线性采样的余量；区域外的像素原本就输出全透明。
        const auto ramp = [progress](float end, float start = 0.f) {
            const float t = std::clamp((progress - start) / (end - start), 0.f, 1.f);
            return t * t * (3.f - 2.f * t);
        };
        if (iridescent) {
            shader.child("grain") = dustNoise();
            const float peak = effect.entering ? 2.35f : 3.1f;
            shader.uniform("intensity") = peak * (.56f + .44f * ramp(.52f)) * (1.f - ramp(.86f, .62f));
        }
        const float warp = iridescent ? .91f * ramp(.53f) : 1.24f * (.13f * ramp(.075f) + .87f * ramp(.29f));
        const float pad = std::ceil(3.f * .32f * em) + em * warp + 4.f;
        bounds.outset(std::min(2.4f * em, pad), std::min(2.4f * em, pad));
    }
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawRect(bounds, paint);
}
} // namespace

void VisualExit::drawMistTransition(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                                    float progress, float em, bool vertical, bool reverse) const {
    const float sign = reverse ? -1.f : 1.f;
    const SkV2 axis = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    const float span = std::max(1.f, vertical ? ink.height() : ink.width());
    drawMistBody(canvas, source, ink, progress, em, axis, span, *this);
    if (kind == VisualExitKind::IridescentDust) {
        if (progress < .89f) drawDust(canvas, source, ink, progress, em, axis, span, DustLayer::Powder);
        drawDust(canvas, source, ink, progress, em, axis, span, DustLayer::Stars);
    } else if (kind == VisualExitKind::Stardust) {
        drawDust(canvas, source, ink, progress, em, axis, span, DustLayer::Classic);
    }
}
} // namespace subtitle::skia
