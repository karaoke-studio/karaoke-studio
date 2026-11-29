#include "surface_material.h"

#include "include/core/SkData.h"
#include "include/core/SkM44.h"
#include "include/core/SkString.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {

SkV4 baseColorVec(std::uint32_t argb) {
    const float r = float((argb >> 16) & 0xff) / 255.f;
    const float g = float((argb >> 8) & 0xff) / 255.f;
    const float b = float(argb & 0xff) / 255.f;
    const float a = float((argb >> 24) & 0xff) / 255.f;
    return {r, g, b, a};
}

const sk_sp<SkRuntimeEffect>& chromeEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float4 u_bounds; // left, top, width, height
            uniform float4 u_base;
            uniform float u_time;
            uniform float u_speed;
            uniform float u_scale;

            half4 main(float2 p) {
                float2 uv = clamp((p - u_bounds.xy) / max(u_bounds.zw, float2(1.0)), 0.0, 1.0);
                // Vertical metallic gradient + horizon specular ridge + fine brushed streaks.
                float brush = sin(uv.y * (28.0 * u_scale) + uv.x * 3.0) * 0.055;
                float env = 0.52 + 0.36 * cos((uv.y - 0.32) * 6.28318);
                float dRidge = (uv.y - 0.56 + brush) * 7.5;
                float ridge = exp(-(dRidge * dRidge)) * 0.55;
                // Moving diagonal specular ribbon across the line/glyph domain.
                float sweepPos = fract(u_time * 0.38 * u_speed + 0.15) * 1.6 - 0.3;
                float diag = uv.x * 0.85 + uv.y * 0.28;
                float dSheen = (diag - sweepPos) * (4.5 * u_scale);
                float sheen = exp(-(dSheen * dSheen)) * (u_speed > 0.001 ? 0.72 : 0.45);
                float3 darkTint = u_base.rgb * 0.24 + float3(0.05, 0.07, 0.10);
                float3 brightTint = mix(u_base.rgb, float3(1.0), 0.78);
                float level = clamp(env + brush, 0.0, 1.0);
                float3 col = mix(darkTint, mix(u_base.rgb, brightTint, 0.45), level);
                col += float3(1.0) * (ridge * 0.45 + sheen * 0.85);
                col = clamp(col, 0.0, 1.0);
                return half4(col * u_base.a, u_base.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& iridescentEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float4 u_bounds;
            uniform float4 u_base;
            uniform float u_time;
            uniform float u_speed;
            uniform float u_scale;

            half4 main(float2 p) {
                float2 uv = clamp((p - u_bounds.xy) / max(u_bounds.zw, float2(1.0)), 0.0, 1.0);
                float phase = (uv.x * 1.45 + uv.y * 0.75) * u_scale
                            + 0.22 * sin(uv.y * 7.0 * u_scale - u_time * u_speed * 1.6)
                            - u_time * 0.42 * u_speed;
                float3 rainbow = 0.56 + 0.44 * cos(6.28318 * (phase + float3(0.0, 0.33, 0.67)));
                // Blend spectral pearlescence with the author's base tint so hue still resonates.
                float pearl = 0.65 + 0.35 * sin(uv.y * 3.14159);
                float3 col = mix(u_base.rgb * pearl, rainbow, 0.62);
                float specWave = max(0.0, sin(phase * 3.14159 * 2.0));
                float specWave2 = specWave * specWave;
                col += 0.18 * (specWave2 * specWave2);
                col = clamp(col, 0.0, 1.0);
                return half4(col * u_base.a, u_base.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& halftoneEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float4 u_bounds;
            uniform float4 u_base;
            uniform float u_time;
            uniform float u_speed;
            uniform float u_scale;
            uniform float u_pxScale;

            half4 main(float2 p) {
                float2 uv = clamp((p - u_bounds.xy) / max(u_bounds.zw, float2(1.0)), 0.0, 1.0);
                float stepPx = max(4.0, (12.0 / max(u_scale, 0.25)) * u_pxScale);
                float2 drift = float2(u_time * 18.0 * u_speed, 0.0);
                // Rotated 45 deg screen grid in layout pixel space.
                float c = 0.70710678;
                float2 gp = p + drift;
                float2 rot = float2(gp.x * c - gp.y * c, gp.x * c + gp.y * c) / stepPx;
                float2 cell = fract(rot) - 0.5;
                float dist = length(cell) * stepPx;
                float radius = stepPx * mix(0.16, 0.44, uv.y);
                float dotMask = 1.0 - smoothstep(radius - 0.85, radius + 0.85, dist);
                float3 bgCol = u_base.rgb * 0.26 + float3(0.04, 0.06, 0.12);
                float3 dotCol = clamp(u_base.rgb * 1.18 + float3(0.12), 0.0, 1.0);
                float3 col = mix(bgCol, dotCol, dotMask);
                return half4(col * u_base.a, u_base.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& sparkleEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float4 u_bounds;
            uniform float4 u_base;
            uniform float u_time;
            uniform float u_speed;
            uniform float u_scale;
            uniform float u_pxScale;

            float hash21(float2 p) {
                float3 p3 = fract(float3(p.xyx) * 0.1031);
                p3 += dot(p3, p3.yzx + 33.33);
                return fract((p3.x + p3.y) * p3.z);
            }

            half4 main(float2 p) {
                float2 uv = clamp((p - u_bounds.xy) / max(u_bounds.zw, float2(1.0)), 0.0, 1.0);
                float cellPx = max(5.0, (14.0 / max(u_scale, 0.25)) * u_pxScale);
                float2 grid = p / cellPx;
                float2 id = floor(grid);
                float2 gv = fract(grid) - 0.5;
                float glint = 0.0;
                // Deterministic neighbor star check for smooth micro-crystal glints.
                float h1 = hash21(id + float2(3.1, 7.7));
                float h2 = hash21(id + float2(19.3, 5.9));
                float2 center = (float2(h1, h2) - 0.5) * 0.52;
                float2 d = abs(gv - center);
                float pulseBase = 0.5 + 0.5 * sin(u_time * (2.6 + h1 * 3.8) * max(u_speed, 0.25) + h2 * 6.28318);
                float pulse2 = pulseBase * pulseBase;
                float pulse = pulse2 * pulse2 * pulseBase;
                float threshold = step(0.42, h1);
                float core = smoothstep(0.32, 0.0, length(d));
                float star = max(core, smoothstep(0.16, 0.0, min(d.x, d.y)) * smoothstep(0.46, 0.0, max(d.x, d.y)));
                glint = threshold * pulse * star;
                float3 richBase = mix(u_base.rgb * 0.72, u_base.rgb, 0.4 + 0.6 * (1.0 - uv.y));
                float3 starCol = mix(u_base.rgb, float3(1.0, 0.96, 0.86), 0.75);
                float3 col = clamp(richBase + starCol * glint * 1.15, 0.0, 1.0);
                return half4(col * u_base.a, u_base.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

} // namespace

sk_sp<SkShader> MaterialPaint::shaderAt(int timeMs) const {
    if (kind == MaterialKind::None || bounds.isEmpty()) return nullptr;
    const sk_sp<SkRuntimeEffect>* effect = nullptr;
    if (kind == MaterialKind::Chrome) effect = &chromeEffect();
    else if (kind == MaterialKind::Iridescent) effect = &iridescentEffect();
    else if (kind == MaterialKind::Halftone) effect = &halftoneEffect();
    else if (kind == MaterialKind::Sparkle) effect = &sparkleEffect();
    else return nullptr;

    SkRuntimeShaderBuilder builder(*effect);
    builder.uniform("u_bounds") = SkV4{
        bounds.left(), bounds.top(), std::max(bounds.width(), 1.f), std::max(bounds.height(), 1.f)
    };
    builder.uniform("u_base") = baseColorVec(baseColor);
    builder.uniform("u_time") = float(timeMs) * 0.001f;
    builder.uniform("u_speed") = speed;
    builder.uniform("u_scale") = scale;
    if (kind == MaterialKind::Halftone || kind == MaterialKind::Sparkle)
        builder.uniform("u_pxScale") = std::max(layoutScale, 0.25f);
    return builder.makeShader();
}

MaterialPaint surfaceMaterial(const krok::subtitle::native::PaintStyle& paint, const SkRect& ink, float layoutScale) {
    if (!krok::subtitle::native::isMaterialMode(paint.mode) || ink.isEmpty()) return {};
    const auto kind = paint.materialKind == "iridescent" ? MaterialKind::Iridescent
        : paint.materialKind == "halftone" ? MaterialKind::Halftone
        : paint.materialKind == "sparkle" ? MaterialKind::Sparkle : MaterialKind::Chrome;
    const auto& c = paint.color;
    const std::uint32_t argb = (std::uint32_t(c.alpha) << 24) | (std::uint32_t(c.red) << 16)
        | (std::uint32_t(c.green) << 8) | c.blue;
    const float speed = std::clamp(float(paint.materialSpeedPct) / 100.f, 0.f, 2.f);
    const float scale = std::clamp(float(paint.materialScalePct) / 100.f, 0.25f, 3.f);
    return MaterialPaint{kind, argb, speed, scale, ink, std::max(layoutScale, 0.25f)};
}

} // namespace subtitle::skia
