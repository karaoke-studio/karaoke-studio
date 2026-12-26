#include "post_filter.h"

#include "include/core/SkData.h"
#include "include/core/SkImage.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkRecorder.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/core/SkString.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <iterator>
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

// 编译结果由各滤镜的局部静态变量缓存，拖动参数时只需更新 uniform。
sk_sp<SkRuntimeEffect> compilePostFilterShader(const char* source) {
    auto result = SkRuntimeEffect::MakeForShader(SkString(source));
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

// 对三张固定笔触进行逐拍切换。只借用邻近较高的覆盖率，保留实心笔画与扫色交界。
const sk_sp<SkRuntimeEffect>& lineBoilEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_pose;
        uniform float u_scale;
        uniform float u_amp;

        float strokeWave(float position) {
            float t = abs(fract(position) * 2.0 - 1.0);
            return t * t * (3.0 - 2.0 * t) * 2.0 - 1.0;
        }

        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            if (src.a >= 1.0) return half4(0);
            float2 q = p / u_scale;
            float2 offset = float2(
                strokeWave(dot(q, float2(0.027, 0.041)) + u_pose),
                strokeWave(dot(q, float2(-0.037, 0.022)) - u_pose + 0.21));
            // 显式双线性采样让低强度的亚像素线宽在 GPU 与栅格后端都可见。
            float2 point = p + offset * u_amp - 0.5;
            float2 origin = floor(point) + 0.5;
            float2 f = fract(point);
            half4 donor = mix(mix(u_content.eval(origin), u_content.eval(origin + float2(1, 0)), half(f.x)),
                              mix(u_content.eval(origin + float2(0, 1)), u_content.eval(origin + float2(1, 1)),
                                  half(f.x)), half(f.y));
            if (donor.a <= src.a) return half4(0);
            // 字内半透明渐变或两侧唱色可能本就有不同覆盖率，另一侧仍有墨迹就不扩边。
            if (src.a > 0.0 && u_content.eval(p - offset * u_amp).a > 0.0) return half4(0);
            // 只输出垫在原字下的新增覆盖。按 SrcOver 反推其 alpha，使半透明边缘不重复加深。
            return donor * ((donor.a - src.a) / (donor.a * (1.0 - src.a)));
        }
    )");
    return effect;
}

// 两层连续噪声共用一次字幕采样，字芯、描边、注音和字内扫色沿同一个位移场移动。
const sk_sp<SkRuntimeEffect>& turbulenceEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float2 u_invCell;
        uniform float2 u_drift;
        uniform float2 u_detailDrift;
        uniform float2 u_amp;

        // 格点只用可精确表示的整数和二的幂取模，避免 GPU 与栅格后端因三角哈希产生不同噪声。
        float2 cellVector(float2 cell) {
            float2 c = mod(cell, 256.0);
            float2 n = mod(float2(dot(c, float2(37, 17)), dot(c, float2(13, 43))), 256.0);
            n = mod(n * n * 17.0 + c * 29.0 + c.yx * 43.0, 256.0);
            n = mod(n * 47.0 + floor(n / 8.0) * 31.0 + c.yx * 11.0, 256.0);
            return n * (2.0 / 255.0) - 1.0;
        }
        // 相邻单元共享四角的随机向量，平滑插值使运动越过单元边界时也不会跳动。
        float2 driftNoise(float2 p) {
            float2 cell = floor(p);
            float2 f = fract(p);
            float2 w = f * f * (3.0 - 2.0 * f);
            float2 top = mix(cellVector(cell), cellVector(cell + float2(1, 0)), w.x);
            float2 bottom = mix(cellVector(cell + float2(0, 1)), cellVector(cell + 1.0), w.x);
            return mix(top, bottom, w.y);
        }
        half4 main(float2 p) {
            float2 q = p * u_invCell;
            float2 broad = driftNoise(q + u_drift);
            float2 detail = driftNoise(q * 2.17 + float2(19, 47) + u_detailDrift);
            return u_content.eval(p + mix(broad, detail, 0.26) * u_amp);
        }
    )");
    return effect;
}

// 在同一条轴上同时积分预乘颜色和覆盖率，黑字也能拖开，透明边缘不会变黑。
const sk_sp<SkRuntimeEffect>& directionalBlurEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float2 u_delta;
        half4 main(float2 p) {
            float4 sum = float4(0.0);
            for (int i = -16; i <= 16; ++i) {
                float t = float(i) / 16.0;
                sum += float4(u_content.eval(p + t * u_delta)) * (1.0 - 0.5 * abs(t));
            }
            return half4(sum / 24.5);
        }
    )");
    return effect;
}

// 局部亮点直接成星；大块白笔画只在稳定的稀疏窗口内取光，避免整圈描边拉出光网。
const sk_sp<SkRuntimeEffect>& starburstSeedEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_scale;
        uniform float u_cycle;
        float luminance(half4 color) {
            return dot(float3(color.rgb), float3(0.2126, 0.7152, 0.0722));
        }
        float neighborPair(float2 p, float2 offset) {
            return max(luminance(u_content.eval(p + offset)), luminance(u_content.eval(p - offset)));
        }
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            float y = luminance(src);
            if (y <= 0.68) return half4(0.0);
            float r = 3.5 * u_scale;
            float around = max(neighborPair(p, float2(r, 0)), neighborPair(p, float2(0, r)));
            float d = 0.707107 * r;
            around = max(around, max(neighborPair(p, float2(d, d)), neighborPair(p, float2(d, -d))));
            float peak = smoothstep(0.32, 0.64, y - around);
            float2 logical = p / u_scale;
            float2 span = float2(131.0, 91.0);
            float2 cell = floor(logical / span);
            float2 center = float2(31.0 + mod(37.0 * cell.x + 17.0 * cell.y, 68.0),
                                   22.0 + mod(23.0 * cell.x + 13.0 * cell.y, 46.0));
            float distanceToSite = length(logical - cell * span - center);
            float site = 1.0 - smoothstep(1.8, 4.2, distanceToSite);
            float seed = smoothstep(0.68, 0.92, y) * max(peak, site);
            if (u_cycle >= 0.0) {
                // Nearby pixels of the same highlight pulse together, before either ray is blurred.
                float phase = fract(u_cycle + dot(logical, float2(0.0063, 0.0091)));
                float pulse = 1.0 - abs(2.0 * phase - 1.0);
                seed *= mix(0.16, 1.0, smoothstep(0.0, 1.0, pulse));
            }
            return src * half(seed);
        }
    )");
    return effect;
}

// 横纵光束共用同一组真实亮点，按剩余透明度混回可保住字心和扫字颜色。
const sk_sp<SkRuntimeEffect>& starburstCompositeEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform shader u_horizontal;
        uniform shader u_vertical;
        uniform float u_gain;
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            half3 energy = max(u_horizontal.eval(p).rgb, u_vertical.eval(p).rgb) * half(u_gain);
            half3 light = energy / (1.0 + max(energy.r, max(energy.g, energy.b)));
            return src + half4(light, max(light.r, max(light.g, light.b))) * (1.0 - src.a);
        }
    )");
    return effect;
}

