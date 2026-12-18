#include "visual_exit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// 纸纹固定在字面局部坐标。时间只控制墨水的扩散和撕口的位置，回拖不会改变纤维分布。
sk_sp<SkRuntimeEffect> paperShader(const char* body) {
    SkString code(R"(
        uniform shader content;
        uniform float2 center;
        uniform float2 axis;
        uniform float2 extent;
        uniform float em;
        uniform float p;
        uniform float entering;
        float2 local(float2 pos) {
            float2 d = (pos - center) / em;
            return float2(dot(d, axis), dot(d, abs(axis.yx)));
        }
        float hash(float2 cell) {
            float n = mod(dot(mod(cell, 127.0), float2(43.0, 79.0)), 251.0);
            return mod(n * n * 11.0 + 13.0 * n + 17.0, 251.0) / 251.0;
        }
        float noise(float2 q) {
            float2 i = floor(q);
            float2 f = fract(q);
            f *= f * (3.0 - 2.0 * f);
            return mix(mix(hash(i), hash(i + float2(1.0, 0.0)), f.x),
                       mix(hash(i + float2(0.0, 1.0)), hash(i + 1.0), f.x), f.y);
        }
    )");
    code.append(body);
    auto result = SkRuntimeEffect::MakeForShader(code);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

const sk_sp<SkRuntimeEffect>& inkBleed() {
    static const auto program = paperShader(R"(
        half4 main(float2 pos) {
            float2 q = local(pos);
            float grain = noise(q * float2(12.0, 87.0));
            float wet = noise(q * 3.6 + grain * 0.22);
            float pool = noise(q * 1.7 + wet * 0.58);
            float soak = 0.56 * pool + 0.30 * wet + 0.14 * grain;
            float amount = smoothstep(0.0, 0.95, p);
            float2 drift = axis * (grain - 0.5) + abs(axis.yx) * (wet - 0.5);
            float spread = mix(0.18, 0.075, entering) * em * amount;
            float2 samplePos = pos + drift * spread;
            half4 src = content.eval(pos);
            float front = soak - (0.88 * p - 0.08);
            float coverage = smoothstep(-0.09, 0.06, front) * (1.0 - smoothstep(0.82, 1.0, p));
            float dry = mix(1.0, smoothstep(0.0, 0.23, front), smoothstep(0.0, 0.16, p)) *
                        (1.0 - smoothstep(0.08, 0.72, p));
            float disperse = smoothstep(0.0, 0.60, p + (soak - 0.5) * amount);
            float fade = 1.0 - smoothstep(0.29 + 0.42 * soak, 1.0, p);
            // 墨迹只在入场尚未干透、退场开始洇散的像素可见，其余像素不取九次扩散采样。
            // Raster 只在循环入口跳过整组像素，故以单次循环包住。
            bool stained = entering > 0.5 ? coverage > 0.0 && dry < 1.0 : disperse > 0.0 && fade > 0.0;
            half4 stain = half4(0.0);
            if (stained) {
                for (int once = 0; once < 1; ++once) {
                    // 从原有笔画向外洇开，沿纸纤维的扩散距离略大于垂直方向。
                    stain = content.eval(samplePos) * 0.20;
                    for (int i = 0; i < 8; ++i) {
                        float angle = float(i) * 2.39996;
                        float2 ray = axis * cos(angle) + abs(axis.yx) * (0.74 * sin(angle));
                        stain += content.eval(samplePos + ray * (spread * (0.36 + 0.09 * float(i)))) * 0.10;
                    }
                    half3 dye = mix(half3(0.045, 0.09, 0.18), half3(0.24, 0.46, 0.57), half(wet));
                    stain.rgb = mix(stain.rgb, dye * stain.a, half(0.84 * amount));
                }
            }
            if (entering > 0.5) {
                return mix(stain, src, half(dry)) * half(coverage);
            }
            return mix(src, stain, half(disperse)) * half(fade * (1.0 - 0.32 * amount * grain));
        }
    )");
    return program;
}

const sk_sp<SkRuntimeEffect>& paperTear() {
    static const auto program = paperShader(R"(
        half4 main(float2 pos) {
            float2 q = local(pos);
            float y = q.y / extent.y;
            float fibers = noise(q * float2(16.0, 98.0));
            float grain = noise(q * 82.0);
            float gate = smoothstep(0.0, 0.10, p) * (1.0 - smoothstep(0.87, 1.0, p));
            float edge = (1.0 - smoothstep(0.88, 1.10, abs(y))) *
                         (1.0 - smoothstep(0.0, 0.12, abs(q.x) - extent.x));
            half4 src = content.eval(pos);
            if (entering > 0.5) {
                // 不同尺度的破口、毛边和纸屑，毛边仅覆盖尚未揭开的窄条。
                float jag = 0.29 * (noise(float2(4.0 * q.y, 7.0)) - 0.5)
                          + 0.11 * (noise(float2(21.0 * q.y, 3.0)) - 0.5) + 0.085 * (fibers - 0.5);
                float front = mix(extent.x + 0.34, -extent.x - 0.34, p);
                float d = q.x - front + 0.11 * y + jag;
                float reveal = 1.0 - smoothstep(-0.012, 0.012, d);
                float width = 0.043 + 0.068 * fibers;
                float strip = smoothstep(-0.04, 0.0, d) * (1.0 - smoothstep(width, width + 0.015, d));
                float shade = 1.0 - 0.36 * smoothstep(-0.14, 0.0, d) * gate;
                src.rgb *= half(shade);
                float3 paper = mix(float3(1.0, 0.98, 0.89), float3(0.62, 0.48, 0.34),
                                   smoothstep(0.0, width, d) * (0.64 + 0.36 * grain));
                half4 rim = half4(paper, 1.0) * half(strip * edge * gate);
                return rim + (1.0 - rim.a) * src * half(mix(1.0, reveal, smoothstep(0.0, 0.08, p)));
            }
            // 从行尾斜向揭起。将卷边视为圆柱，反解弧长，在背面显示反折的字迹。
            float radius = min(0.27, extent.x * 0.38) * smoothstep(0.0, 0.24, p);
            float front = mix(extent.x + 0.34, -extent.x - 0.48, p) - 0.21 * y + 0.046 * y * y;
            float d = q.x - front;
            float u = clamp(d / max(0.001, radius), -1.0, 1.0);
            float z = sqrt(max(0.0, 1.0 - u * u));
            float arc = radius * (1.5707963 - asin(u));
            float2 folded = pos + em * (axis * (radius + arc - d) + abs(axis.yx) * (0.18 * arc));
            half4 print = content.eval(folded);
            float band = (1.0 - smoothstep(radius - 0.015, radius, abs(d))) * edge * gate;
            float keep = 1.0 - smoothstep(-0.02, 0.0, d);
            src *= half(mix(1.0, keep, smoothstep(0.0, 0.10, p)) * (1.0 - smoothstep(0.88, 1.0, p)));
            src.rgb *= half(1.0 - 0.52 * gate * smoothstep(-radius - 0.16, -radius, d));
            float shade = 0.34 + 0.56 * z + 0.14 * u + 0.06 * grain;
            float3 back = mix(float3(1.0, 0.94, 0.79), float3(0.34, 0.31, 0.28), 0.56 * print.a);
            float shine = 0.29 * exp(-65.0 * (u - 0.42) * (u - 0.42));
            half4 roll = half4(min(float3(1.0), back * shade + shine), 1.0) * half(band);
            return roll + (1.0 - roll.a) * src;
        }
    )");
    return program;
}
} // namespace

