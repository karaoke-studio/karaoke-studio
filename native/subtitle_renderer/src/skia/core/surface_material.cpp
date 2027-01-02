#include "surface_material.h"
#include "material_texture.h"

#include "include/core/SkCanvas.h"
#include "include/core/SkData.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/core/SkSamplingOptions.h"
#include "include/core/SkString.h"
#include "include/core/SkSurface.h"
#include "include/effects/SkImageFilters.h"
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

// Stable polynomial noise avoids sin-based hashes drifting between Raster and GPU.
// Grain uses 1080p coordinates; larger folds already follow the ink height.
sk_sp<SkRuntimeEffect> texturedEffect(const char* body) {
    SkString source(R"(
        uniform float4 u_bounds;
        uniform float4 u_base;
        uniform float u_time;
        uniform float u_speed;
        uniform float u_scale;
        uniform float u_pxScale;

        float grainHash(float2 p) {
            p = mod(p, 289.0);
            float h = mod((p.x * 34.0 + 1.0) * p.x, 289.0) + p.y;
            return mod((h * 34.0 + 1.0) * h, 289.0) / 289.0;
        }
        float grainNoise(float2 p) {
            float2 i = floor(p), f = fract(p);
            f = f * f * (3.0 - 2.0 * f);
            return mix(mix(grainHash(i), grainHash(i + float2(1, 0)), f.x),
                       mix(grainHash(i + float2(0, 1)), grainHash(i + float2(1, 1)), f.x), f.y);
        }
    )");
    source.append(body);
    auto result = SkRuntimeEffect::MakeForShader(source);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

const sk_sp<SkRuntimeEffect>& foilEffect() {
    static const auto effect = texturedEffect(R"(
        half4 main(float2 p) {
            float height = max(u_bounds.w, 1.0);
            float2 q = (p - u_bounds.xy) / height * (5.0 * u_scale);
            // Both the facets and the light are fixed for a static foil surface.
            q += float2(grainNoise(q * 0.55 + float2(17, 3)),
                        grainNoise(q * 0.55 + float2(5, 29))) * 1.35;
            float2 cell = floor(q), local = fract(q);
            float first = 100.0, second = 100.0;
            float2 facet = float2(0), delta = float2(0);
            for (int y = -1; y <= 1; ++y) {
                for (int x = -1; x <= 1; ++x) {
                    float2 offset = float2(x, y);
                    float2 seed = float2(grainHash(cell + offset + float2(11, 37)),
                                        grainHash(cell + offset + float2(53, 7)));
                    float2 d = offset + 0.18 + seed * 0.64 - local;
                    float dist = dot(d, d);
                    if (dist < first) {
                        second = first; first = dist; facet = seed; delta = d;
                    } else second = min(second, dist);
                }
            }
            float wrinkle = grainNoise(q * 2.1 + float2(7, 43)) * 6.0;
            float2 bend = float2(sin(q.y * 5.0 + wrinkle), cos(q.x * 4.5 + wrinkle)) * 0.38;
            float3 normal = normalize(float3((facet - 0.5) * 2.8 + delta * 0.55 + bend, 0.85));
            float3 light = normalize(float3(0.65, -0.35, 0.9));
            float diffuse = max(dot(normal, light), 0.0);
            float3 halfway = normalize(light + float3(0, 0, 1));
            float spec = pow(max(dot(normal, halfway), 0.0), 22.0);
            float aa = max(0.025, 2.5 * u_scale * u_pxScale / height);
            float crease = 1.0 - smoothstep(aa * 0.35, aa + 0.08, second - first);
            float micro = grainNoise((p - u_bounds.xy) / u_pxScale * 0.65) - 0.5;
            float3 col = u_base.rgb * (0.38 + 0.72 * diffuse) * (1.0 - crease * 0.12);
            col += mix(u_base.rgb, float3(1), 0.6) * (spec * 0.9 + crease * diffuse * 0.24);
            col += micro * 0.035;
            return half4(clamp(col, 0.0, 1.0) * u_base.a, u_base.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& satinEffect() {
    static const auto effect = texturedEffect(R"(
        half4 main(float2 p) {
            float2 q = (p - u_bounds.xy) / max(u_bounds.w, 1.0) * u_scale;
            float fold = (q.y + 0.22 * sin(q.x * 1.65)
                          + 0.09 * sin(q.x * 3.6 + q.y * 0.7)) * 7.5;
            float t = u_time * u_speed;
            float sheen = pow(0.5 + 0.5 * sin(fold + t * 0.55), 8.0);
            float soft = 0.63 + 0.17 * cos(fold - 0.65);
            float period = max(2.4, 3.0 / u_scale) * u_pxScale;
            float2 threads = (p - u_bounds.xy) / period * 6.283185;
            float weave = sin(threads.x + 0.6 * sin(q.y * 7.0)) * 0.018 + sin(threads.y) * 0.012;
            float3 col = u_base.rgb * (soft + weave);
            col += mix(u_base.rgb, float3(1), 0.48) * sheen * 0.52;
            return half4(clamp(col, 0.0, 1.0) * u_base.a, u_base.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& waterSurfaceEffect() {
    static const auto effect = texturedEffect(R"(
        uniform shader u_height;
        uniform float u_step;

        half4 main(float2 p) {
            float h = u_height.eval(p).a;
            float2 grad = float2(u_height.eval(p + float2(u_step, 0)).a - u_height.eval(p - float2(u_step, 0)).a,
                                 u_height.eval(p + float2(0, u_step)).a - u_height.eval(p - float2(0, u_step)).a);
            float frequency = 11.0 * u_scale / max(u_bounds.w, 1.0);
            float2 q = (p - u_bounds.xy + grad * (2.6 * u_step)) * frequency * float2(0.30, 1);
            float t = u_time * u_speed * 4.4; // About 1.4 s per main wave at 40%.
            float swell = 0.43 * sin(dot(q, float2(0.72, 0.42)) - 0.46 * t);
            float phase = q.y + 0.24 * q.x + swell - 2.55 * t + 1.15;
            float crossRipple = sin(dot(q, float2(-1.36, 1.83)) + 0.48 * swell - 3.58 * t);
            float slope = 0.76 * sin(phase) + 0.24 * crossRipple;
            float detail = 1.0 - smoothstep(0.48, 1.4, frequency * u_pxScale);
            float face = smoothstep(-0.49, 0.62, slope);
            float crest = smoothstep(0.54, 0.84, slope);

            float3 base = u_base.rgb;
            float luma = dot(base, float3(0.2126, 0.7152, 0.0722));
            float3 deep = clamp(mix(float3(luma), base, 1.28), 0.0, 1.0) * 0.36;
            float3 sky = mix(base, float3(0.72, 0.87, 1.0), 0.73);
            float3 body = mix(deep, base * 0.79, mix(0.45, face, detail));
            float3 col = mix(body, sky, (0.12 * face + 0.65 * crest) * detail);

            // Jittered points have a fixed pixel radius even on short glyphs.
            float2 pixels = (p - u_bounds.xy) / u_pxScale;
            float2 grid = pixels / 6.0;
            float2 cell = floor(grid);
            float seed = grainHash(cell + float2(11, 53));
            float2 center = 0.30 + 0.40 * float2(grainHash(cell + float2(47, 13)),
                                                 grainHash(cell + float2(23, 81)));
            float point = 1.0 - smoothstep(0.22, 1.24, length((fract(grid) - center) * 6.0));
            // Keep a separate clock for sparkles, with a true freeze at zero speed.
            float flashTime = u_speed > 0.0 ? u_time : 0.0;
            float twinkle = pow(0.5 + 0.5 * sin(flashTime * (12.0 + 6.0 * seed) + seed * 37.0), 3.0);
            float glint = step(0.78, seed) * point * (0.25 + 0.75 * twinkle) * crest * detail;
            col = mix(col, float3(0.96, 0.985, 1.0), 0.93 * glint);

            // The upper lip catches the sky while the lower lip darkens into the water.
            float rim = smoothstep(0.43, 0.61, h) * (1.0 - smoothstep(0.63, 0.88, h));
            float side = grad.y - 0.21 * grad.x;
            col *= 1.0 - 0.37 * rim * smoothstep(0.025, 0.23, -side);
            col = mix(col, sky, 0.55 * rim * smoothstep(0.025, 0.23, side));
            return half4(clamp(col, 0.0, 1.0) * u_base.a, u_base.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& flowingIceEffect() {
    static const auto effect = texturedEffect(R"(
        uniform shader u_height;
        uniform shader u_ice;
        uniform float u_step;
        float iceAt(float2 uv) {
            // Blend overlapping texture regions near tile edges, without mirrored crack patterns.
            float2 f = fract(uv);
            float2 blend = 1.0 - smoothstep(float2(0), float2(0.18), min(f, 1.0 - f));
            float a = u_ice.eval(uv).r;
            float b = u_ice.eval(uv + float2(0.5, 0)).r;
            float c = u_ice.eval(uv + float2(0, 0.5)).r;
            float d = u_ice.eval(uv + float2(0.5)).r;
            return mix(mix(a, b, blend.x), mix(c, d, blend.x), blend.y);
        }
        half4 main(float2 p) {
            float height = max(u_bounds.w, 1.0);
            float factor = u_scale / (height * 2.8);
            float2 uv = (p - u_bounds.xy) * factor;
            // The bundled data texture supplies real layered ice, not synthetic crack outlines.
            float gray = iceAt(uv);
            float frost = smoothstep(0.50, 0.95, gray) * 0.70;
            float3 white = float3(1.0);
            float3 body = mix(u_base.rgb, white, 0.12) * (0.48 + gray * 0.72);
            float3 col = mix(body, white, frost);
            float tap = factor * u_pxScale;
            float slope = iceAt(uv + float2(tap * 0.7, -tap * 0.7))
                        - iceAt(uv - float2(tap * 0.7, -tap * 0.7));
            float t = u_time * u_speed;
            float band = pow(0.5 + 0.5 * sin(uv.x * 10.0 + uv.y * 7.0 - t * 0.7), 12.0);
            col = mix(col, white, min(band * (0.025 + abs(slope) * 0.15), 0.12));
            float h = u_height.eval(p).a;
            float hx = u_height.eval(p + float2(u_step, 0)).a - u_height.eval(p - float2(u_step, 0)).a;
            float hy = u_height.eval(p + float2(0, u_step)).a - u_height.eval(p - float2(0, u_step)).a;
            float3 n = normalize(float3(-hx * 4.0, -hy * 4.0, 1.0));
            float key = max(dot(n, normalize(float3(-0.5, -0.7, 0.85))), 0.0);
            float rim = 1.0 - smoothstep(0.50, 0.92, h);
            col = mix(col, white, rim * (0.24 + key * 0.16));
            return half4(clamp(col, 0.0, 1.0) * u_base.a, u_base.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& lavaEmbersEffect() {
    static const auto effect = texturedEffect(R"(
        half4 main(float2 p) {
            float height = max(u_bounds.w, 1.0);
            float2 q = (p - u_bounds.xy) / height * (4.0 * u_scale);
            q += float2(grainNoise(q * 0.8 + float2(5, 29)),
                        grainNoise(q * 0.8 + float2(37, 11))) * 1.15;
            float2 cell = floor(q), local = fract(q);
            float first = 100.0, second = 100.0;
            for (int y = -1; y <= 1; ++y) {
                for (int x = -1; x <= 1; ++x) {
                    float2 id = cell + float2(x, y);
                    float2 seed = float2(grainHash(id + float2(19, 47)), grainHash(id + float2(61, 13)));
                    float2 d = float2(x, y) + 0.15 + seed * 0.7 - local;
                    float dist = dot(d, d);
                    if (dist < first) { second = first; first = dist; }
                    else second = min(second, dist);
                }
            }
            float gap = sqrt(second) - sqrt(first);
            float aa = 2.0 * u_scale * u_pxScale / height;
            float channel = 1.0 - smoothstep(0.02 + aa, 0.12 + aa, gap);
            float core = 1.0 - smoothstep(0.2 * aa, 0.03 + aa, gap);
            float t = u_time * u_speed;
            // Heat pulses through fixed cracks, without sliding the rock texture.
            float heat = 0.70 + 0.22 * sin(t * 2.2 + q.x * 1.7 + q.y * 0.8)
                              + 0.08 * sin(t * 4.6 + q.y * 3.0);
            float brightest = max(u_base.r, max(u_base.g, u_base.b));
            // The authored hue is the sole chromatic source; incandescent highlights are neutral white.
            float3 tint = u_base.rgb / max(brightest, 0.001);
            float3 hot = mix(tint, float3(1), core * heat * 0.72);
            float rough = grainNoise(q * 7.5 + float2(7, 23));
            float3 rock = u_base.rgb * 0.045 + float3(0.012 + rough * 0.035);
            float embers = smoothstep(0.76, 0.91, grainNoise(q * 13.0 + float2(43, 3))) * 0.10;
            float glow = exp(-gap * 9.0) * 0.18;
            float3 col = rock * (1.0 - channel * 0.75)
                       + hot * channel * (0.4 + 0.6 * heat) + tint * (glow + embers) * heat;
            return half4(clamp(col, 0.0, 1.0) * u_base.a, u_base.a);
        }
    )");
    return effect;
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
                float dSheen = (diag - sweepPos) * (6.5 * u_scale);
                float sheen = exp(-(dSheen * dSheen)) * (u_speed > 0.001 ? 0.72 : 0.45);
                float3 darkTint = u_base.rgb * 0.24 + float3(0.05, 0.07, 0.10);
                float3 brightTint = mix(u_base.rgb, float3(1.0), 0.40);
                float level = clamp(env + brush, 0.0, 1.0);
                float3 col = mix(darkTint, mix(u_base.rgb, brightTint, 0.35), level);
                // Keep the authored tint through the reflections; a narrow ribbon
                // carries the brightest sheen instead of bleaching a wide white band.
                float3 highlightTint = mix(u_base.rgb, float3(1.0), 0.55);
                col += highlightTint * (ridge * 0.30 + sheen * 0.55);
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
                float stepPx = (12.0 / u_scale) * u_pxScale;
                float2 drift = float2(u_time * 18.0 * u_speed * u_pxScale, 0.0);
                // Rotate the grid in the same space as its motion.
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
                // The minimum size belongs to the 1080p pattern, even in a reduced preview.
                float cellPx = max(5.0, 14.0 / u_scale) * u_pxScale;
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

const sk_sp<SkRuntimeEffect>& inverseGrungeEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float4 u_bounds;
            uniform float4 u_base;
            uniform float4 u_spot;
            uniform float u_size;
            uniform float u_density;
            uniform float u_pxScale;

            float hash21(float2 p) {
                // Bounded integer arithmetic stays exact in float on CPU/GPU,
                // without requiring ES3 operations unsupported by Raster.
                p = mod(p, 289.0);
                float h = mod((p.x * 34.0 + 1.0) * p.x, 289.0);
                h += p.y;
                return mod((h * 34.0 + 1.0) * h, 289.0) / 289.0;
            }
            float noise(float2 p) {
                float2 cell = floor(p);
                float2 f = fract(p);
                f = f * f * (3.0 - 2.0 * f);
                return mix(mix(hash21(cell), hash21(cell + float2(1.0, 0.0)), f.x),
                           mix(hash21(cell + float2(0.0, 1.0)), hash21(cell + float2(1.0)), f.x), f.y);
            }
            float clusterWear(float2 p, float halfY, float2 seed) {
                // Preserve the original layered wear inside each independently admitted cluster.
                float2 grid = p / 6.0 + seed;
                float coarse = noise(grid * 0.45 + float2(17.0, 53.0));
                float fine = noise(grid * 1.7 + float2(4.0, 9.0));
                float chips = smoothstep(0.62, 0.74, coarse * 0.72 + fine * 0.28);
                float pits = smoothstep(0.81, 0.93, noise(grid * 3.7 + float2(29.0, 11.0)));
                float scars = smoothstep(0.75, 0.91, noise(grid * float2(0.4, 2.8) + float2(71.0, 37.0)));
                float window = 1.0 - smoothstep(0.65, 1.0, max(abs(p.x) / 8.0, abs(p.y) / halfY));
                return max(chips, max(pits, scars)) * window;
            }
            float wear(float2 grid) {
                float2 cell = floor(grid);
                float mask = 0.0;
                // The candidate lattice never changes with size or density.
                // Density only admits whole noise clusters; size scales their internal detail too.
                for (int oy = -1; oy <= 1; ++oy) {
                    for (int ox = -1; ox <= 1; ++ox) {
                        float2 id = cell + float2(ox, oy);
                        for (int mark = 0; mark < 8; ++mark) {
                            float2 key = id + float2(float(mark) * 37.0, float(mark) * 59.0);
                            if (hash21(key + float2(73.0, 19.0)) >= u_density * 0.25) continue;
                            float2 center = id + 0.2 + 0.6 * float2(
                                hash21(key + float2(11.0, 31.0)), hash21(key + float2(47.0, 7.0)));
                            float clusterSize = u_size * (0.7 + 0.3 * hash21(key + float2(23.0, 61.0)));
                            float halfY = 5.0 + 3.0 * hash21(key + float2(5.0, 97.0));
                            float2 local = (grid - center) * 24.0 / clusterSize;
                            float tap = 0.25 / (clusterSize * u_pxScale);
                            if (abs(local.x) > 8.0 + tap || abs(local.y) > halfY + tap) continue;
                            float2 seed = float2(hash21(key + float2(41.0, 13.0)),
                                                 hash21(key + float2(83.0, 43.0))) * 64.0;
                            float stamp = 0.25 * (clusterWear(local + float2(-tap, -tap), halfY, seed)
                                + clusterWear(local + float2(tap, -tap), halfY, seed)
                                + clusterWear(local + float2(-tap, tap), halfY, seed)
                                + clusterWear(local + float2(tap, tap), halfY, seed));
                            mask = max(mask, stamp);
                        }
                    }
                }
                return mask;
            }
            half4 main(float2 p) {
                // Local, time-independent coordinates keep both wipe phases on
                // the same worn ink, even when the text moves or changes color.
                float2 grid = (p - u_bounds.xy) / (24.0 * u_pxScale);
                float mask = wear(grid);
                return half4(mix(float4(u_base.rgb * u_base.a, u_base.a),
                                 float4(u_spot.rgb * u_spot.a, u_spot.a), mask));
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

// Glass refraction from the glyph's own bevel. The subtitle layer never sees
// the video behind it, so light comes from a procedural studio environment and
// the translucent body lets the composited background show through.
const sk_sp<SkRuntimeEffect>& glassEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_height; // blurred glyph coverage in local space
            uniform float4 u_bounds;
            uniform float4 u_base;
            uniform float u_time;
            uniform float u_speed;
            uniform float u_scale;
            uniform float u_pxScale;
            uniform float u_step;    // height-gradient tap distance, local px
            uniform float u_frost;   // 0 = liquid, 1 = frosted

            float hash21(float2 p) {
                float3 p3 = fract(float3(p.xyx) * 0.1031);
                p3 += dot(p3, p3.yzx + 33.33);
                return fract((p3.x + p3.y) * p3.z);
            }

            float heightAt(float2 p) { return u_height.eval(p).a; }

            half4 main(float2 p) {
                float2 uv = clamp((p - u_bounds.xy) / max(u_bounds.zw, float2(1.0)), 0.0, 1.0);
                float h = heightAt(p);
                float hx = heightAt(p + float2(u_step, 0.0)) - heightAt(p - float2(u_step, 0.0));
                float hy = heightAt(p + float2(0.0, u_step)) - heightAt(p - float2(0.0, u_step));
                float t = u_time * u_speed;
                // Liquid: slow interfering surface waves tilt the plateau.
                float2 q = p * (u_scale / (34.0 * u_pxScale));
                float2 wave = float2(sin(q.y * 1.3 + t * 1.9 + 1.7 * sin(q.x * 0.7 - t * 0.8)),
                                     cos(q.x * 1.1 - t * 1.5 + 1.3 * sin(q.y * 0.9 + t * 0.6)))
                            * (0.22 * (1.0 - u_frost));
                float3 n = normalize(float3(-hx * 4.0 + wave.x * h, -hy * 4.0 + wave.y * h, 1.0));
                float tilt = 1.0 - n.z;
                float fres = smoothstep(0.0, 0.55, tilt);

                // Refracted studio environment: bright top, drifting diagonal light bars.
                float2 e = uv + n.xy * (0.55 - 0.25 * u_frost);
                float sky = 0.55 + 0.45 * smoothstep(0.85, 0.0, e.y);
                float bars = 0.5 + 0.5 * sin((e.x * 1.4 - e.y * 0.8) * 7.5398 - t * 0.9);
                bars = bars * bars;
                bars = bars * bars;
                float env = sky * 0.75 + bars * 0.35;

                float3 body = mix(u_base.rgb, mix(u_base.rgb, float3(1.0), 0.38), u_frost);
                float3 transmit = body * (0.55 + 0.45 * env);
                float3 reflectCol = mix(float3(env), float3(1.0), 0.3);
                float3 col = mix(transmit, reflectCol, fres * 0.75);

                // Key light top-left, soft caustic bottom-right.
                float3 lightDir = normalize(float3(-0.5, -0.75, 0.9));
                float3 halfDir = normalize(lightDir + float3(0.0, 0.0, 1.0));
                float spec = pow(max(dot(n, halfDir), 0.0), mix(70.0, 14.0, u_frost)) * mix(1.1, 0.45, u_frost);
                float caustic = pow(max(dot(n, normalize(float3(0.6, 0.8, 0.5))), 0.0), 6.0)
                              * 0.35 * (1.0 - 0.5 * u_frost);
                // Thin dark refraction edge inside the silhouette keeps letters readable.
                float rim = smoothstep(0.62, 0.30, h) * smoothstep(0.02, 0.18, h);
                col = col * (1.0 - 0.45 * rim) + float3(spec + caustic);
                float grainPx = max(1.0, 1.5 / u_scale) * u_pxScale;
                col += (hash21(floor(p / grainPx)) - 0.5) * 0.10 * u_frost;
                col = clamp(col, 0.0, 1.0);

                float alpha = mix(mix(0.30, 0.62, u_frost), 0.92, fres) + 0.35 * rim;
                alpha = clamp(alpha + spec * 0.8 + caustic * 0.4, 0.0, 1.0) * u_base.a;
                return half4(col * alpha, alpha);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

sk_sp<SkShader> shapedMaterialShader(const MaterialPaint& material, int timeMs) {
    const auto& effect = material.kind == MaterialKind::FlowingIce ? flowingIceEffect()
        : material.kind == MaterialKind::WaterSurface ? waterSurfaceEffect() : glassEffect();
    SkRuntimeShaderBuilder builder(effect);
    if (material.kind == MaterialKind::FlowingIce) builder.child("u_ice") = flowingIceTextureShader();
    float step = 0.5f;
    if (material.glass) {
        builder.child("u_height") = material.glass.height->makeShader(
            SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions(SkFilterMode::kLinear),
            &material.glass.imageToLocal);
        step = std::max(material.glass.sigma * 0.5f, 0.5f);
    } else {
        // No outline available: shade a flat surface, without an edge.
        builder.child("u_height") = SkShaders::Color(SK_ColorWHITE);
    }
    const auto& b = material.bounds;
    builder.uniform("u_bounds") = SkV4{b.left(), b.top(), std::max(b.width(), 1.f), std::max(b.height(), 1.f)};
    builder.uniform("u_base") = baseColorVec(material.baseColor);
    builder.uniform("u_time") = float(timeMs) * 0.001f;
    builder.uniform("u_speed") = material.speed;
    builder.uniform("u_scale") = material.scale;
    builder.uniform("u_pxScale") = material.pixelScale;
    builder.uniform("u_step") = step;
    if (material.isGlass()) builder.uniform("u_frost") = material.kind == MaterialKind::FrostedGlass ? 1.f : 0.f;
    return builder.makeShader();
}

} // namespace

GlassShape makeGlassShape(std::span<const SkPath* const> paths) {
    SkRect area = SkRect::MakeEmpty();
    float tallest = 0.f;
    for (const SkPath* path : paths) {
        if (!path || path->isEmpty()) continue;
        const SkRect r = path->computeTightBounds();
        if (r.isEmpty()) continue;
        area.join(r);
        tallest = std::max(tallest, r.height());
    }
    if (area.isEmpty() || tallest <= 0.f) return {};
    // Rounded tube-like strokes: about 5% of the tallest glyph.
    const float sigma = std::clamp(tallest * 0.05f, 0.75f, 24.f);
    area.outset(sigma * 3.f + 2.f, sigma * 3.f + 2.f);
    const float scale = std::min({1.f, 4096.f / area.width(), 4096.f / area.height()});
    const int width = std::max(1, int(std::ceil(area.width() * scale)));
    const int height = std::max(1, int(std::ceil(area.height() * scale)));
    auto surface = SkSurfaces::Raster(SkImageInfo::MakeA8(width, height));
    if (!surface) throw std::runtime_error("Skia 玻璃材质高度图分配失败");
    SkCanvas& canvas = *surface->getCanvas();
    canvas.clear(SK_ColorTRANSPARENT);
    SkPaint layer;
    layer.setImageFilter(SkImageFilters::Blur(sigma * scale, sigma * scale, SkTileMode::kDecal, nullptr));
    canvas.saveLayer(nullptr, &layer);
    canvas.scale(scale, scale);
    canvas.translate(-area.left(), -area.top());
    SkPaint fill;
    fill.setAntiAlias(true);
    for (const SkPath* path : paths)
        if (path && !path->isEmpty()) canvas.drawPath(*path, fill);
    canvas.restore();
    GlassShape shape;
    shape.height = surface->makeImageSnapshot();
    shape.imageToLocal = SkMatrix::Translate(area.left(), area.top()) * SkMatrix::Scale(1.f / scale, 1.f / scale);
    shape.sigma = sigma;
    return shape;
}

sk_sp<SkShader> MaterialPaint::shaderAt(int timeMs) const {
    if (kind == MaterialKind::None || bounds.isEmpty()) return nullptr;
    if (usesShape()) return shapedMaterialShader(*this, timeMs);
    const sk_sp<SkRuntimeEffect>* effect = nullptr;
    if (kind == MaterialKind::Chrome) effect = &chromeEffect();
    else if (kind == MaterialKind::Iridescent) effect = &iridescentEffect();
    else if (kind == MaterialKind::Halftone) effect = &halftoneEffect();
    else if (kind == MaterialKind::Sparkle) effect = &sparkleEffect();
    else if (kind == MaterialKind::InverseGrunge) effect = &inverseGrungeEffect();
    else if (kind == MaterialKind::CrumpledFoil) effect = &foilEffect();
    else if (kind == MaterialKind::Satin) effect = &satinEffect();
    else if (kind == MaterialKind::LavaEmbers) effect = &lavaEmbersEffect();
    else return nullptr;

    SkRuntimeShaderBuilder builder(*effect);
    builder.uniform("u_bounds") = SkV4{
        bounds.left(), bounds.top(), std::max(bounds.width(), 1.f), std::max(bounds.height(), 1.f)
    };
    builder.uniform("u_base") = baseColorVec(baseColor);
    if (kind == MaterialKind::InverseGrunge) {
        auto spot = baseColorVec(spotColor.value_or((baseColor & 0xff000000U) | (~baseColor & 0x00ffffffU)));
        builder.uniform("u_spot") = spot;
    }
    if (kind != MaterialKind::InverseGrunge && kind != MaterialKind::CrumpledFoil) {
        builder.uniform("u_time") = float(timeMs) * 0.001f;
        builder.uniform("u_speed") = speed;
    }
    if (kind == MaterialKind::InverseGrunge) {
        builder.uniform("u_size") = size;
        builder.uniform("u_density") = scale;
    } else builder.uniform("u_scale") = scale;
    if (kind == MaterialKind::Halftone || kind == MaterialKind::Sparkle || kind == MaterialKind::InverseGrunge
        || kind == MaterialKind::CrumpledFoil || kind == MaterialKind::Satin || kind == MaterialKind::LavaEmbers)
        builder.uniform("u_pxScale") = pixelScale;
    return builder.makeShader();
}

MaterialPaint surfaceMaterial(const krok::subtitle::native::PaintStyle& paint, const SkRect& ink, float pixelScale) {
    if (!krok::subtitle::native::isMaterialMode(paint.mode) || ink.isEmpty()) return {};
    const auto kind = paint.materialKind == "iridescent" ? MaterialKind::Iridescent
        : paint.materialKind == "halftone" ? MaterialKind::Halftone
        : paint.materialKind == "sparkle" ? MaterialKind::Sparkle
        : paint.materialKind == "inverse_grunge" ? MaterialKind::InverseGrunge
        : paint.materialKind == "liquid_glass" ? MaterialKind::LiquidGlass
        : paint.materialKind == "frosted_glass" ? MaterialKind::FrostedGlass
        : paint.materialKind == "crumpled_foil" ? MaterialKind::CrumpledFoil
        : paint.materialKind == "satin" ? MaterialKind::Satin
        : paint.materialKind == "flowing_ice" ? MaterialKind::FlowingIce
        : paint.materialKind == "water_surface" ? MaterialKind::WaterSurface
        : paint.materialKind == "lava_embers" ? MaterialKind::LavaEmbers : MaterialKind::Chrome;
    const auto& c = paint.color;
    const std::uint32_t argb = (std::uint32_t(c.alpha) << 24) | (std::uint32_t(c.red) << 16)
        | (std::uint32_t(c.green) << 8) | c.blue;
    const float speed = std::clamp(float(paint.materialSpeedPct) / 100.f, 0.f, 2.f);
    const float scale = std::clamp(float(paint.materialScalePct) / 100.f, 0.25f, 3.f);
    MaterialPaint material{kind, argb, speed, scale, ink, pixelScale, {}};
    material.size = std::clamp(float(paint.materialSizePct) / 100.f, 0.25f, 3.f);
    if (paint.materialSpotColor) {
        const auto& spot = *paint.materialSpotColor;
        material.spotColor = (std::uint32_t(spot.alpha) << 24) | (std::uint32_t(spot.red) << 16)
            | (std::uint32_t(spot.green) << 8) | spot.blue;
    }
    return material;
}

} // namespace subtitle::skia