// 每段分成八列，按预乘亮度对各列同一位置的像素排序。整颗像素连同覆盖率
// 一起移动，黑字也按 alpha 与背景区分。固定比较网络避免 SkSL 动态索引。
const sk_sp<SkRuntimeEffect>& pixelSortEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_step;
        uniform float u_scale;
        uniform float u_strength;
        float keyOf(half4 c) {
            return dot(float4(c), float4(0.2126, 0.7152, 0.0722, 0.01));
        }
        void orderPair(inout half4 a, inout half4 b) {
            if (keyOf(a) > keyOf(b)) {
                half4 temp = a;
                a = b;
                b = temp;
            }
        }
        half4 main(float2 p) {
            // 低分辨率下也保留一条横纹的内部，避免缩放时相邻行交错闪烁。
            float row = floor(p.y / max(u_scale * 5.0, 3.0));
            float offset = floor(mod(row * 17.0 + 11.0, 53.0) * u_step / 12.0);
            float slot = floor(mod(floor(p.x) + offset, 8.0 * u_step) / u_step);
            float2 stride = float2(u_step, 0);
            float2 origin = p - slot * stride;
            half4 a = u_content.eval(origin);
            half4 b = u_content.eval(origin + stride);
            half4 c = u_content.eval(origin + 2.0 * stride);
            half4 d = u_content.eval(origin + 3.0 * stride);
            half4 e = u_content.eval(origin + 4.0 * stride);
            half4 f = u_content.eval(origin + 5.0 * stride);
            half4 g = u_content.eval(origin + 6.0 * stride);
            half4 h = u_content.eval(origin + 7.0 * stride);
            orderPair(a,b); orderPair(c,d); orderPair(e,f); orderPair(g,h);
            orderPair(a,c); orderPair(b,d); orderPair(e,g); orderPair(f,h);
            orderPair(b,c); orderPair(f,g); orderPair(a,e); orderPair(d,h);
            orderPair(b,f); orderPair(c,g);
            orderPair(b,e); orderPair(d,g);
            orderPair(c,e); orderPair(d,f);
            orderPair(d,e);
            half4 sorted = slot < 4.0
                ? (slot < 2.0 ? (slot < 1.0 ? a : b) : (slot < 3.0 ? c : d))
                : (slot < 6.0 ? (slot < 5.0 ? e : f) : (slot < 7.0 ? g : h));
            return mix(u_content.eval(p), sorted, half(u_strength));
        }
    )");
    return effect;
}

// 柱面中心与边缘的折射率不同，接缝两侧有明暗变化。
const sk_sp<SkRuntimeEffect>& flutedGlassEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_width;
        uniform float u_strength;
        half4 main(float2 p) {
            float x = fract(p.x / u_width) * 2.0 - 1.0;
            // 折射在接缝处回到原位，避免窄笔画恰好落在两条玻璃之间时消失。
            float dx = x * (1.0 - x * x) * 0.32 * u_width * u_strength;
            half4 c = u_content.eval(p - float2(dx, 0));
            float rim = smoothstep(0.62, 0.96, abs(x));
            float glint = exp(-95.0 * (x + 0.76) * (x + 0.76));
            c.rgb = mix(c.rgb * half(1.0 - 0.27 * u_strength * rim),
                        half3(c.a), half(0.36 * glint * u_strength));
            return c;
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& radialBlurEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float2 u_center;
        uniform float u_radius;
        uniform float u_strength;
        half4 main(float2 p) {
            float2 v = p - u_center;
            // 向行中心取样，越靠近中心拖尾越短。
            float2 delta = v * (u_radius / (length(v) + 2.5 * u_radius));
            float4 sum = float4(0);
            for (int i = 0; i < 24; ++i) {
                float t = float(i) / 23.0;
                sum += float4(u_content.eval(p - t * delta)) * (1.0 - 0.8 * t);
            }
            return mix(u_content.eval(p), half4(sum / 14.4), half(u_strength));
        }
    )");
    return effect;
}

