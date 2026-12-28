#include "visual_exit.h"
#include "lyric_atmosphere.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkShader.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// p 是偏离正常字面的程度。书写轴坐标以字高为单位，截图外边距不参与光源位置计算。
sk_sp<SkRuntimeEffect> compileLight(const char* body) {
    SkString code(R"(
        uniform shader content;
        uniform float2 center;
        uniform float2 size;
        uniform float2 axis;
        uniform float em;
        uniform float p;
        uniform float entering;
        float2 local(float2 v) { return float2(dot(v, axis), dot(v, abs(axis.yx))) / em; }
        float2 extent() { return abs(local(size)) * 0.5; }
        // 与镜面翻转的侧边反光相同，沿字面高度的 43% 到 56% 自然收光。
        float edgeFade(float2 q, float2 h) {
            float across = 1.0 - smoothstep(0.43, 0.56, abs(q.y) / (2.0 * h.y));
            return across * (1.0 - smoothstep(0.0, 0.20, abs(q.x) - h.x));
        }
        float bell(float x) { return exp(-x * x); }
        half4 light(float3 color, float a) { return half4(color, 1.0) * half(clamp(a, 0.0, 1.0)); }
        half4 over(half4 a, half4 b) { return a + (1.0 - a.a) * b; }
        float hash(float2 cell) {
            float n = mod(dot(mod(cell, 97.0), float2(37.0, 73.0)), 251.0);
            return mod(n * n * 13.0 + 17.0 * n + 29.0, 251.0) / 251.0;
        }
        // 仅在分格边界附近插值，避免 CPU 和 GPU 的舍入差异让整条光轨跳到另一档。
        float noiseAt(float2 q) {
            float2 cell = floor(q);
            float2 f = smoothstep(float2(0.44), float2(0.56), fract(q));
            float a = mix(hash(cell), hash(cell + float2(1.0, 0.0)), f.x);
            float b = mix(hash(cell + float2(0.0, 1.0)), hash(cell + 1.0), f.x);
            return mix(a, b, f.y);
        }
    )");
    code.append(body);
    auto result = SkRuntimeEffect::MakeForShader(code);
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

// 从笔画上选取固定的高光采样点，散焦时将它们扩成有柔和边缘的弥散圆。
const sk_sp<SkRuntimeEffect>& bokeh() {
    static const auto program = compileLight(R"(
        half4 main(float2 pos) {
            float2 q = (pos - center) / (0.39 * em);
            float2 base = floor(q);
            half4 sum = half4(0.0);
            for (int i = 0; i < 9; ++i) {
                float2 cell = base + float2(mod(float(i), 3.0), floor(float(i) / 3.0)) - 1.0;
                // 光斑中心落在格子的 [0.17, 0.83] 之内，半径不超过 1.08 × 1.06 × p 格。
                // 照不到当前像素的格子不必再算哈希和取样。
                // Raster 只在循环入口跳过整组像素，故以单次循环包住。
                float2 gap = max(abs(q - cell - 0.5) - 0.33, float2(0.0));
                if (length(gap) < 1.15 * p) {
                    for (int once = 0; once < 1; ++once) {
                        float seed = hash(cell);
                        float2 pt = cell + 0.17 + 0.66 * float2(seed, hash(cell + 33.0));
                        float d = length(q - pt) / ((0.5 + 0.56 * seed) * p);
                        float spot = 1.0 - smoothstep(0.68, 1.08, d);
                        if (spot > 0.0) {
                            for (int lit = 0; lit < 1; ++lit) {
                                half4 src = content.eval(center + pt * (0.39 * em));
                                float3 hue = mix(float3(0.48, 0.82, 1.0), float3(1.0, 0.84, 0.52), seed);
                                half4 disk = half4(mix(src.rgb, half3(hue) * src.a, 0.42), src.a);
                                sum = over(disk * half(spot * (0.44 + 0.26 * bell((d - 0.8) * 9.0))), sum);
                            }
                        }
                    }
                }
            }
            return sum * half(smoothstep(0.16, 0.74, p));
        }
    )");
    return program;
}

// 入场的光笔沿起伏的轨迹扫过笔画；退场把刚扫过的字沿书写方向拖成长曝光光轨。
const sk_sp<SkRuntimeEffect>& exposure() {
    static const auto program = compileLight(R"(
        float path(float x) { return 0.21 * sin(7.2 * x) + 0.09 * sin(13.0 * x); }
        half4 main(float2 pos) {
            float2 q = local(pos - center);
            float2 h = extent();
            float t = mix(p, 1.0 - p, entering);
            float front = mix(-h.x - 0.45, h.x + 0.65, t);
            float age = front - q.x;
            float gate = smoothstep(0.0, 0.08, p) * (1.0 - smoothstep(0.82, 1.0, p));
            half4 src = content.eval(pos);
            if (entering > 0.5) {
                float y = path(q.x);
                float written = smoothstep(-0.12, 0.18, age - 0.18 * abs(q.y - y));
                float heat = exp(-1.6 * max(0.0, age)) * gate;
                src.rgb = mix(src.rgb, half3(1.0, 0.94, 0.67) * src.a, half(heat));
                float trail = smoothstep(-0.04, 0.06, age) * exp(-1.1 * max(0.0, age)) * gate;
                float pen = length(q - float2(front, path(front)));
                float spark = bell(pen * 15.0) + 0.64 * bell(pen * 4.5);
                float line = bell((q.y - y) * 33.0) + 0.48 * bell((q.y - y) * 9.0);
                half4 glow = light(float3(1.0, 0.48, 0.10), line * trail + spark * gate);
                return over(light(float3(1.0, 1.0, 0.91), spark * gate),
                            over(glow, src * half(written)));
            }
            float seed = noiseAt(float2(q.y * 39.0, 7.0));
            float flight = (0.58 + 1.23 * seed) * smoothstep(0.0, 0.70, p);
            float ahead = 1.0 - smoothstep(-0.12, 0.19, age + 0.12 * seed);
            float decay = 1.0 - smoothstep(0.1, 0.9 + 2.1 * seed, age);
            float reach = smoothstep(-0.34, 0.18, age + flight * 0.42);
            // 光轨前方和熄灭后的像素权重为零，用不到采样。Raster 遇到整组像素都如此时跳过循环。
            float streak = 0.0;
            if (min(gate, min(decay, reach)) > 0.0) {
                for (int i = 0; i < 12; ++i) {
                    float k = (float(i) + 1.0) / 12.0;
                    float shift = flight * k;
                    float swept = smoothstep(-0.15, 0.12, age + shift);
                    streak += float(content.eval(pos - axis * (em * shift)).a) * swept * k;
                }
            }
            float energy = streak * gate * decay * (0.045 + 0.38 * seed * seed) * reach;
            half4 trails = light(mix(float3(1.0, 0.38, 0.07), float3(1.0, 0.98, 0.72),
                                     min(1.0, energy * 0.68)), energy);
            return over(trails, src * half(ahead * (1.0 - smoothstep(0.92, 1.0, p))));
        }
    )");
    return program;
}

// 沿光心到笔画的射线累积透光量。近处的发光轮廓和远处的放射光束共用原始透明度。
const sk_sp<SkRuntimeEffect>& backlight() {
    static const auto program = compileLight(R"(
        half4 main(float2 pos) {
            half4 src = content.eval(pos);
            float strength = smoothstep(0.0, 0.78, p);
            float2 d = pos - center;
            float2 ray = d * min(float2(0.68), 1.26 * em / max(size, float2(1.0))) * strength;
            float2 outside = max(abs(d) - size * 0.5, float2(0.0)) / em;
            float falloff = 1.0 - smoothstep(0.28, 1.18, length(outside));
            // 第 14 个采样权重为零，光束衰减到零的外围也用不到采样，二者都不取。
            float rays = 0.0;
            if (min(strength, falloff) > 0.0) {
                for (int i = 1; i < 14; ++i) {
                    float f = float(i) / 14.0;
                    rays += float(content.eval(pos - ray * f).a) * (1.0 - f);
                }
            }
            float energy = rays * 0.33 * strength * falloff;
            float3 hue = mix(float3(1.0, 0.56, 0.18), float3(1.0, 0.99, 0.87), min(1.0, energy));
            src.rgb = mix(src.rgb, half3(src.a), half(smoothstep(0.12, 0.68, p)));
            return over(light(hue, energy), src);
        }
    )");
    return program;
}

// 七份错开的字面分别透过不同色带，重合时恢复工程原色。
const sk_sp<SkRuntimeEffect>& dispersion() {
    static const auto program = compileLight(R"(
        half4 main(float2 pos) {
            float2 stepUV = (axis * 0.23 + abs(axis.yx) * 0.14) * (em * p * p);
            float a = content.eval(pos - stepUV * 3.0).a;
            float b = content.eval(pos - stepUV * 2.0).a;
            float c = content.eval(pos - stepUV).a;
            half4 src = content.eval(pos);
            float d = src.a;
            float e = content.eval(pos + stepUV).a;
            float f = content.eval(pos + stepUV * 2.0).a;
            float g = content.eval(pos + stepUV * 3.0).a;
            float3 rgb = a * float3(1.0, 0.04, 0.03) + b * float3(1.0, 0.39, 0.0)
                       + c * float3(1.0, 0.92, 0.0) + d * float3(0.06, 1.0, 0.24)
                       + e * float3(0.0, 0.86, 1.0) + f * float3(0.14, 0.22, 1.0)
                       + g * float3(0.73, 0.07, 1.0);
            float alpha = max(max(max(a, b), max(c, d)), max(max(e, f), g));
            float gain = alpha / max(0.001, max(rgb.r, max(rgb.g, rgb.b)));
            return mix(src, half4(rgb * gain, alpha), half(smoothstep(0.04, 0.46, p)));
        }
    )");
    return program;
}

// 胶片的跳帧和漏光都按动画时间取样。退场从边缘不同位置燃起，灼斑内部先变透明。
const sk_sp<SkRuntimeEffect>& film() {
    static const auto program = compileLight(R"(
        half4 main(float2 pos) {
            float2 q = local(pos - center);
            float2 h = extent();
            float tick = floor(p * 21.0);
            float2 jitter = float2(hash(float2(tick, 4.0)), hash(float2(8.0, tick))) - 0.5;
            float2 shift = jitter * em * p * float2(0.064, 0.14) * entering;
            half4 src = content.eval(pos + shift);
            float grain = noiseAt(q * 66.0 + tick) - 0.5;
            float noise = 0.046 * sin(q.x * 12.0 + sin(q.y * 8.0)) + 0.023 * cos(q.y * 24.0 + q.x * 17.0);
            float heat;
            if (entering > 0.5) {
                float leak = q.x - mix(h.x + 0.68, -h.x, p) + 0.46 * q.y + noise;
                heat = bell(leak / (0.62 + h.x * 0.23)) + 0.46 * bell((leak + 0.62) * 5.0);
                heat += 0.44 * bell((q.x + h.x) * 2.1) + 0.18 * hash(float2(tick, 2.0));
                heat *= smoothstep(0.0, 0.48, p);
            } else {
                float pitch = 2.0 * h.x / max(1.0, floor(h.x * 1.45));
                float cell = floor((q.x + h.x) / pitch);
                float dist = 10.0;
                for (int i = -1; i <= 1; ++i) {
                    float id = cell + float(i);
                    float seed = hash(float2(id, 9.0));
                    float2 point = float2((id + 0.28 + 0.44 * seed) * pitch - h.x,
                                         (mod(id, 2.0) * 2.0 - 1.0) * h.y * (0.56 + 0.47 * seed));
                    float radius = mix(-0.22 - 0.68 * seed, length(float2(pitch, 2.0 * h.y)), p * p);
                    dist = min(dist, length(q - point) - radius);
                }
                dist += noise + grain * 0.035;
                src *= half(smoothstep(-0.09, 0.02, dist));
                heat = bell(dist * 4.4) + 0.66 * bell(dist * 17.0);
                heat *= smoothstep(0.0, 0.20, p);
            }
            src.rgb = mix(src.rgb, half3(1.0, 0.78, 0.32) * src.a, half(min(1.0, heat)));
            float3 fire = mix(float3(1.0, 0.13, 0.025), float3(1.0, 0.97, 0.68), smoothstep(0.24, 1.12, heat));
            half4 leak = light(fire, heat * (0.84 + 0.16 * grain) * edgeFade(q, h));
            return over(leak, src) * half(1.0 - smoothstep(0.76, 1.0, p));
        }
    )");
    return program;
}

// 弧形遮罩扫过字面，暗面保持透明。日冕和菱形星芒沿同一条圆弧移动。
const sk_sp<SkRuntimeEffect>& eclipse() {
    static const auto program = compileLight(R"(
        half4 main(float2 pos) {
            float2 q = local(pos - center);
            float2 h = extent();
            float radius = 1.65 * h.y + 0.38;
            float travel = mix(-h.x - 0.12, h.x + 0.06 * h.y, min(1.0, p / 0.90));
            float x = mix(q.x, -q.x, entering);
            float arc = travel - radius + sqrt(max(0.0, radius * radius - q.y * q.y));
            float d = x - arc;
            float gate = smoothstep(0.0, 0.12, p) * (1.0 - smoothstep(0.91, 1.0, p)) * edgeFade(q, h);
            float mask = mix(1.0, smoothstep(-0.025, 0.025, d), smoothstep(0.0, 0.08, p));
            half4 ink = content.eval(pos) * half(mask * (1.0 - smoothstep(0.81, 0.93, p)));
            float rim = bell(d * 48.0) + 0.46 * bell(d * 9.0);
            float y = q.y - 0.53 * h.y * sin(4.2 * p - 1.7);
            float2 star = float2(d, y);
            float sparkle = bell(length(star) * 11.0) + 0.52 * bell(length(star) * 3.6);
            sparkle += bell(y * 86.0) * bell(d * 2.5) + bell(d * 65.0) * bell(y * 4.2);
            float diamond = sparkle * (0.43 + 1.24 * smoothstep(0.58, 0.90, p));
            half4 corona = light(float3(0.35, 0.62, 1.0), (rim + diamond) * gate);
            return over(light(float3(1.0, 0.99, 0.90), (rim * 0.72 + diamond) * gate), over(corona, ink));
        }
    )");
    return program;
}

float smooth(float a, float b, float x) {
    const float t = std::clamp((x - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

// 退场光轨只沿书写方向向前拖出，最远为 flight 个字高；前沿后方 3 个字高以外已完全熄灭。
// 与着色器的 decay、reach 取同一阈值，区域外的像素原本就输出全透明。
SkRect exposureTrailBounds(const SkRect& frame, const SkRect& ink, SkV2 axis, float em, float p) {
    const bool vertical = axis.y != 0.f;
    const float sign = vertical ? axis.y : axis.x;
    const float center = vertical ? ink.centerY() : ink.centerX();
    const auto along = [&](float coordinate) { return sign * (coordinate - center) / em; };
    const float a0 = std::min(along(vertical ? frame.top() : frame.left()),
                              along(vertical ? frame.bottom() : frame.right()));
    const float a1 = std::max(along(vertical ? frame.top() : frame.left()),
                              along(vertical ? frame.bottom() : frame.right()));
    const float half = .5f * (vertical ? ink.height() : ink.width()) / em;
    const float front = std::lerp(-half - .45f, half + .65f, p);
    const float flight = 1.81f * smooth(0.f, .70f, p);
    const float back = std::max(a0, front - 3.f);
    const float ahead = std::max(a1, std::min(a1 + flight, front + .34f + .42f * flight));
    if (back >= ahead) return SkRect::MakeEmpty();
    const float lo = center + sign * back * em, hi = center + sign * ahead * em;
    auto bounds = frame;
    if (vertical) { bounds.fTop = std::min(lo, hi); bounds.fBottom = std::max(lo, hi); }
    else { bounds.fLeft = std::min(lo, hi); bounds.fRight = std::max(lo, hi); }
    return bounds.makeOutset(2.f, 2.f);
}
} // namespace

void VisualExit::drawLight(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                           float p, float em, bool vertical, bool reverse) const {
    SkAutoCanvasRestore restore(&canvas, true);
    const float sign = reverse ? -1.f : 1.f;
    const SkV2 axis = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    const SkRect frame = SkRect::MakeWH(float(source.width()), float(source.height()));
    const auto draw = [&](const sk_sp<SkRuntimeEffect>& effect, float pad, float opacity, float sigma = 0.f,
                          const SkRect* bounds = nullptr) {
        if (bounds && bounds->isEmpty()) return;
        SkRuntimeShaderBuilder shader(effect);
        shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                   SkSamplingOptions(SkFilterMode::kLinear));
        shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
        shader.uniform("size") = SkV2{ink.width(), ink.height()};
        shader.uniform("axis") = axis;
        shader.uniform("em") = em;
        shader.uniform("p") = p;
        shader.uniform("entering") = entering ? 1.f : 0.f;
        SkPaint paint;
        paint.setShader(shader.makeShader());
        paint.setAlphaf(opacity);
        if (sigma > .25f) paint.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
        canvas.drawRect(bounds ? *bounds : frame.makeOutset(pad, pad), paint);
    };
    const auto blur = [&](float sigma, float opacity) {
        SkPaint paint;
        paint.setAlphaf(opacity);
        if (sigma > .25f) paint.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
        canvas.drawImage(&source, 0.f, 0.f, SkSamplingOptions(SkFilterMode::kLinear), &paint);
    };
    const auto fade = [p](float start) {
        float t = std::clamp((1.f - p) / (1.f - start), 0.f, 1.f);
        return t * t * (3.f - 2.f * t);
    };
    switch (kind) {
    case VisualExitKind::LensFocus: {
        const float zoom = 1.f + .042f * p - .014f * std::sin(p * 4.8f);
        canvas.translate(ink.centerX() * (1.f - zoom), ink.centerY() * (1.f - zoom));
        canvas.scale(zoom, zoom);
        blur(em * .31f * p * p, fade(.51f));
        if (p > .16f) draw(bokeh(), .46f * em, fade(.70f));
        break;
    }
    case VisualExitKind::LongExposure:
        if (entering) {
            draw(exposure(), .72f * em, 1.f);
        } else {
            const auto trail = exposureTrailBounds(frame, ink, axis, em, p);
            draw(exposure(), 0.f, 1.f, 0.f, &trail);
        }
        break;
    case VisualExitKind::Backlight:
        blur(.28f * em, p * fade(.82f));
        {
            // 光束从像素朝光心回溯，最远退回当前距离的 q 倍。原图以外的像素要退回原图才有光，
            // 故每一边只需外扩 (e·q + 1) / (1 − q)，e 为光心到该边的距离，再留双线性采样的余量。
            const float strength = smooth(0.f, .78f, p);
            const auto reach = [&](float e, float extent) {
                const float q = std::min(.68f, 1.26f * em / std::max(extent, 1.f)) * strength * 13.f / 14.f;
                return std::min(1.2f * em, (std::max(e, 0.f) * q + 1.f) / (1.f - q) + 2.f);
            };
            const SkRect rays = SkRect::MakeLTRB(frame.left() - reach(ink.centerX() - frame.left(), ink.width()),
                                                 frame.top() - reach(ink.centerY() - frame.top(), ink.height()),
                                                 frame.right() + reach(frame.right() - ink.centerX(), ink.width()),
                                                 frame.bottom() + reach(frame.bottom() - ink.centerY(), ink.height()));
            draw(backlight(), 0.f, fade(.74f), .16f * em * std::pow(p, 4.f), &rays);
        }
        break;
    case VisualExitKind::PrismDispersion: draw(dispersion(), .74f * em, fade(.65f), .052f * em * p * p); break;
    case VisualExitKind::FilmBurn: draw(film(), .2f * em, 1.f); break;
    case VisualExitKind::Eclipse: draw(eclipse(), .2f * em, 1.f); break;
    case VisualExitKind::Komorebi: {
        static const auto program = compileLight(atmosphere::leaves);
        draw(program, .63f * em, 1.f);
        break;
    }
    case VisualExitKind::TrainWindows: {
        static const auto program = compileLight(atmosphere::train);
        draw(program, 1.22f * em, fade(.91f));
        break;
    }
    case VisualExitKind::Moonbeam: {
        static const auto program = compileLight(atmosphere::moon);
        draw(program, 1.34f * em, fade(.92f), .066f * em * smooth(.50f, .95f, p));
        break;
    }
    case VisualExitKind::SumiFlow: {
        static const auto program = compileLight(atmosphere::ink);
        draw(program, 1.83f * em, 1.f, .012f * em * p);
        break;
    }
    case VisualExitKind::TapeWarp: {
        static const auto program = compileLight(atmosphere::tape);
        draw(program, .95f * em, fade(.86f), .028f * em * smooth(.49f, .94f, p));
        break;
    }
    default: break;
    }
}

// 同一回路的字位合成一条路径。光晕来自通电笔画的透明度，不会照亮截图的空白边缘。
void VisualExit::drawNeon(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                          float p, float em, bool vertical, bool reverse, std::span<const SkRect> cells) const {
    const auto ramp = [](float x, float a, float b) {
        const float t = std::clamp((x - a) / (b - a), 0.f, 1.f);
        return t * t * (3.f - 2.f * t);
    };
    const float live = ramp(p, 0.f, .21f);
    if (live <= 0.f) {
        canvas.drawImage(&source, 0.f, 0.f);
        return;
    }
    const float time = entering ? 1.f - p : p;
    const float full = vertical ? source.height() : source.width();
    const bool rtl = !vertical && reverse;
    std::array<SkPathBuilder, 4> circuits;
    float start = rtl ? full : 0.f;
    const auto count = std::max<std::size_t>(1, cells.size());
    for (std::size_t i = 0; i < count; ++i) {
        float end = rtl ? 0.f : full;
        if (i + 1 < count) {
            const auto& a = cells[i];
            const auto& b = cells[i + 1];
            if (vertical) end = ink.top() + .5f * (a.bottom() + b.top());
            else end = ink.left() + .5f * (rtl ? a.left() + b.right() : a.right() + b.left());
            end = rtl ? std::clamp(end, 0.f, start) : std::clamp(end, start, full);
        }
        auto rect = SkRect::MakeWH(source.width(), source.height());
        if (vertical) { rect.fTop = start; rect.fBottom = end; }
        else { rect.fLeft = std::min(start, end); rect.fRight = std::max(start, end); }
        circuits[i % circuits.size()].addRect(rect);
        start = end;
    }
    const auto shader = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions());
    for (unsigned i = 0; i < circuits.size(); ++i) {
        if (circuits[i].isEmpty()) continue;
        const float delay = .043f * float((i * 3) % 4);
        const auto pulse = [&](float a, float b) {
            return ramp(time, a, a + .04f) * (1.f - ramp(time, b - .04f, b));
        };
        float power;
        if (entering) {
            power = std::max({pulse(.025f + delay, .15f + delay), pulse(.24f + delay, .37f + delay),
                              ramp(time, .46f + delay, .55f + delay)});
        } else {
            // 一部分字先断电，剩下两路短暂复亮两次。单字也走复亮回路。
            power = 1.f - ramp(time, .07f + delay, .24f + delay);
            if (i % 2 == 0) power = std::max({power, pulse(.38f, .56f), pulse(.66f, .83f)});
        }
        const float residual = .075f * ramp(1.f - p, 0.f, .18f) *
                               (!entering && i % 2 ? 1.f - ramp(p, .23f, .38f) : 1.f);
        const float opacity = std::max(residual, power);
        const SkColor hue = i < 2 ? 0xff29ddff : 0xffff4da6;
        const auto path = circuits[i].detach();
        SkPaint paint;
        paint.setShader(shader);
        if (power > 0.f) {
            paint.setColorFilter(SkColorFilters::Blend(hue, SkBlendMode::kSrcIn));
            paint.setAlphaf(live * power);
            paint.setImageFilter(SkImageFilters::Blur(.072f * em, .072f * em, SkTileMode::kDecal, nullptr));
            canvas.drawPath(path, paint);
            paint.setImageFilter(nullptr);
        }
        paint.setColorFilter(SkColorFilters::Blend(SkColorSetA(hue, unsigned(115.f * live)), SkBlendMode::kSrcATop));
        paint.setAlphaf(opacity);
        canvas.drawPath(path, paint);
    }
}
} // namespace subtitle::skia
