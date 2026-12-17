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
// p 始终表示从完整歌词到断讯的进度。采样坐标相对行框，跳转、并行导出无需保存上一帧。
sk_sp<SkRuntimeEffect> compileSignal(const char* body) {
    SkString code(R"(
        uniform shader content;
        uniform float2 origin;
        uniform float2 size;
        uniform float em;
        uniform float p;
    )");
    code.append(body);
    auto program = SkRuntimeEffect::MakeForShader(code);
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}

// 分段锁定横向错位，三次干扰间短暂恢复同步。整行共享同一组撕裂带。
const sk_sp<SkRuntimeEffect>& glitch() {
    static const auto program = compileSignal(R"(
        float bandHash(float row, float tick) {
            float n = mod(row * 37.0 + tick * 73.0, 251.0);
            return mod(n * n * 13.0 + n * 97.0, 251.0) / 251.0;
        }
        half4 main(float2 pos) {
            float row = floor((pos.y - origin.y) / max(2.0, min(size.y * 0.11, em * 0.085)));
            float tick = floor(p * 15.0);
            float burst = smoothstep(0.08, 0.33, fract(p * 3.0)) *
                          (1.0 - smoothstep(0.74, 1.0, fract(p * 3.0)));
            float power = p * 0.42 + smoothstep(0.0, 0.22, p) * burst * (0.28 + 0.38 * p);
            float r = bandHash(row, tick);
            float shift = (r - 0.5) * (abs(r - 0.5) > 0.24 ? 0.98 : 0.18);
            float2 q = pos + float2(shift * power * em, 0.0);
            float2 split = float2((0.055 + 0.09 * bandHash(row, tick + 5.0)) * power * em, 0.0);
            half4 red = content.eval(q + split);
            half4 green = content.eval(q);
            half4 blue = content.eval(q - split);
            half alpha = max(red.a, max(green.a, blue.a));
            float loss = smoothstep(0.66, 0.97, p);
            float signal = step(0.64 * loss, bandHash(row, tick + 9.0));
            return half4(red.r, green.g, blue.b, alpha) * half(signal);
        }
    )");
    return program;
}

// 模拟磁带失去垂直同步，移动的磁头干扰带叠加连续波纹、色度滞后与隔行条纹。
const sk_sp<SkRuntimeEffect>& vhs() {
    static const auto program = compileSignal(R"(
        half4 main(float2 pos) {
            float y = (pos.y - origin.y) / em;
            float head = (pos.y - origin.y) / size.y - (1.15 - 1.45 * p);
            float tracking = 1.0 - smoothstep(0.0, 0.16, abs(head));
            float wave = 0.085 * sin(12.0 * y + 23.0 * p) + 0.028 * sin(43.0 * y - 31.0 * p);
            float roll = min(size.y, 1.5 * em) * p * p;
            float2 q = pos + float2(em * p * (wave + 0.35 * tracking), roll);
            float2 lag = float2(em * p * (0.07 + 0.06 * tracking), 0.0);
            half4 red = content.eval(q - lag);
            half4 mid = content.eval(q);
            half4 blue = content.eval(q + lag);
            half alpha = max(mid.a, max(red.a, blue.a));
            half3 rgb = mix(mid.rgb, half3(red.r, mid.g, blue.b), 0.72);
            float scan = 0.5 + 0.5 * cos((pos.y - origin.y) * 6.283185 / max(2.5, em * 0.045));
            rgb = mix(rgb, half3(alpha), half(tracking * p * 0.44));
            rgb *= half(1.0 - 0.35 * p * scan);
            float edge = smoothstep(-0.15, 0.04, y);
            float mask = mix(1.0, edge, smoothstep(0.0, 0.42, p));
            return half4(rgb, alpha) * half(mask * (1.0 - smoothstep(0.77, 1.0, p)));
        }
    )");
    return program;
}

// 扫描前沿下方保留投影。两层偏移的字形轮廓形成纵深，光束离开行框后恢复原色。
const sk_sp<SkRuntimeEffect>& hologram() {
    static const auto program = compileSignal(R"(
        half4 main(float2 pos) {
            float2 local = pos - origin;
            float projection = smoothstep(0.0, 0.22, p);
            float t = clamp((p - 0.22) / 0.78, 0.0, 1.0);
            float front = mix(-0.12 * em, size.y + 0.12 * em, t);
            float dy = local.y - front;
            float scan = 0.5 + 0.5 * cos(local.y * 6.283185 / max(2.5, em * 0.05) - 18.0 * p);
            half4 src = content.eval(pos);
            float2 depth = float2(0.028, -0.035) * em;
            half echo = max(content.eval(pos - depth).a, content.eval(pos - 2.0 * depth).a * 0.55);
            half4 back = half4(0.04, 0.36, 1.0, 1.0) * (echo * 0.52);
            half4 face = half4(0.25, 0.92, 1.0, 1.0) * src.a * half(0.48 + 0.36 * scan);
            half4 projected = face + (1.0 - face.a) * back;
            half4 text = mix(src, projected, half(projection));
            text *= half(mix(1.0, smoothstep(-0.02 * em, 0.02 * em, dy), projection));

            float dx = max(abs(local.x - 0.5 * size.x) - 0.5 * size.x, 0.0);
            float dist = length(float2(dx * 0.5, dy)) / max(0.9, 0.014 * em);
            float core = 1.0 - smoothstep(0.35, 1.4, dist);
            float glow = exp(-0.30 * dist);
            float strength = smoothstep(0.0, 0.08, t) * (1.0 - smoothstep(0.92, 1.0, t));
            half4 beam = mix(half4(0.02, 0.68, 1.0, 1.0) * half(0.78 * glow),
                             half4(0.90, 1.0, 1.0, 1.0), half(core)) * half(strength);
            return beam + (1.0 - beam.a) * text;
        }
    )");
    return program;
}
} // namespace

void VisualExit::drawSignal(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                            float progress, float em) const {
    if (kind == VisualExitKind::Glitch && progress >= .97f) return;
    SkRuntimeShaderBuilder shader(kind == VisualExitKind::Glitch ? glitch()
                                  : kind == VisualExitKind::Vhs ? vhs() : hologram());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("origin") = SkV2{ink.left(), ink.top()};
    shader.uniform("size") = SkV2{ink.width(), ink.height()};
    shader.uniform("em") = em;
    shader.uniform("p") = progress;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    if (kind == VisualExitKind::Hologram && !entering) {
        // 仅关机前闪烁两次，随实际可用时间窗压缩。
        const float distance = std::min(std::abs(progress - .05f), std::abs(progress - .15f));
        paint.setAlphaf(1.f - .76f * std::max(0.f, 1.f - distance / .04f));
    }
    // 撕裂和色边会超出原截图；向上卷动的字幕只保留行框内及上沿的柔边。
    const float pad = std::max(12.f, .75f * em);
    canvas.drawRect(SkRect::MakeWH(source.width(), source.height()).makeOutset(pad, pad), paint);
}
} // namespace subtitle::skia