// 只让横向亮脊激发光带，避免整块白色填充变成与字等高的光墙。
const sk_sp<SkRuntimeEffect>& flareSeedEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_scale;
        float luma(half4 c) { return dot(float3(c.rgb), float3(0.2126, 0.7152, 0.0722)); }
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            float y = luma(src);
            float2 dy = float2(0, max(u_scale * 1.75, 1.0));
            float edge = y - min(luma(u_content.eval(p - dy)), luma(u_content.eval(p + dy)));
            return src * half(smoothstep(0.56, 0.90, y) * smoothstep(0.04, 0.55, edge));
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& flareCompositeEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform shader u_streak;
        uniform float u_gain;
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            half3 energy = u_streak.eval(p).rgb * half3(0.46, 0.76, 1.0) * half(u_gain);
            half peak = max(energy.r, max(energy.g, energy.b));
            return src + half4(energy, peak) * ((1.0 - src.a) / (1.0 + peak));
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& gradientMapEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float3 u_dark;
        uniform float3 u_mid;
        uniform float3 u_light;
        uniform float u_pivot;
        uniform float u_strength;
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            if (src.a <= 0.0) return half4(0);
            float y = clamp(dot(float3(src.rgb), float3(0.2126, 0.7152, 0.0722)) / src.a, 0.0, 1.0);
            float3 mapped = y < u_pivot ? mix(u_dark, u_mid, y / u_pivot)
                                       : mix(u_mid, u_light, (y - u_pivot) / (1.0 - u_pivot));
            return half4(mix(src.rgb, half3(mapped) * src.a, half(u_strength)), src.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& posterizeEffect() {
    static const auto effect = compilePostFilterShader(R"(
        uniform shader u_content;
        uniform float u_steps;
        uniform float u_strength;
        half4 main(float2 p) {
            half4 src = u_content.eval(p);
            if (src.a <= 0.0) return half4(0);
            float3 rgb = clamp(float3(src.rgb) / float(src.a), 0.0, 1.0);
            float3 reduced = floor(rgb * u_steps + 0.5) / u_steps;
            return half4(mix(src.rgb, half3(reduced) * src.a, half(u_strength)), src.a);
        }
    )");
    return effect;
}

const sk_sp<SkRuntimeEffect>& inkBleedEffect() {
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
    return ink;

}

// Keep the hash arithmetic exact on both Raster and GPU. Only the media
// clock advances the seed, so seeking and repeated exports are deterministic.
int textureTick(int tMs) {
    return int(std::floor(float(tMs) * 0.001f * 12.f));
}

sk_sp<SkRuntimeEffect> makeTextureEffect(const char* body) {
    SkString source(R"(
        uniform shader u_content;
        uniform float u_strength;
        uniform float u_detail;
        uniform float u_scale;
        uniform float u_tick;

        float randomAt(float2 cell, float salt) {
            float2 p = mod(cell + float2(37.0, 71.0) * u_tick, 2048.0);
            float n = mod(p.x * 157.0 + p.y * 313.0 + salt * 641.0, 2048.0);
            n = mod(n * n + 113.0 * p.y + 37.0 * p.x + floor(n / 16.0), 2048.0);
            return mod(n * n + n * 173.0 + p.x * p.y + floor(n / 8.0), 2048.0) / 2048.0;
        }
        float field(float2 p, float salt) {
            float2 i = floor(p);
            float2 f = smoothstep(float2(0.0), float2(1.0), fract(p));
            return mix(mix(randomAt(i, salt), randomAt(i + float2(1, 0), salt), f.x),
                       mix(randomAt(i + float2(0, 1), salt), randomAt(i + float2(1, 1), salt), f.x), f.y);
        }
        // Neutral exposure variation in premultiplied space. No tint or alpha growth.
        half4 expose(half4 src, float delta) {
            half amount = half(u_strength * delta);
            return half4(src.rgb * (1.0 - abs(amount)) + src.a * max(amount, 0.0), src.a);
        }
    )");
    source.append(body);
    auto result = SkRuntimeEffect::MakeForShader(source);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

const sk_sp<SkRuntimeEffect>& textureEffect(PostFilterKind kind) {
    switch (kind) {
    case PostFilterKind::OilPaint: {
        static const auto effect = makeTextureEffect(R"(
            // Soft Kuwahara selection. Include coverage in the variance so a dark
            // outline against transparency is also a boundary between strokes.
            float4 quadrant(float2 p, float2 stepSize, float slant, out float weight) {
                float4 sum = float4(0);
                float squares = 0.0;
                for (int y = 0; y < 3; ++y) {
                    for (int x = 0; x < 3; ++x) {
                        float2 offset = stepSize * float2(float(x), float(y));
                        offset.y += slant * offset.x;
                        float4 tap = float4(u_content.eval(p + offset));
                        sum += tap;
                        squares += dot(tap, tap);
                    }
                }
                float4 mean = sum / 9.0;
                float variance = max(0.0, squares / 9.0 - dot(mean, mean));
                float similarity = 1.0 / (1.0 + 36.0 * variance);
                weight = similarity * similarity;
                return mean * weight;
            }
            half4 main(float2 p) {
                float radius = max(1.25, (2.0 + 10.0 * u_detail) * u_scale);
                float2 stepSize = radius * float2(0.5, 0.32);
                float2 patch = floor(p / float2(radius, radius * 0.55) + 0.001);
                float slant = (randomAt(patch, 21.0) - 0.5) * 0.9;
                float a, b, c, d;
                float4 sum = quadrant(p, stepSize, slant, a);
                sum += quadrant(p, -stepSize, slant, b);
                sum += quadrant(p, stepSize * float2(-1, 1), slant, c);
                sum += quadrant(p, stepSize * float2(1, -1), slant, d);
                return mix(u_content.eval(p), half4(sum / (a + b + c + d)), half(u_strength));
            }
        )");
        return effect;
    }
    case PostFilterKind::PixelSmear: {
        static const auto effect = makeTextureEffect(R"(
            uniform float2 u_dir;
            half4 main(float2 p) {
                // A strand samples the same distance across its whole scanline.
                float across = dot(p, float2(-u_dir.y, u_dir.x));
                float row = floor(across / max(1.0, 1.5 * u_scale) + 0.001);
                float seed = randomAt(float2(row, 0), 22.0);
                float lengthPx = (4.0 + 70.0 * seed * seed) * u_strength * u_scale;
                half4 src = u_content.eval(p);
                half4 dragged = src;
                for (int i = 1; i <= 10; ++i) {
                    half4 tap = u_content.eval(p - u_dir * (lengthPx * float(i) * 0.1));
                    // Pull the last opaque sample along the streak, without punching
                    // transparent holes through thin strokes.
                    if (tap.a >= dragged.a) dragged = tap;
                }
                float amount = u_strength * (0.25 + 0.7 * randomAt(float2(row, 0), 23.0));
                return mix(src, dragged, half(amount));
            }
        )");
        return effect;
    }
    case PostFilterKind::SandDiffusion: {
        static const auto effect = makeTextureEffect(R"(
            half4 main(float2 coord) {
                float2 cell = floor(coord / max(1.0, u_scale) + 0.001);
                float2 offset = float2(randomAt(cell, 1.0), randomAt(cell, 2.0)) * 2.0 - 1.0;
                float radius = max(1.0, (1.5 + 6.5 * u_detail) * u_scale);
                // Scatter whole samples, including coverage, with a soft radial limit.
                offset *= radius * (1.0 - 0.22 * dot(offset, offset));
                return mix(u_content.eval(coord), u_content.eval(coord + offset), half(u_strength));
            }
        )");
        return effect;
    }
    case PostFilterKind::Microlens: {
        static const auto effect = makeTextureEffect(R"(
            half4 main(float2 coord) {
                float pitch = max(4.0, (5.0 + 18.0 * u_detail) * u_scale);
                float2 p = coord / pitch;
                p.x += mod(floor(p.y), 2.0) * 0.5;
                float2 cell = floor(p);
                float2 jitter = float2(randomAt(cell, 3.0), randomAt(cell, 4.0)) - 0.5;
                float2 d = fract(p) - 0.5 - jitter * 0.18;
                float lens = 1.0 - smoothstep(0.09, 0.25, dot(d, d));
                float power = 0.55 + 0.4 * randomAt(cell, 5.0);
                return mix(u_content.eval(coord), u_content.eval(coord - d * (pitch * lens * power)),
                           half(u_strength));
            }
        )");
        return effect;
    }
    case PostFilterKind::GrainClumping: {
        static const auto effect = makeTextureEffect(R"(
            half4 main(float2 coord) {
                half4 src = u_content.eval(coord);
                float2 p = coord / max(0.5, u_scale);
                float2 q = p / (2.0 + 9.0 * u_detail);
                float clump = field(q, 6.0) - 0.5;
                float speck = randomAt(floor(p + 0.001), 7.0) - 0.5;
                float density = clump * 0.44 + speck * (0.18 + 0.52 * abs(clump));
                return expose(src, density);
            }
        )");
        return effect;
    }
    case PostFilterKind::FilmWear: {
        static const auto effect = makeTextureEffect(R"(
            half4 main(float2 coord) {
                half4 src = u_content.eval(coord);
                float2 p = coord / max(0.5, u_scale);
                // Sparse soft dust motes and long, intermittent emulsion scratches.
                float2 grid = p / 15.0;
                float2 cell = floor(grid);
                float2 center = 0.18 + 0.64 * float2(randomAt(cell, 8.0), randomAt(cell, 9.0));
                float size = 0.6 + 1.9 * randomAt(cell, 10.0);
                float2 speck = (fract(grid) - center) * 15.0;
                speck.y *= 0.85 + 0.8 * randomAt(cell, 19.0);
                speck.x += speck.y * (randomAt(cell, 20.0) - 0.5);
                float dust = 1.0 - smoothstep(size * 0.45, size + 0.6, length(speck));
                dust *= step(randomAt(cell, 11.0), 0.12 + 0.78 * u_detail);
                float2 strip = float2(floor(p.x / 64.0), 0.0);
                float x = 5.0 + 54.0 * randomAt(strip, 12.0);
                float2 segment = float2(strip.x, floor(p.y / 9.0));
                float gap = randomAt(segment, 13.0);
                float scratch = 1.0 - smoothstep(0.25, 1.35, abs(mod(p.x, 64.0) - x + 0.6 * (gap - 0.5)));
                scratch *= step(randomAt(strip, 14.0), 0.15 + 0.8 * u_detail) * smoothstep(0.15, 0.6, gap);
                float mark = dust * (randomAt(cell, 15.0) < 0.65 ? -0.88 : 0.88);
                mark += scratch * (randomAt(strip, 16.0) < 0.5 ? -0.7 : 0.7);
                return expose(src, clamp(mark, -1.0, 1.0));
            }
        )");
        return effect;
    }
    case PostFilterKind::PhotocopyLoss: {
        static const auto effect = makeTextureEffect(R"(
            half4 main(float2 coord) {
                half4 src = u_content.eval(coord);
                float r = max(1.0, 1.6 * u_scale);
                half a = min(u_content.eval(coord + float2(r, 0)).a, u_content.eval(coord - float2(r, 0)).a);
                half b = min(u_content.eval(coord + float2(0, r)).a, u_content.eval(coord - float2(0, r)).a);
                float edge = max(0.0, float(src.a - min(a, b)));
                float2 p = coord / max(0.5, u_scale);
                // Keep missing toner in small connected patches even at preview resolution.
                float toner = field(p / (2.2 + 5.8 * u_detail), 17.0);
                float grit = randomAt(floor(p + 0.001), 18.0);
                float loss = smoothstep(0.70, 0.91, toner * 0.76 + grit * 0.24 + edge * 0.14);
                return src * half(1.0 - loss * u_strength);
            }
        )");
        return effect;
    }
    default:
        throw std::logic_error("Unknown texture filter");
    }
}

const sk_sp<SkRuntimeEffect>& liquidEdgeEffect() {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader u_content;
            uniform shader u_blur;
            uniform shader u_peak;
            uniform float u_strength;
            half4 main(float2 p) {
                half4 src = u_content.eval(p);
                half4 soft = u_blur.eval(p);
                // Reconstruct an isocontour from the smoothed coverage. Preserve
                // thin strokes and the color of solid cores as nearby edges join.
                float peak = float(u_peak.eval(p).a);
                float level = smoothstep(0.24, 0.58, float(soft.a) / max(peak, 0.001));
                float coverage = max(0.56 * float(src.a), peak * level);
                float3 fringe = float3(soft.rgb) / max(0.001, float(soft.a));
                float3 rgb = (fringe * (peak - float(src.a)) + float3(src.rgb)) / max(peak, 0.001);
                return mix(src, half4(rgb * coverage, coverage), half(u_strength));
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return effect;
}

const sk_sp<SkRuntimeEffect>& analogEffect(PostFilterKind kind) {
    // ES2 runtime effects need float arithmetic; power-of-two reductions stay exact.
    static const SkString noise(R"(
        float noiseAt(float2 p, float tick) {
            float2 q = mod(floor(p + 0.001), 128.0);
            float n = mod(q.x * 13.0 + q.y * 37.0 + mod(tick, 128.0) * 17.0, 128.0);
            n = mod(n * n * 17.0 + q.x * 29.0 + q.y * 43.0, 128.0);
            return mod(n * 47.0 + floor(n / 8.0) * 31.0 + q.x * 11.0, 128.0) / 127.0;
        }
    )");
    static const auto film = [&] {
        SkString source(noise);
        source.append(R"(
            uniform shader u_content;
            uniform float u_strength;
            uniform float u_detail;
            uniform float u_scale;
            uniform float u_tick;
            uniform float u_time;
            half4 main(float2 coord) {
                half4 src = u_content.eval(coord);
                float2 p = floor(coord * 256.0 + 0.5) / 256.0;
                float size = max(0.75, (1.0 + 3.0 * u_detail) * u_scale);
                float2 q = floor(p / size + 0.001);
                float grain = (noiseAt(q, u_tick) + noiseAt(q + float2(43.0, 17.0), u_tick + 13.0)
                             + noiseAt(q + float2(11.0, 59.0), u_tick + 37.0) - 1.5) / 1.5;
                float3 rgb = float3(src.rgb) / max(float(src.a), 0.001);
                float luma = dot(rgb, float3(0.2126, 0.7152, 0.0722));
                float3 aged = mix(rgb, float3(luma), 0.10) * float3(1.04, 1.0, 0.90);
                rgb = mix(rgb, aged, u_strength * 0.65);
                rgb *= 1.0 + 0.018 * u_strength * sin(u_time * 1.7);
                rgb = clamp(rgb + grain * (0.13 * u_strength), 0.0, 1.0);
                // Grain changes luminance, never the glyph's coverage or transparent canvas.
                return half4(half3(rgb) * src.a, src.a);
            }
        )");
        auto result = SkRuntimeEffect::MakeForShader(source);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    static const auto tape = [&] {
        SkString source(noise);
        source.append(R"(
            uniform shader u_content;
            uniform float u_strength;
            uniform float u_detail;
            uniform float u_scale;
            uniform float u_tick;
            uniform float u_time;
            half4 main(float2 coord) {
                float2 p = floor(coord * 256.0 + 0.5) / 256.0;
                float y = p.y / max(u_scale, 0.25);
                float pace = 0.7 + u_detail * 1.3;
                float wobble = 0.55 * sin(y * 0.025 + u_time * 1.9 * pace)
                             + 0.35 * sin(y * 0.011 - u_time * 0.9 * pace)
                             + 0.10 * (noiseAt(float2(3.0, 7.0), u_tick) * 2.0 - 1.0);
                float band = mod(y - u_time * (45.0 + u_detail * 90.0), 180.0);
                float tracking = 1.0 - smoothstep(0.0, 5.0, abs(band - 90.0));
                float dx = (wobble * 2.8 + tracking * 4.0) * u_strength * u_scale;
                half4 src = u_content.eval(coord + float2(dx, 0.0));
                half4 trail = u_content.eval(coord + float2(dx + 2.5 * u_scale, 0.0));
                half4 smear = mix(src, trail, half(0.22 * u_strength));
                half luma = dot(smear.rgb, half3(0.2126, 0.7152, 0.0722));
                half3 rgb = mix(smear.rgb, half3(luma), half(0.12 * u_strength));
                rgb *= half3(1.0 + 0.02 * u_strength, 1.0, 1.0 - 0.05 * u_strength);
                float exposure = 1.0 - 0.035 * u_strength * (0.5 + 0.5 * sin(u_time * 0.8));
                float row = noiseAt(float2(17.0, floor(y + 0.001)), u_tick);
                rgb *= half(exposure * (1.0 - tracking * 0.16 * u_strength));
                rgb += smear.a * half((row - 0.5) * 0.04 * u_strength);
                return half4(clamp(rgb, half3(0.0), half3(smear.a)), smear.a);
            }
        )");
        auto result = SkRuntimeEffect::MakeForShader(source);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    return kind == PostFilterKind::FilmGrain ? film : tape;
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

sk_sp<SkImageFilter> PostFilter::imageFilter(int tMs, int lineStartMs, int lineEndMs, SkPoint center) const {
    const float env = envelopeAt(tMs, lineStartMs, lineEndMs);
    const float effStrength = std::clamp(strength * env, 0.f, 1.f);
    if (effStrength <= 1e-4f) return nullptr;

    const float scale = std::max(layoutScale, 0.25f);
    const float sec = float(tMs) * 0.001f;

    if (kind == PostFilterKind::Chromatic || kind == PostFilterKind::DirectionalBlur) {
        constexpr float kPi = 3.14159265358979323846f;
        const bool blur = kind == PostFilterKind::DirectionalBlur;
        const float amp = effStrength * (blur ? 16.f : 14.f) * scale;
        const float angle = param * kPi; // 0% horizontal, 25% diagonal 45 deg, 50% vertical
        const float dx = std::cos(angle) * amp;
        const float dy = std::sin(angle) * amp;
        SkRuntimeShaderBuilder builder(blur ? directionalBlurEffect() : chromaticEffect());
        builder.uniform("u_delta") = SkV2{dx, dy};
        const float radius = std::ceil(amp) + 1.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::PixelSort) {
        const float step = std::max(1.f, std::round((1.f + 8.f * param) * scale));
        SkRuntimeShaderBuilder builder(pixelSortEffect());
        builder.uniform("u_step") = step;
        builder.uniform("u_scale") = scale;
        builder.uniform("u_strength") = effStrength;
        return SkImageFilters::RuntimeShader(builder, 7.f * step + 1.f, "u_content", nullptr);
    }
    if (kind == PostFilterKind::FlutedGlass) {
        const float width = std::max(4.f, (8.f + 52.f * param) * scale);
        SkRuntimeShaderBuilder builder(flutedGlassEffect());
        builder.uniform("u_width") = width;
        builder.uniform("u_strength") = effStrength;
        return SkImageFilters::RuntimeShader(builder, std::ceil(0.125f * width) + 1.f, "u_content", nullptr);
    }
    if (kind == PostFilterKind::RadialBlur) {
        const float radius = (5.f + 59.f * param) * scale;
        SkRuntimeShaderBuilder builder(radialBlurEffect());
        builder.uniform("u_center") = SkV2{center.x(), center.y()};
        builder.uniform("u_radius") = radius;
        builder.uniform("u_strength") = effStrength;
        return SkImageFilters::RuntimeShader(builder, std::ceil(radius) + 1.f, "u_content", nullptr);
    }
    if (kind == PostFilterKind::AnamorphicFlare) {
        const float sigma = (10.f + 32.f * param) * scale;
        SkRuntimeShaderBuilder seed(flareSeedEffect());
        seed.uniform("u_scale") = scale;
        auto highlights = SkImageFilters::RuntimeShader(seed, std::ceil(1.75f * scale) + 1.f, "u_content", nullptr);
        auto streak = SkImageFilters::Blur(sigma, 0.f, SkTileMode::kDecal, std::move(highlights));
        SkRuntimeShaderBuilder builder(flareCompositeEffect());
        builder.uniform("u_gain") = effStrength * (3.f + 3.f * param);
        std::string_view names[] = {"u_content", "u_streak"};
        sk_sp<SkImageFilter> inputs[] = {nullptr, std::move(streak)};
        return SkImageFilters::RuntimeShader(builder, 0.f, names, inputs, 2);
    }
    if (kind == PostFilterKind::GradientMap) {
        const auto rgb = [](std::uint32_t color) {
            return SkV3{float(color >> 16) / 255.f, float((color >> 8) & 255) / 255.f, float(color & 255) / 255.f};
        };
        SkRuntimeShaderBuilder builder(gradientMapEffect());
        builder.uniform("u_dark") = rgb(gradientColors[0]);
        builder.uniform("u_mid") = rgb(gradientColors[1]);
        builder.uniform("u_light") = rgb(gradientColors[2]);
        builder.uniform("u_pivot") = 0.05f + 0.90f * param;
        builder.uniform("u_strength") = effStrength;
        return SkImageFilters::RuntimeShader(builder, 0.f, "u_content", nullptr);
    }
    if (kind == PostFilterKind::Posterize) {
        SkRuntimeShaderBuilder builder(posterizeEffect());
        builder.uniform("u_steps") = 1.f + std::round(10.f * param);
        builder.uniform("u_strength") = effStrength;
        return SkImageFilters::RuntimeShader(builder, 0.f, "u_content", nullptr);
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
    if (kind == PostFilterKind::LineBoil) {
        // 歌词行自己的时钟决定笔触相位；相同时间回拖、逐帧导出始终得到同一个结果。
        const int holdMs = std::lround(300.f - 200.f * param);
        const int pose = (std::max(0, tMs - lineStartMs) / holdMs) % 3;
        const float amplitude = 2.75f * effStrength * scale;
        SkRuntimeShaderBuilder builder(lineBoilEffect());
        builder.uniform("u_pose") = float(pose) / 3.f;
        builder.uniform("u_scale") = scale;
        builder.uniform("u_amp") = amplitude;
        return SkImageFilters::RuntimeShader(builder, std::ceil(1.415f * amplitude) + 2.f, "u_content", nullptr);
    }
    if (kind == PostFilterKind::Turbulence) {
        const float cell = (18.f + 56.f * param) * scale;
        const float amp = 16.f * effStrength * scale;
        SkRuntimeShaderBuilder builder(turbulenceEffect());
        // 热浪使用纵向细长的扰动区。画面坐标朝下，采样坐标随时间增加会使扰动向上穿过文字。
        builder.uniform("u_invCell") = heatHaze ? SkV2{1.9f / cell, 0.56f / cell}
                                               : SkV2{1.f / cell, 1.f / cell};
        builder.uniform("u_drift") = heatHaze ? SkV2{0.08f * sec, 0.86f * sec}
                                             : SkV2{0.57f * sec, -0.19f * sec};
        builder.uniform("u_detailDrift") = heatHaze ? SkV2{-0.12f * sec, 1.43f * sec}
                                                   : SkV2{-0.29f * sec, 0.73f * sec};
        builder.uniform("u_amp") = SkV2{amp, amp * (heatHaze ? 0.18f : 1.f)};
        // 两个噪声分量均在 [-1, 1] 内，以对角线位移预留采样范围。
        const float radius = std::ceil(1.415f * amp) + 1.f;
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
    if (kind == PostFilterKind::Starburst) {
        // 从当前字幕层提取光源，再沿两条轴分别扩散；子滤镜声明范围以保留字外光束。
        SkRuntimeShaderBuilder seedBuilder(starburstSeedEffect());
        seedBuilder.uniform("u_scale") = scale;
        seedBuilder.uniform("u_cycle") = starburstTwinkle ? float((tMs % 1600 + 1600) % 1600) / 1600.f : -1.f;
        auto seeds = SkImageFilters::RuntimeShader(seedBuilder, std::ceil(3.5f * scale) + 1.f,
                                                  "u_content", nullptr);
        const float width = 8.f + 26.f * param;
        const float sigma = width * scale;
        sk_sp<SkImageFilter> inputs[] = {
            nullptr, SkImageFilters::Blur(sigma, 0.f, SkTileMode::kDecal, seeds),
            SkImageFilters::Blur(0.f, sigma, SkTileMode::kDecal, std::move(seeds))
        };
        std::string_view names[] = {"u_content", "u_horizontal", "u_vertical"};
        SkRuntimeShaderBuilder builder(starburstCompositeEffect());
        // 延长光束会摊薄亮点能量；补偿后再在着色器内平滑压亮，保持连续衰减的细尖。
        builder.uniform("u_gain") = effStrength * (3.f + 0.90f * width);
        return SkImageFilters::RuntimeShader(builder, 0.f, names, inputs, 3);
    }
    if (kind == PostFilterKind::InkBleed) {
        SkRuntimeShaderBuilder builder(inkBleedEffect());
        builder.uniform("u_strength") = effStrength;
        builder.uniform("u_detail") = param;
        builder.uniform("u_scale") = scale;
        // Conservative sampling margin for irregular outward ink.
        const float radius = std::ceil((2.f + 7.f * param) * scale) + 2.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::LiquidEdge) {
        const float sigma = std::max(0.8f, (1.5f + 10.f * param) * scale);
        SkRuntimeShaderBuilder builder(liquidEdgeEffect());
        builder.uniform("u_strength") = effStrength;
        // Include the blur's full footprint. A peak taken only from its center
        // can amplify isolated anti-aliased pixels at the edge of the kernel.
        const float reach = std::ceil(3.f * sigma) + 1.f;
        std::string_view names[] = {"u_content", "u_blur", "u_peak"};
        sk_sp<SkImageFilter> inputs[] = {
            nullptr, SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr),
            SkImageFilters::Dilate(reach, reach, nullptr)
        };
        return SkImageFilters::RuntimeShader(builder, 0.f, names, inputs, 3);
    }
    if (kind == PostFilterKind::SandDiffusion || kind == PostFilterKind::Microlens
        || kind == PostFilterKind::GrainClumping || kind == PostFilterKind::FilmWear
        || kind == PostFilterKind::PhotocopyLoss || kind == PostFilterKind::OilPaint
        || kind == PostFilterKind::PixelSmear) {
        SkRuntimeShaderBuilder builder(textureEffect(kind));
        builder.uniform("u_strength") = effStrength;
        builder.uniform("u_detail") = param;
        builder.uniform("u_scale") = scale;
        builder.uniform("u_tick") = dynamicSampling ? float(textureTick(tMs)) : 0.f;
        float radius = 0.f;
        if (kind == PostFilterKind::OilPaint) radius = std::ceil(1.1f * (2.f + 10.f * param) * scale) + 2.f;
        if (kind == PostFilterKind::PixelSmear) {
            constexpr float tau = 6.28318530718f;
            const float angle = (param - 0.5f) * tau;
            const auto snap = [](float v) { return std::abs(v) < 1e-5f ? 0.f : v; };
            builder.uniform("u_dir") = SkV2{snap(std::cos(angle)), snap(std::sin(angle))};
            radius = std::ceil(74.f * effStrength * scale) + 1.f;
        }
        if (kind == PostFilterKind::SandDiffusion) radius = std::ceil((1.5f + 6.5f * param) * scale) + 1.f;
        if (kind == PostFilterKind::Microlens) radius = std::ceil((2.5f + 9.f * param) * scale) + 2.f;
        if (kind == PostFilterKind::PhotocopyLoss) radius = std::ceil(1.6f * scale) + 1.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    if (kind == PostFilterKind::FilmGrain || kind == PostFilterKind::TapeDistortion) {
        SkRuntimeShaderBuilder builder(analogEffect(kind));
        builder.uniform("u_strength") = effStrength;
        builder.uniform("u_detail") = param;
        builder.uniform("u_scale") = scale;
        builder.uniform("u_tick") = std::floor(sec * 24.f);
        builder.uniform("u_time") = sec;
        const float radius = kind == PostFilterKind::FilmGrain ? 0.f : std::ceil(11.f * scale) + 2.f;
        return SkImageFilters::RuntimeShader(builder, radius, "u_content", nullptr);
    }
    return nullptr;
}

float PostFilter::extraReach() const {
    if (kind != PostFilterKind::Starburst) return 0.f;
    // The ray gain lifts the blur's tail above one level up to about five sigma.
    return 2.f * (8.f + 26.f * param) * std::max(layoutScale, 0.25f);
}

bool PostFilterChain::active() const {
    return std::ranges::any_of(filters, [](const PostFilter& filter) { return filter.active(); });
}

int PostFilterChain::chainedCount() const {
    return int(std::ranges::count_if(filters, [](const PostFilter& filter) {
        return filter.active() && filter.kind != PostFilterKind::LineBoil;
    }));
}

const PostFilter* PostFilterChain::lineBoil() const {
    const auto it = std::ranges::find_if(filters, [](const PostFilter& filter) {
        return filter.active() && filter.kind == PostFilterKind::LineBoil;
    });
    return it == filters.end() ? nullptr : &*it;
}

const PostFilter* PostFilterChain::afterimage() const {
    const auto it = std::ranges::find_if(filters, [](const PostFilter& filter) {
        return filter.active() && filter.kind == PostFilterKind::Afterimage;
    });
    return it == filters.end() ? nullptr : &*it;
}

sk_sp<SkImageFilter> PostFilterChain::imageFilter(int tMs, int lineStartMs, int lineEndMs, SkPoint center,
                                                 Pass pass) const {
    sk_sp<SkImageFilter> chain;
    bool include = pass != Pass::HistoryOutput;
    for (const auto& filter : filters) {
        if (filter.kind == PostFilterKind::Afterimage) {
            if (pass == Pass::HistoryInput) break;
            include = true;
            continue;
        }
        if (!include || filter.kind == PostFilterKind::LineBoil) continue;
        auto next = filter.imageFilter(tMs, lineStartMs, lineEndMs, center);
        if (!next) continue;
        // Compose(outer, inner) runs inner first: the later filter processes the earlier one's output.
        chain = chain ? SkImageFilters::Compose(std::move(next), std::move(chain)) : std::move(next);
    }
    return chain;
}

sk_sp<SkImageFilter> PostFilterChain::lineBoilFilter(int tMs, int lineStartMs, int lineEndMs) const {
    const auto* boil = lineBoil();
    return boil ? boil->imageFilter(tMs, lineStartMs, lineEndMs, {}) : nullptr;
}

PostFilterChain::RasterKey PostFilterChain::rasterKey(Pass pass, int tMs) const {
    RasterKey key{this, pass};
    bool include = pass != Pass::HistoryOutput;
    for (const auto& filter : filters) {
        if (filter.kind == PostFilterKind::Afterimage) {
            if (pass == Pass::Full) return {};
            if (pass == Pass::HistoryInput) break;
            include = true;
            continue;
        }
        if (!include) continue;
        if (filter.trigger != PostFilterTrigger::Always) return {};
        if (filter.dynamicSampling) key.tick = textureTick(tMs);
        switch (filter.kind) {
        case PostFilterKind::SandDiffusion:
        case PostFilterKind::Microlens:
        case PostFilterKind::GrainClumping:
        case PostFilterKind::FilmWear:
        case PostFilterKind::PhotocopyLoss:
        case PostFilterKind::OilPaint:
        case PostFilterKind::PixelSmear:
        case PostFilterKind::LiquidEdge:
        case PostFilterKind::PixelSort:
        case PostFilterKind::FlutedGlass:
        case PostFilterKind::RadialBlur:
        case PostFilterKind::AnamorphicFlare:
        case PostFilterKind::GradientMap:
        case PostFilterKind::Posterize:
            break;
        default:
            return {};
        }
    }
    return key;
}

float PostFilterChain::extraReach() const {
    float reach = 0.f;
    for (const auto& filter : filters)
        if (filter.active() && filter.kind != PostFilterKind::LineBoil) reach += filter.extraReach();
    return reach;
}

float PostFilterChain::layoutScale() const {
    return filters.empty() ? 1.f : filters.front().layoutScale;
}

namespace {
SkIRect alphaBounds(const SkPixmap& pixels, auto rowAt, auto hasAlpha) {
    auto ink = SkIRect::MakeEmpty();
    for (int row = 0; row < pixels.height(); ++row) {
        const auto* begin = rowAt(row);
        const auto* end = begin + pixels.width();
        const auto* first = std::find_if(begin, end, hasAlpha);
        if (first == end) continue;
        const auto last = std::find_if(std::make_reverse_iterator(end), std::make_reverse_iterator(first), hasAlpha);
        ink.join(SkIRect::MakeLTRB(int(first - begin), row, int(last.base() - begin), row + 1));
    }
    return ink;
}
}

SkIRect contentBounds(const SkPixmap& pixels) {
    const auto type = pixels.colorType();
    if (type != kRGBA_8888_SkColorType && type != kBGRA_8888_SkColorType)
        return SkIRect::MakeWH(pixels.width(), pixels.height());
    // Both byte orders store alpha last, the most significant byte of a little-endian word.
    static_assert(std::endian::native == std::endian::little);
    return alphaBounds(pixels, [&](int y) { return pixels.addr32(0, y); },
                       [](std::uint32_t pixel) { return SkColorGetA(pixel) != 0; });
}

int PostFilterLayer::filterReach(const SkImageFilter& filter, const SkMatrix& matrix, float extraReach) {
    const auto output = SkIRect::MakeWH(256, 256);
    const auto available = output.makeOutset(1 << 16, 1 << 16);
    const auto input = filter.filterBounds(output, matrix, SkImageFilter::kReverse_MapDirection, &available);
    return std::max({output.left() - input.left(), output.top() - input.top(),
                     input.right() - output.right(), input.bottom() - output.bottom(), 0})
        + int(std::ceil(extraReach)) + 1;
}

namespace {
// Compare the actual unfiltered premultiplied pixels, including alpha. This also
// handles seeks, a reversing wipe, and changes from a shader or an animated glyph.
SkIRect changedPixels(const SkPixmap& a, const SkPixmap& b) {
    auto dirty = SkIRect::MakeEmpty();
    const int bytes = a.info().bytesPerPixel();
    for (int y = 0; y < a.height(); ++y) {
        const auto* x = static_cast<const unsigned char*>(a.addr(0, y));
        const auto* z = static_cast<const unsigned char*>(b.addr(0, y));
        const int size = a.width() * bytes;
        if (!std::memcmp(x, z, size)) continue;
        int left = 0, right = size;
        while (left + 64 <= size && !std::memcmp(x + left, z + left, 64)) left += 64;
        while (right - 64 >= left && !std::memcmp(x + right - 64, z + right - 64, 64)) right -= 64;
        dirty.join(SkIRect::MakeLTRB(left / bytes, y, right / bytes, y + 1));
    }
    return dirty;
}
}

bool RasterFilterCache::composite(SkCanvas& canvas, PostFilterChain::RasterKey key, sk_sp<SkImage> input,
                                  const SkIRect& local, int reach, sk_sp<SkImageFilter> filter) {
    SkPixmap pixels;
    if (!input->peekPixels(&pixels) || pixels.computeByteSize() > (4u << 20)) return false;
    const auto samePass = [&](const Entry& e) { return e.key.chain == key.chain && e.key.pass == key.pass; };
    if (!samePass(entries_[0])) std::swap(entries_[0], entries_[1]);
    auto& entry = entries_[0];
    SkPixmap last;
    auto dirty = SkIRect::MakeWH(local.width(), local.height());
    if (samePass(entry) && entry.local == local && entry.input && entry.input->peekPixels(&last)
        && last.info() == pixels.info()) {
        if (entry.key.tick == key.tick) {
            dirty = changedPixels(last, pixels);
            if (!dirty.isEmpty()) dirty.outset(reach, reach);
        }
    } else {
        entry = {};
        entry.output = SkSurfaces::Raster(pixels.info());
        if (!entry.output) return false;
        entry.local = local;
    }
    const float x = float(local.left()), y = float(local.top());
    if (!dirty.isEmpty()) {
        SkCanvas& layer = *entry.output->getCanvas();
        SkAutoCanvasRestore restore(&layer, true);
        layer.clipIRect(dirty);
        layer.clear(SK_ColorTRANSPARENT);
        // Only clip the destination. Keep the full input available for samples
        // on either side of the changed region, in the original shader space.
        layer.translate(-x, -y);
        SkPaint paint;
        paint.setImageFilter(std::move(filter));
        layer.saveLayer(nullptr, &paint);
        layer.drawImage(input, x, y);
    }
    entry.key = key;
    entry.input = std::move(input);
    entry.output->draw(&canvas, x, y, SkSamplingOptions(), nullptr);
    return true;
}

bool PostFilterLayer::supportsBounds(SkCanvas& canvas) {
    // On GPU, changing the texture extent can change sampling precision.
    const auto* recorder = canvas.baseRecorder();
    if (recorder && recorder->type() != SkRecorder::Type::kCPU) return false;
    const SkMatrix& ctm = canvas.getTotalMatrix();
    // Only an integer translation keeps the layer's pixels on the device grid,
    // so the bounded layer filters exactly the samples the full layer would.
    return ctm.isTranslate() && ctm.getTranslateX() == std::floor(ctm.getTranslateX())
        && ctm.getTranslateY() == std::floor(ctm.getTranslateY());
}

PostFilterLayer::PostFilterLayer(SkCanvas& canvas, sk_sp<SkImageFilter> filter, float extraReach,
                                 Mode mode)
    : canvas_(&canvas), filter_(std::move(filter)), flags_(mode == Mode::TintF16 ? SkCanvas::kF16ColorType : 0),
      saveCount_(canvas.getSaveCount()) {
    SkImageInfo info;
    std::size_t rowBytes = 0;
    device_ = canvas.getDeviceClipBounds();
    if (filter_ && supportsBounds(canvas) && !device_.isEmpty() && canvas.accessTopLayerPixels(&info, &rowBytes)) {
        const auto& ctm = canvas.getTotalMatrix();
        // The input a filter needs around an output pixel is also how far its
        // output can reach beyond the content.
        // The available input must not limit the answer, so it is far larger than any reach.
        if (mode != Mode::TintF16) reach_ = filterReach(*filter_, ctm, extraReach);
        translation_ = {int(ctm.getTranslateX()), int(ctm.getTranslateY())};
        // The filtered layer would also hold content up to that reach outside the
        // clip, which bleeds into it. Skia sizes a layer by its filter's input, so
        // a filter that shrinks this area onto one pixel asks for exactly that
        // area, yet its restore produces a single transparent pixel.
        const auto wanted = device_.makeOutset(reach_, reach_);
        // Skia rescales larger layers, which would leave the device grid.
        const int maxLayer = std::max(2 * std::max(device_.width(), device_.height()), 2048);
        if (std::max(wanted.width(), wanted.height()) <= maxLayer) {
            const auto pixel = SkIPoint::Make(wanted.left() + wanted.width() / 2, wanted.top() + wanted.height() / 2)
                - translation_;
            const auto dot = SkRect::MakeXYWH(float(pixel.x()), float(pixel.y()), 1.f, 1.f);
            const auto local = SkRect::Make(wanted.makeOffset(-translation_.x(), -translation_.y()));
            const float halfW = std::max(dot.centerX() - local.left(), local.right() - dot.centerX()) + 1.f;
            const float halfH = std::max(dot.centerY() - local.top(), local.bottom() - dot.centerY()) + 1.f;
            SkMatrix shrink;
            shrink.setScale(0.5f / halfW, 0.5f / halfH, dot.centerX(), dot.centerY());
            // A tint reads only the pixel it colors. Preserve the original layer
            // origin so the rasterizer samples the same animated outlines.
            auto input = mode == Mode::TintF16 ? SkImageFilters::Crop(local, nullptr) : nullptr;
            SkPaint plain;
            plain.setImageFilter(SkImageFilters::Crop(dot, SkTileMode::kDecal,
                SkImageFilters::MatrixTransform(shrink, SkSamplingOptions(), std::move(input))));
            canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, &plain, flags_));
            // A rescaled layer would hold fewer pixels than the area it covers.
            SkIPoint origin;
            if (canvas.accessTopLayerPixels(&info, &rowBytes, &origin)
                && SkIRect::MakePtSize(origin, info.dimensions()).contains(wanted)) {
                bounded_ = true;
                return;
            }
            canvas.restoreToCount(saveCount_);
        }
    }
    SkPaint paint;
    paint.setImageFilter(filter_);
    canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, &paint, flags_));
}

PostFilterLayer::~PostFilterLayer() {
    if (!finished_) canvas_->restoreToCount(saveCount_);
}

void PostFilterLayer::finish(RasterFilterCache* cache, PostFilterChain::RasterKey key) {
    if (finished_) return;
    finished_ = true;
    if (!bounded_) {
        canvas_->restoreToCount(saveCount_);
        return;
    }
    // Close any layer still open above the plain one, as a full restore would.
    canvas_->restoreToCount(saveCount_ + 1);
    // peekPixels would return the base surface; the collected content lives in the top layer.
    SkImageInfo info;
    std::size_t rowBytes = 0;
    SkIPoint origin;
    void* addr = canvas_->accessTopLayerPixels(&info, &rowBytes, &origin);
    if (!addr) {
        canvas_->restoreToCount(saveCount_);
        throw std::runtime_error("Skia 画面滤镜图层无法取样");
    }
    const SkPixmap pixels(info, addr, rowBytes);
    // The last half-float holds alpha. Keep even sub-byte fades in the tint.
    auto area = (flags_ & SkCanvas::kF16ColorType) && pixels.colorType() == kRGBA_F16_SkColorType
        ? alphaBounds(pixels, [&](int y) { return pixels.addr64(0, y); },
                      [](std::uint64_t pixel) { return (pixel >> 48) != 0; })
        : contentBounds(pixels);
    sk_sp<SkImage> content;
    if (!area.isEmpty()) {
        area.outset(reach_, reach_);
        area.intersect(SkIRect::MakeWH(pixels.width(), pixels.height()));
        SkPixmap subset;
        if (pixels.extractSubset(&subset, area)) content = SkImages::RasterFromPixmapCopy(subset);
        if (!content) {
            canvas_->restoreToCount(saveCount_);
            throw std::runtime_error("Skia 画面滤镜内容复制失败");
        }
    }
    // The plain layer only collected the content; it composites nothing.
    canvas_->clear(SK_ColorTRANSPARENT);
    canvas_->restoreToCount(saveCount_);
    if (!content) return;
    const auto bounds = area.makeOffset(origin.x() - translation_.x(), origin.y() - translation_.y());
    if (cache && key.chain && cache->composite(*canvas_, key, content, bounds, reach_, filter_)) return;
    const auto local = SkRect::Make(bounds);
    SkPaint paint;
    paint.setImageFilter(filter_);
    // A restore evaluates the filter over the destination's whole clip, and runtime
    // shader filters have unbounded output; the clip keeps them to the content's reach.
    canvas_->save();
    canvas_->clipRect(local);
    canvas_->saveLayer(SkCanvas::SaveLayerRec(&local, &paint, flags_));
    canvas_->drawImage(content, local.left(), local.top());
    canvas_->restoreToCount(saveCount_);
}

} // namespace subtitle::skia
