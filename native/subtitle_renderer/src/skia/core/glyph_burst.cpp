#include "visual_exit.h"
#include "resolved_scene.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;
constexpr float sweep = .21f;
constexpr float tau = 6.2831853f;

float ease(float a, float b, float x) {
    const float t = std::clamp((x - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

// 笔画的剥离纹理和粒子的起飞共用从行中向两端传播的时钟。
void liftInk(SkCanvas& canvas, sk_sp<SkShader> content, const SkRect& bounds, SkV2 center,
             SkV2 axis, float p, float em, bool petals, float flash) {
    if (p >= sweep + .23f) return;
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        uniform float2 center, axis;
        uniform float p, em, sweep, flash;
        uniform int petals;
        half4 main(float2 pos) {
            float2 d = pos - center;
            float age = p - min(sweep, abs(dot(d, axis)));
            float2 q = d / em;
            float curl = sin(dot(q, float2(7.0, 4.0)));
            float lift;
            float2 gust;
            half3 light;
            if (petals != 0) {
                float2 flow = sin(q.yx * float2(9.0, -11.0) + curl);
                float folds = cos(q.x * 16.0 + flow.x) * sin(q.y * 20.0 + flow.y);
                lift = smoothstep(0.064, 0.168, age + 0.038 * folds + 0.011 * curl);
                gust = flow + float2(0.35, -0.65);
                light = half3(1.0, 0.53, 0.70);
            } else {
                float vane = sin(dot(q, float2(-12.0, 19.0)) + 2.4 * curl);
                float barb = sin(dot(q, float2(-43.0, 91.0)) + 4.0 * vane);
                lift = smoothstep(0.063, 0.175, age + 0.033 * vane + 0.018 * barb);
                gust = float2(clamp(q.x, -1.0, 1.0) + curl, vane - 0.55);
                light = half3(0.93, 0.97, 1.0);
            }
            half4 ink = content.eval(pos - em * 0.085 * gust * lift * lift);
            ink.rgb = mix(ink.rgb, half3(ink.a), half(0.91 * flash));
            ink.rgb = mix(ink.rgb, light * ink.a, half(0.88 * lift));
            return ink * half(1.0 - lift);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    SkRuntimeShaderBuilder shader(program.effect);
    shader.child("content") = std::move(content);
    shader.uniform("center") = center;
    shader.uniform("axis") = axis;
    shader.uniform("p") = p;
    shader.uniform("em") = em;
    shader.uniform("sweep") = sweep;
    shader.uniform("petals") = int(petals);
    shader.uniform("flash") = flash;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawRect(bounds.makeOutset(.18f * em, .18f * em), paint);
}

// 整数纹理坐标锁定原笔画颜色和透明度，小数部分沿羽轴和羽片展开。负横坐标标记短绒。
// 羽轴两侧宽窄、受光不同；从边缘斜切几道缺口，保留中间完整的白色羽轴。
const sk_sp<SkRuntimeEffect>& featherShader() {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        float split(float t, float r, float at, float depth, float width) {
            return smoothstep(depth, depth + 0.36, r) * (1.0 - smoothstep(0.0, width, abs(t - at)));
        }
        half4 main(float2 tex) {
            float2 uv = abs(tex);
            half4 ink = content.eval(floor(uv) + 0.5);
            float2 q = (fract(uv) - 0.5) * 1.25;
            // 缩到数个像素的绒羽只保留柔软的梭形，避免亚像素羽枝在翻滚时明灭。
            if (tex.x < 0.0) {
                float down = 1.0 - smoothstep(0.0, 0.24, dot(q, q));
                half3 color = mix(ink.rgb, half3(0.89, 0.95, 1.0) * ink.a, 0.72);
                return half4(color, ink.a) * half(down);
            }
            float x = q.x + 0.5;
            float y = q.y;
            float side = smoothstep(-0.02, 0.02, y);
            float s = clamp((x - 0.15) / 0.85, 0.0, 1.0);
            float width = (0.41 + 0.17 * side) * sqrt(max(0.0, 4.0 * s * (1.0 - s))) * (1.0 - 0.53 * s);
            float r = abs(y) / max(width, 0.01);
            float along = x - abs(y) * (0.48 - 0.23 * x) + 0.059 * side;
            float gaps = split(along, r, 0.225, 0.26, 0.033) + split(along, r, 0.32, 0.47, 0.019)
                       + split(along, r, 0.49, 0.18, 0.028) + split(along, r, 0.67, 0.42, 0.019);
            float fiber = 0.5 + 0.5 * sin(168.0 * along + 1.3 * sin(along * 72.0));
            float fringe = (0.024 + 0.045 * (1.0 - smoothstep(0.15, 0.42, x))) * fiber;
            float vane = smoothstep(-0.050, 0.064, width - abs(y) - fringe) * (1.0 - gaps);
            vane *= smoothstep(0.15, 0.23, x);
            float shaft = (1.0 - smoothstep(0.0, 0.056, abs(y) + 0.026 * x)) * smoothstep(0.0, 0.055, x);
            float a = max(shaft, vane * (0.95 + 0.05 * fiber)) * (1.0 - smoothstep(0.95, 1.0, x));
            half3 pearl = mix(half3(0.57, 0.71, 0.97), half3(1.0, 0.99, 0.94), half(side));
            half3 color = mix(ink.rgb, pearl * ink.a, half(0.46 + 0.42 * x));
            color = mix(color, half3(ink.a), half(max(shaft, 0.13 * fiber + 0.25 * min(r, 1.0))));
            return half4(color, ink.a) * half(a);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}

// 横坐标的符号区分花瓣和花粉，纵坐标的符号区分两种花色。明暗随顶点的翻转连续变化。
const sk_sp<SkRuntimeEffect>& petalShader() {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        half4 main(float2 tex) {
            float2 uv = abs(tex);
            half4 ink = content.eval(floor(uv) + 0.5);
            float2 q = (fract(uv) - 0.5) * 1.25;
            if (tex.x < 0.0) {
                // 花粉只留暖色光点，缓和小尺寸翻转造成的闪烁。
                float a = 1.0 - smoothstep(0.0, 0.245, dot(q,q));
                half3 pollen = mix(ink.rgb, half3(1.0, 0.80, 0.55) * ink.a, 0.74);
                return half4(pollen, ink.a) * half(a);
            }
            float x = q.x + 0.5;
            float y = q.y + 0.053 * sin(4.4 * x);
            float pale = tex.y < 0.0 ? 1.0 : 0.0;
            // 外缘有偏向一侧的浅缺口，根部向瓣尖展开一束细脉。
            float notch = max(0.0, 0.115 - 0.042 * pale - 1.46 * abs(y + 0.058));
            notch *= smoothstep(0.60, 0.80, x);
            float fan = y / (0.40 + 0.86 * x);
            float r = length(float2(2.12 * (x + notch + 0.10 * y - 0.50), 2.08 * fan));
            float a = 1.0 - smoothstep(0.94, 1.045, r);
            float vein = sin(38.0 * fan + 2.7 * x) * (1.0 - smoothstep(0.20, 0.87, x));
            float fold = smoothstep(-0.36, 0.04, fan) * (1.0 - smoothstep(0.04, 0.26, fan));
            float rim = smoothstep(0.77, 0.99, r);
            float tint = clamp(0.81 * x + 0.25 * fold + 0.068 * vein, 0.0, 1.0);
            half3 rose = mix(half3(0.86, 0.08, 0.31), half3(1.0, 0.85, 0.92), half(tint));
            rose = mix(rose, half3(1.0, 0.98, 0.89), half(0.53 * rim + 0.36 * pale));
            half3 color = mix(ink.rgb, rose * ink.a, half(0.86 - 0.16 * x));
            return half4(color, ink.a) * half(a);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}
} // namespace

// 用当前字面的透明度铺两层柔光。纯白字也能看到提亮，空白处不会整屏闪白。
void VisualExit::drawInkGlow(SkCanvas& canvas, const SkImage& source, float em, float flash,
                             std::uint32_t outer, std::uint32_t inner) {
    const auto halo = [&](float radius, SkColor tint) {
        SkPaint paint;
        paint.setAlphaf(flash);
        paint.setColorFilter(SkColorFilters::Blend(tint, SkBlendMode::kSrcIn));
        paint.setImageFilter(SkImageFilters::Blur(radius, radius, SkTileMode::kDecal, nullptr));
        canvas.drawImage(&source, 0.f, 0.f, SkSamplingOptions(), &paint);
    };
    halo(.15f * em, outer);
    halo(.035f * em, inner);
}

// 笔画变形动画共用同一批落在真实笔画上的起点。每个字只在准备场景时扫描一次小尺寸字模。
// 当前帧的贴图、走字配色和透明度在合成时直接采样，不回读 GPU。
std::vector<BurstSeed> VisualExit::prepareBurstSeeds(const ResolvedLine& line, const SkRect& ink, float em) {
    constexpr int side = 32;
    SkBitmap mask;
    mask.allocPixels(SkImageInfo::MakeA8(side, side));
    SkCanvas canvas(mask);
    std::array<SkPoint, side * side> pixels;
    std::vector<BurstSeed> seeds;
    // 每字最多两片大轮廓，另带小片和短绒或花粉。极长行也在整行取样，限制单帧网格开销。
    constexpr std::size_t budget = 2048;
    std::size_t cells = line.cells.size();
    for (const auto& group : line.rubyGroups) cells += group.cells.size();
    if (!cells || ink.isEmpty()) return seeds;
    const auto stride = (cells + budget - 1) / budget;
    const int perCell = int(budget / ((cells + stride - 1) / stride));
    std::size_t index = 0;
    const auto append = [&](const ResolvedCell& cell, bool reading) {
        if (index++ % stride) return;
        const auto box = cell.bitmap ? cell.bitmap->box : cell.path.computeTightBounds();
        if (box.isEmpty()) return;
        if (cell.bitmap) {
            canvas.clear(SK_ColorWHITE);
        } else {
            canvas.clear(SK_ColorTRANSPARENT);
            SkAutoCanvasRestore restore(&canvas, true);
            canvas.scale(side / box.width(), side / box.height());
            canvas.translate(-box.left(), -box.top());
            canvas.drawPath(cell.path, SkPaint());
        }
        int n = 0;
        for (int y = 0; y < side; ++y) for (int x = 0; x < side; ++x)
            if (*mask.getAddr8(x, y)) pixels[n++] = {x + .5f, y + .5f};
        if (!n) return;
        const float scale = std::clamp(1.2f * std::sqrt(box.width() * box.height()) / std::max(4.f, em), .2f, 1.f);
        const int count = std::min(perCell, 3 + int(37.f * scale * scale));
        for (int i = 0; i < count; ++i) {
            const auto key = unsigned(seeds.size());
            const auto pt = pixels[std::min(n - 1, int(fxUnitHash(key, 40) * n))];
            const float size = fxUnitHash(key, 41);
            const float length = i == 0 ? .87f + .32f * size : i == 1 ? .56f + .25f * size
                : i < 2 + count / 7 ? .23f + .30f * size : .047f + .15f * size * size;
            const SkVector local{pt.x() * box.width() / side, pt.y() * box.height() / side};
            seeds.push_back({{box.left() - ink.left() + local.x(), box.top() - ink.top() + local.y()},
                             scale * length, std::uint8_t(i), reading || scale < .52f,
                             SkVector{.5f * box.width(), .5f * box.height()} - local});
        }
    };
    for (const auto& cell : line.cells) append(cell, false);
    for (const auto& group : line.rubyGroups)
        for (const auto& cell : group.cells) append(cell, true);
    return seeds;
}

void VisualExit::drawGlyphBurst(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float progress, float em,
                                bool vertical, std::span<const BurstSeed> seeds) const {
    // 保留羽毛的起落柔光。光晕在羽枝剥开时收掉，字面只轻微提亮，保留原来的描边色。
    const bool petals = kind == VisualExitKind::PetalBurst;
    constexpr float release = .12f;
    const float flash = petals ? 0.f : .32f * ease(0.f, .15f, progress) * (1.f - ease(.15f, .31f, progress));
    if (flash > 0.f) drawInkGlow(canvas, source, em, flash, 0xff8ac3f5, 0xffdcf4ff);
    const float p = petals ? progress : std::max(0.f, (progress - release) / (1.f - release));
    const SkV2 center{ink.centerX(), ink.centerY()};
    const float rate = 2.f * sweep / std::max(1.f, vertical ? ink.height() : ink.width());
    const SkV2 axis = vertical ? SkV2{0.f, rate} : SkV2{rate, 0.f};
    auto content = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions(SkFilterMode::kLinear));
    liftInk(canvas, content, SkRect::MakeWH(source.width(), source.height()), center, axis, p, em, petals, flash);
    if (p <= 0.f) return;

    // 一次提交整行。细绒和花粉只需一个四边形，大块轮廓沿长轴分段，尖端滞后于根部翻转。
    std::vector<SkPoint> positions, coords;
    std::vector<SkColor> colors;
    std::vector<std::uint16_t> indices;
    positions.reserve(6 * seeds.size());
    coords.reserve(6 * seeds.size());
    colors.reserve(6 * seeds.size());
    indices.reserve(12 * seeds.size());
    for (unsigned i = 0; i < seeds.size(); ++i) {
        const auto rand = [i](unsigned salt) { return fxUnitHash(i, salt); };
        const auto& seed = seeds[i];
        const float x = ink.left() + seed.offset.x(), y = ink.top() + seed.offset.y();
        if (x < 0 || y < 0 || x >= source.width() || y >= source.height()) continue;
        const float dx = x - center.x, dy = y - center.y;
        const float delay = std::abs(dx * axis.x + dy * axis.y);
        const float depth = ease(.09f, .81f, seed.length);
        const float birth = delay + .022f + .095f * rand(1);
        const float death = std::lerp(.60f + .34f * rand(2), .88f + .12f * rand(2), depth);
        if (p <= birth || p >= death) continue;
        const float t = (p - birth) / (death - birth);
        const float phase = tau * rand(3);
        const float angle = tau * rand(4);
        const float vx = std::cos(angle) + 1.46f * dx / std::max(1.f, ink.width());
        const float vy = std::sin(angle) + 1.26f * dy / std::max(1.f, ink.height()) - .32f;
        // 初速高，空气阻力迅速耗尽冲量；随后由横风、重力和翻滚接管。
        const float drag = 1.f - t;
        const float burst = 1.f - drag * drag * drag * drag * drag;
        const float distance = burst * (.44f + 1.46f * rand(5) + .39f * depth)
                             / std::max(.38f, std::sqrt(vx * vx + vy * vy));
        const float flutter = phase + t * (5.f + 4.f * rand(6));
        SkVector drift{vx * distance, vy * distance};
        float spin = 0.f;
        if (petals) {
            // 爆开后被同一阵风卷出弧线。近处花瓣转得慢，远处的碎瓣随涡流绕得更远。
            spin = (.78f + .97f * rand(13) - .42f * depth) * (1.f - drag * drag);
            const float c = std::cos(spin), s = std::sin(spin);
            drift = {drift.x() * c - drift.y() * s, drift.x() * s + drift.y() * c};
            drift.fX += .52f * t;
            drift.fY += .35f * t * t - .32f * burst;
        }
        const float cx = x + em * (drift.x() + .28f * t + .28f * burst * std::sin(flutter));
        const float cy = y + em * (drift.y() + (.55f + .56f * rand(7)) * t * t
                                    + .12f * burst * std::cos(flutter));
        const float turn = (rand(8) - .5f) * 5.7f;
        const float heading = std::atan2(vy, vx) + spin + turn * (.32f * burst + .68f * t) + .46f * std::sin(flutter);
        const SkVector along{std::cos(heading), std::sin(heading)};
        const SkVector across{-along.y(), along.x()};
        const float opening = ease(0.f, .14f, t);
        const float size = em * seed.length * (petals ? .76f - .16f * depth : 1.f);
        const float length = std::max(3.f, size) * (.22f + .78f * opening);
        const float fade = 1.f - ease(.46f + .15f * depth, 1.f, t);
        const float roll = phase + t * (3.f + 6.f * rand(9));
        const float opacity = ease(0.f, .06f, t) * fade * (.78f + .22f * depth);
        const float bend = (rand(10) < .5f ? -1.f : 1.f) * (.09f + .09f * rand(11));
        const bool mote = size < (petals ? 7.f : 15.f);
        const int strips = mote ? 1 : (petals ? 6 : 4) * (seed.length > .46f ? 2 : 1);
        const float breadth = (petals ? .38f : .20f) + .075f * rand(12);
        const float variant = petals && rand(14) < .37f ? -1.f : 1.f;
        const auto alpha = unsigned(255.f * opacity);
        for (int j = 0; j <= strips; ++j) {
            const float u = float(j) / strips;
            const float twist = roll - (petals ? .56f : .94f) * u;
            const float tilt = std::cos(twist);
            const float width = length * (.30f + .70f * std::abs(tilt)) * breadth;
            const float curve = bend * (4.f * u * (1.f - u) - .5f) * (petals ? std::sin(twist) : tilt);
            const auto spine = SkPoint{cx, cy} + along * ((u - .5f) * length) + across * (curve * length);
            for (float side : {-1.f, 1.f}) {
                positions.push_back(spine + across * (side * (mote ? std::max(1.6f, width) : width)));
                coords.push_back({(mote ? -1.f : 1.f) * (std::floor(x) + .1f + .8f * u),
                                  variant * (std::floor(y) + .5f + .4f * side)});
                const float shade = petals && !mote ? .50f + .32f * tilt + .18f * side : 0.f;
                colors.push_back(SkColorSetARGB(alpha, 255, unsigned(255.f - 46.f * shade), unsigned(255.f - 13.f * shade)));
            }
            if (j > 0) {
                // 最多 2048 × 26 个顶点，可用 16 位索引共享相邻分段的边。
                for (int k : {4, 2, 3, 3, 2, 1}) indices.push_back(std::uint16_t(positions.size() - k));
            }
        }
    }
    if (positions.empty()) return;
    auto mesh = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(positions.size()),
                                     positions.data(), coords.data(), colors.data(), int(indices.size()), indices.data());
    SkRuntimeShaderBuilder shader(petals ? petalShader() : featherShader());
    shader.child("content") = std::move(content);
    SkPaint paint;
    paint.setShader(shader.makeShader());
    canvas.drawVertices(mesh, SkBlendMode::kModulate, paint);
}
} // namespace subtitle::skia