void VisualExit::drawPaper(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                           float p, float em, bool vertical, bool reverse) const {
    const bool bleed = kind == VisualExitKind::InkBleed;
    SkRuntimeShaderBuilder shader(bleed ? inkBleed() : paperTear());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                               SkSamplingOptions(SkFilterMode::kLinear));
    const float sign = reverse ? -1.f : 1.f;
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("axis") = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    shader.uniform("extent") = SkV2{(vertical ? ink.height() : ink.width()) / (2.f * em),
                                   (vertical ? ink.width() : ink.height()) / (2.f * em)};
    shader.uniform("em") = em;
    shader.uniform("p") = p;
    shader.uniform("entering") = entering ? 1.f : 0.f;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    // 墨水最远洇到 1.7 倍扩散距离（纤维偏移 0.71 加最长射线 0.99），再留双线性采样的余量。
    // 撕纸只需容纳毛边。
    const float amount = std::clamp(p / .95f, 0.f, 1.f);
    const float spread = (entering ? .075f : .18f) * em * amount * amount * (3.f - 2.f * amount);
    const float pad = bleed ? std::min(.31f * em, 1.7f * spread + 2.f) : .13f * em;
    canvas.drawRect(SkRect::MakeWH(source.width(), source.height()).makeOutset(pad, pad), paint);
}
} // namespace subtitle::skia
