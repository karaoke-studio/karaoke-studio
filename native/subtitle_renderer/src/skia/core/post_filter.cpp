#include "post_filter.h"

#include "include/core/SkData.h"
#include "include/core/SkM44.h"
#include "include/core/SkString.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string_view>

namespace subtitle::skia {
namespace {

float smoothstepf(float edge0, float edge1, float x) {
    if (edge1 <= edge0) return x >= edge1 ? 1.f : 0.f;
    const float t = std::clamp((x - edge0) / (edge1 - edge0), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

const sk_sp<SkRuntimeEffect>& chromaticEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_content;
            uniform float2 u_delta;
            half4 main(float2 coord) {
                half4 r = u_content.eval(coord + u_delta);
                half4 g = u_content.eval(coord);
                half4 b = u_content.eval(coord - u_delta);
                // Keep green core opaque and add bright prism fringes without dark haloes on outlines.
                half a = clamp(max(g.a, max(r.r, b.b)), 0.0, 1.0);
                return half4(min(r.r, a), min(g.g, a), min(b.b, a), a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& waveEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_content;
            uniform float u_time;
            uniform float u_amp;
            uniform float u_freq;
            uniform float u_speed;
            half4 main(float2 coord) {
                float dx = sin(coord.y * u_freq + u_time * u_speed)
                         + 0.45 * cos(coord.y * u_freq * 2.1 - u_time * u_speed * 1.3);
                float dy = cos(coord.x * u_freq * 0.75 - u_time * u_speed * 0.85) * 0.45;
                float2 offset = float2(dx, dy) * (u_amp * 0.68);
                return u_content.eval(coord + offset);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& glitchEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_content;
            uniform float u_time;
            uniform float u_amp;
            uniform float u_band_h;
            uniform float u_rate;
            uniform float u_strength;

            float hash21(float2 p) {
                float3 p3 = fract(float3(p.xyx) * 0.1031);
                p3 += dot(p3, p3.yzx + 33.33);
                return fract((p3.x + p3.y) * p3.z);
            }

            half4 main(float2 coord) {
                float tick = floor(u_time * u_rate);
                float row = floor(coord.y / max(u_band_h, 2.0));
                float rnd = hash21(float2(row + 1.0, tick + 7.0));
                float fine = hash21(float2(floor(coord.y / max(u_band_h * 0.35, 1.0)) + 3.0, tick * 1.37));
                // Active horizontal slices tear + subtle global scanline micro-split.
                float burst = rnd > 0.62 ? (fine - 0.5) * 2.0 : (rnd - 0.5) * 0.25;
                float shift = burst * u_amp;
                float split = (1.5 + 4.5 * u_strength) * sign(shift == 0.0 ? 1.0 : shift);
                float2 p = float2(coord.x + shift, coord.y);
                half4 r = u_content.eval(p + float2(split, 0.0));
                half4 g = u_content.eval(p);
                half4 b = u_content.eval(p - float2(split, 0.0));
                half scan = 1.0 - (0.08 * u_strength) * step(0.5, fract(coord.y / max(u_band_h * 0.28, 2.0)));
                half a = clamp(max(g.a, max(r.r, b.b)), 0.0, 1.0);
                return half4(min(r.r, a) * scan, min(g.g, a) * scan, min(b.b, a) * scan, a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& bloomEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_content;
            uniform shader u_blur;
            uniform float u_strength;
            half4 main(float2 coord) {
                half4 src = u_content.eval(coord);
                half4 blur = u_blur.eval(coord);
                half luma = max(blur.r, max(blur.g, blur.b));
                half boost = smoothstep(0.08, 0.85, luma) * u_strength * 1.35;
                half3 bloomRgb = clamp(blur.rgb * boost, half3(0.0), half3(1.0));
                half4 bloom = half4(bloomRgb, max(bloomRgb.r, max(bloomRgb.g, bloomRgb.b)));
                // Halo only: the glow goes where the text does not already cover the pixel,
                // so a wide light outline cannot wash the authored fill colours.
                return src + bloom * (1.0 - src.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& printEffect(PostFilterKind kind) {
    // Integer lattice noise avoids sin/hash precision differences on GPU and Raster.
    static const SkString common(R"(
        uniform shader u_content;
        uniform float u_strength;
        uniform float u_detail;
        uniform float u_scale;
        float paper(float2 p) {
            float2 q = floor(p + 0.001);
            return mod(mod(q.x * 13.0 + q.y * 37.0, 101.0) * 17.0, 101.0) / 100.0;
        }
    )");
    static const auto ink = [&] {
        SkString source(common);
        source.append(R"(
            half4 main(float2 p) {
                p = floor(p * 256.0 + 0.5) / 256.0;
                half4 src = u_content.eval(p);
                float2 grain = p / max(u_scale, 0.25);
                float noise = paper(grain / (1.0 + u_detail * 2.0));
                float radius = u_strength * (2.0 + 7.0 * u_detail) * u_scale;
                float r = radius * (0.25 + 0.75 * noise);
                half4 ink = half4(0.0);
                for (int i = 0; i < 8; ++i) {
                    float2 dir = float2(0.0);
                    if (i == 0) dir = float2(1.0, 0.0);
                    if (i == 1) dir = float2(-1.0, 0.0);
                    if (i == 2) dir = float2(0.0, 1.0);
                    if (i == 3) dir = float2(0.0, -1.0);
                    if (i == 4) dir = float2(0.7071, 0.7071);
                    if (i == 5) dir = float2(-0.7071, 0.7071);
                    if (i == 6) dir = float2(0.7071, -0.7071);
                    if (i == 7) dir = float2(-0.7071, -0.7071);
                    half4 tap = u_content.eval(p + dir * r);
                    if (tap.a > ink.a) ink = tap;
                }
                // Local pooling varies at the edge; opaque pen strokes remain untouched.
                float coverage = u_strength * (0.18 + 0.5 * noise);
                half4 bleed = half4(ink.rgb * 0.58, ink.a) * half(coverage);
                return src + bleed * (1.0 - src.a);
            }
        )");
        auto result = SkRuntimeEffect::MakeForShader(source);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    static const auto riso = [&] {
        SkString source(common);
        source.append(R"(
            half4 main(float2 p) {
                p = floor(p * 256.0 + 0.5) / 256.0;
                half4 src = u_content.eval(p);
                float offset = (0.5 + 5.0 * u_detail) * u_scale;
                half4 warm = u_content.eval(p + float2(offset, -offset * 0.35));
                half4 cool = u_content.eval(p + float2(-offset * 0.65, offset * 0.5));
                float grain = paper(p / max(u_scale * 1.1, 0.25));
                float fibre = paper(float2(p.x / max(u_scale * 5.0, 1.0),
                                           p.y / max(u_scale, 0.25)));
                float3 straight = float3(src.rgb) / max(float(src.a), 0.001);
                float luma = dot(straight, float3(0.2126, 0.7152, 0.0722));
                float tone = floor(clamp(luma + (grain - 0.5) * 0.18, 0.0, 0.999) * 3.0);
                half3 pigment = tone < 1.0 ? half3(0.12, 0.16, 0.27)
                              : tone < 2.0 ? half3(0.78, 0.24, 0.20) : half3(0.82, 0.63, 0.32);
                // Coloured ink plates, not separated RGB channels. The paper stays transparent.
                half a = src.a * half(grain < 0.055 ? 0.36 : 0.88 + fibre * 0.12);
                half4 printed = half4(pigment * a, a);
                half wa = warm.a * half(0.34 * (0.75 + grain * 0.25));
                half ca = cool.a * half(0.38 * (0.75 + fibre * 0.25));
                half4 under = half4(half3(0.78, 0.24, 0.20) * wa, wa);
                under = half4(half3(0.12, 0.16, 0.27) * ca, ca) + under * (1.0 - ca);
                printed += under * (1.0 - printed.a);
                return mix(src, printed, half(u_strength));
            }
        )");
        auto result = SkRuntimeEffect::MakeForShader(source);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    static const auto pixel = [&] {
        SkString source(common);
        source.append(R"(
            float bayer2(float2 p) {
                return p.y < 1.0 ? (p.x < 1.0 ? 0.0 : 2.0) : (p.x < 1.0 ? 3.0 : 1.0);
            }
            half4 main(float2 p) {
                p = floor(p * 256.0 + 0.5) / 256.0;
                float size = max(1.0, floor(1.0 + u_strength * (3.0 + 24.0 * u_detail) * u_scale));
                float2 cell = floor(p / size);
                half4 src = u_content.eval(p);
                half4 block = u_content.eval((cell + 0.5) * size);
                float2 dot = mod(floor(p / max(u_scale, 0.25) + 0.001), 4.0);
                float threshold = (4.0 * bayer2(mod(dot, 2.0)) + bayer2(floor(dot / 2.0)) + 0.5) / 16.0;
                float3 rgb = float3(block.rgb) / max(float(block.a), 0.001);
                rgb = floor(clamp(rgb, 0.0, 1.0) * 3.0 + threshold) / 3.0;
                half4 quantized = half4(half3(rgb) * block.a, block.a);
                // Full-strength alpha follows the pixel grid, including the outer silhouette.
                return mix(src, quantized, half(u_strength));
            }
        )");
        auto result = SkRuntimeEffect::MakeForShader(source);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return kind == PostFilterKind::InkBleed ? ink : kind == PostFilterKind::Risograph ? riso : pixel;
}

} // namespace

float PostFilter::envelopeAt(int tMs, int lineStartMs, int lineEndMs) const {
    if (!active()) return 0.f;
    if (trigger == PostFilterTrigger::Always) return 1.f;
    if (trigger == PostFilterTrigger::Singing) {
        if (singEndMs <= singStartMs) return 0.f;
        const float attack = smoothstepf(float(singStartMs), float(singStartMs + 80), float(tMs));
        const float release = 1.f - smoothstepf(float(singEndMs), float(singEndMs + 160), float(tMs));
        return std::clamp(attack * release, 0.f, 1.f);
    }
    // Transition: peak during line entry and line exit windows, settle to crisp text in between.
    const int entryWin = std::max(entryMs > 0 ? entryMs : 350, 1);
    const int exitWin = std::max(exitMs > 0 ? exitMs : 350, 1);
    float entryEnv = 0.f;
    if (tMs >= lineStartMs && tMs <= lineStartMs + entryWin)
        entryEnv = 1.f - smoothstepf(float(lineStartMs), float(lineStartMs + entryWin), float(tMs));
    float exitEnv = 0.f;
    if (tMs >= lineEndMs - exitWin && tMs <= lineEndMs)
        exitEnv = smoothstepf(float(lineEndMs - exitWin), float(lineEndMs), float(tMs));
    return std::clamp(std::max(entryEnv, exitEnv), 0.f, 1.f);
}

sk_sp<SkImageFilter> PostFilter::imageFilter(int tMs, int lineStartMs, int lineEndMs) const {
    const float env = envelopeAt(tMs, lineStartMs, lineEndMs);
    const float effStrength = std::clamp(strength * env, 0.f, 1.f);
    if (effStrength <= 1e-4f) return nullptr;

    const float scale = std::max(layoutScale, 0.25f);
    const float sec = float(tMs) * 0.001f;

    if (kind == PostFilterKind::Chromatic) {
        constexpr float kPi = 3.14159265358979323846f;
        const float amp = effStrength * 14.f * scale;
        const float angle = param * kPi; // 0% horizontal, 25% diagonal 45 deg, 50% vertical
        const float dx = std::cos(angle) * amp;
        const float dy = std::sin(angle) * amp;
        SkRuntimeShaderBuilder builder(chromaticEffect());
        builder.uniform("u_delta") = SkV2{dx, dy};
        const float radius = std::ceil(amp) + 1.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::Wave) {
        const float amp = effStrength * 10.f * scale;
        const float freq = (0.015f + param * 0.045f) / scale;
        const float speed = 2.0f + param * 4.0f;
        SkRuntimeShaderBuilder builder(waveEffect());
        builder.uniform("u_time") = sec;
        builder.uniform("u_amp") = amp;
        builder.uniform("u_freq") = freq;
        builder.uniform("u_speed") = speed;
        const float radius = std::ceil(amp * 1.15f) + 1.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::Glitch) {
        const float amp = effStrength * 22.f * scale;
        const float bandH = std::max(5.f, (16.f - param * 7.f) * scale);
        const float rate = 4.f + param * 16.f;
        SkRuntimeShaderBuilder builder(glitchEffect());
        builder.uniform("u_time") = sec;
        builder.uniform("u_amp") = amp;
        builder.uniform("u_band_h") = bandH;
        builder.uniform("u_rate") = rate;
        builder.uniform("u_strength") = effStrength;
        const float radius = std::ceil(amp * 1.5f) + 2.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::Bloom) {
        const float sigma = (4.0f + param * 18.0f) * scale;
        auto blurred = SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr);
        SkRuntimeShaderBuilder builder(bloomEffect());
        builder.uniform("u_strength") = effStrength;
        std::string_view names[2] = {"u_content", "u_blur"};
        sk_sp<SkImageFilter> inputs[2] = {nullptr, std::move(blurred)};
        return SkImageFilters::RuntimeShader(builder, 0.f, names, inputs, 2);
    }
    if (kind == PostFilterKind::InkBleed || kind == PostFilterKind::Risograph || kind == PostFilterKind::PixelDither) {
        SkRuntimeShaderBuilder builder(printEffect(kind));
        builder.uniform("u_strength") = effStrength;
        builder.uniform("u_detail") = param;
        builder.uniform("u_scale") = scale;
        // Maximum sampling displacement, including a pixel block's diagonal corner.
        const float radius = kind == PostFilterKind::PixelDither
            ? std::ceil((3.f + 24.f * param) * scale) + 2.f
            : std::ceil((kind == PostFilterKind::InkBleed ? 2.f + 7.f * param : 1.f + 6.f * param) * scale) + 2.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    return nullptr;
}

} // namespace subtitle::skia
