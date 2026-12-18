#include "visual_exit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// 坐标相对歌词墨迹中心，图层因视口、描边或组合特效而改变大小时，波心和镜片轴保持不动。
sk_sp<SkRuntimeEffect> compileOptical(const char* body) {
    SkString code(R"(
        uniform shader content;
        uniform float2 center;
        uniform float2 size;
        uniform float em;
        uniform float p;
    )");
    code.append(body);
    auto program = SkRuntimeEffect::MakeForShader(code);
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}

// 三组不同方向和波长的水波叠加。波面平息时，同时收窄折射采样范围和笔画上的聚光纹。
const sk_sp<SkRuntimeEffect>& settlingWater() {
    static const auto program = compileOptical(R"(
        half4 main(float2 pos) {
            float2 d = (pos - center) / em;
            float t = p * (0.55 + 0.45 * p);
            float a = sin(dot(d, float2(3.8, 6.1)) - 12.0 * t);
            float b = sin(dot(d, float2(-2.6, 13.2)) + 17.0 * t + 0.8 * a);
            float c = sin(dot(d, float2(9.1, 3.4)) - 15.0 * t + b);
            float power = smoothstep(0.0, 1.0, p);
            float2 bend = float2(0.16 * b + 0.07 * c, 0.24 * a + 0.09 * c + 0.05 * b);
            float2 q = pos + em * power * bend;
            float2 spread = em * power * float2(0.033 * b, 0.052 * a);
            half4 ink = content.eval(q) * 0.54 + (content.eval(q - spread) + content.eval(q + spread)) * 0.23;
            float glint = 1.0 - smoothstep(0.0, 0.32, abs(a + 0.58 * b + 0.27 * c));
            ink.rgb = mix(ink.rgb, half3(0.45, 0.92, 1.0) * ink.a, half(power * (0.24 + 0.64 * glint)));
            return ink * half(1.0 - smoothstep(0.43, 1.0, p));
        }
    )");
    return program;
}

// 波峰前方保留原字，波峰附近沿半径拉长笔画，波后只留渐弱的第二道亮纹。
const sk_sp<SkRuntimeEffect>& expandingRing() {
    static const auto program = compileOptical(R"(
        half4 main(float2 pos) {
            float2 d = pos - center;
            float r = length(d);
            float radius = mix(-0.55 * em, 0.5 * length(size) + 0.72 * em, p);
            float x = (r - radius) / em;
            float wave = 1.0 - smoothstep(0.0, 0.55, abs(x));
            float2 normal = d / max(0.5, r);
            float2 offset = normal * (em * wave * (0.19 + 0.22 * sin(4.2 * x)));
            half4 ink = content.eval(pos - offset) * half(smoothstep(-0.36, 0.06, x));
            float line = max(0.016, 0.85 / em);
            float crest = 1.0 - smoothstep(0.0, line * 1.8, abs(x));
            float echo = 1.0 - smoothstep(0.0, line, abs(x + 0.23));
            float glint = 0.75 + 0.25 * sin(3.7 * (normal.x + normal.y) + p * 8.0);
            float2 beyond = max(abs(d) - 0.5 * size, float2(0.0));
            float falloff = 1.0 - smoothstep(0.0, 0.57 * em, length(beyond));
            float shine = (0.72 * crest + 0.34 * echo + 0.23 * wave * wave) * glint * falloff;
            half4 ripple = half4(mix(float3(0.15, 0.63, 0.96), float3(0.88, 1.0, 1.0), crest), 1.0) * half(shine);
            return (ripple + (1.0 - ripple.a) * ink) * half(1.0 - smoothstep(0.91, 1.0, p));
        }
    )");
    return program;
}

// 每片镜子绕自身中轴转动。把屏幕坐标反投影回该片的原始字面，避免在窄边采到相邻镜片。
const sk_sp<SkRuntimeEffect>& mirrors() {
    static const auto program = compileOptical(R"(
        uniform float2 axis;
        uniform float count;
        uniform float reverseOrder;
        uniform float entering;
        half4 main(float2 pos) {
            float2 crossAxis = axis.yx;
            float pitch = dot(size, axis) / count;
            float height = dot(size, crossAxis);
            float along = dot(pos - center, axis);
            float across = dot(pos - center, crossAxis);
            float slot = clamp(floor(along / pitch + 0.5 * count), 0.0, count - 1.0);
            float order = mix(slot, count - 1.0 - slot, reverseOrder) / (count - 1.0);
            float delay = 0.55 * mix(order, 1.0 - order, entering);
            float phase = clamp((p - delay) / 0.45, 0.0, 1.0);
            if (phase <= 0.0) return content.eval(pos);
            if (phase >= 1.0) return half4(0.0);
            float pivot = (slot + 0.5 - 0.5 * count) * pitch;
            float angle = 1.5707963 * smoothstep(0.0, 0.88, phase);
            float s = sin(angle);
            float width = 0.5 * pitch * max(0.0, cos(angle));
            float x = (along - pivot) / max(0.01, width);
            float tilt = 0.19 * s;
            float u = clamp(x, -1.0, 1.0);
            float src = (u + tilt) / (1.0 + tilt * u);
            float y = across * (1.0 - tilt * src);
            float2 q = center + axis * (pivot + 0.5 * pitch * (src + x - u)) + crossAxis * y;
            // 首尾外侧允许描边和阴影超出镜片。镜片即将拼平时，按实际缝宽限制抗锯齿衰减。
            bool outer = (slot == 0.0 && x < 0.0) || (slot == count - 1.0 && x > 0.0);
            float gap = min(1.0, 0.5 * pitch - width);
            float coverage = 1.0 - clamp(abs(along - pivot) - width + 0.5, 0.0, gap);
            float mask = outer ? 1.0 : coverage;
            half4 ink = content.eval(q) * half(mask * smoothstep(0.0, 0.95, width));
            ink.rgb *= half3(1.0) - half3(0.51, 0.36, 0.23) * half(s);
            // 斜向高光掠过镜面，转到侧面时只剩一线反射。
            float strip = abs(src + 0.64 * y / height - mix(-1.65, 1.65, phase / 0.82));
            float gloss = 1.0 - smoothstep(0.04, 0.52, strip);
            float rect = coverage * (1.0 - smoothstep(0.46, 0.51, abs(y) / height));
            float flash = (0.07 + 0.64 * gloss) * s * rect;
            float edge = 1.0 - smoothstep(0.0, max(1.25, em * 0.032), abs(along - pivot));
            edge *= 1.0 - smoothstep(0.43, 0.56, abs(across) / height);
            float shine = max(flash, edge * smoothstep(0.65, 0.86, phase)) * (1.0 - smoothstep(0.89, 1.0, phase));
            half4 reflection = half4(0.80, 0.94, 1.0, 1.0) * half(shine);
            return reflection + (1.0 - reflection.a) * ink;
        }
    )");
    return program;
}
} // namespace

void VisualExit::drawOptical(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                             float progress, float em, bool vertical, bool reverse) const {
    const bool mirror = kind == VisualExitKind::MirrorFlip;
    SkRuntimeShaderBuilder shader(mirror ? mirrors() : entering ? settlingWater() : expandingRing());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("size") = SkV2{ink.width(), ink.height()};
    shader.uniform("p") = progress;
    shader.uniform("em") = em;
    SkRect bounds = SkRect::MakeWH(float(source.width()), float(source.height()));
    if (mirror) {
        const float length = vertical ? ink.height() : ink.width();
        shader.uniform("axis") = vertical ? SkV2{0.f, 1.f} : SkV2{1.f, 0.f};
        shader.uniform("count") = std::clamp(std::round(length / (.72f * em)), 4.f, 24.f);
        shader.uniform("reverseOrder") = reverse ? 1.f : 0.f;
        shader.uniform("entering") = entering ? 1.f : 0.f;
        const float pad = .25f * (vertical ? bounds.width() : bounds.height());
        bounds.outset(vertical ? pad : 0.f, vertical ? 0.f : pad);
    } else {
        bounds.outset(.58f * em, .58f * em);
    }
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawRect(bounds, paint);
}
} // namespace subtitle::skia
