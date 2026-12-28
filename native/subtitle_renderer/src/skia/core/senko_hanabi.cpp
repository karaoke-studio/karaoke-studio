#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/effects/SkGradient.h"
#include <algorithm>
#include <cmath>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;

float ease(float a, float b, float p) {
    const float t = std::clamp((p - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

void ember(SkCanvas& canvas, SkPoint at, float size, float heat) {
    const SkColor4f colors[] = {{1.f, 1.f, .89f, 1.f}, {1.f, .86f, .37f, 1.f}, {1.f, .36f, .02f, .79f},
                                {1.f, .12f, .01f, .20f}, {1.f, .09f, 0.f, 0.f}};
    const float stops[] = {0.f, .12f, .23f, .55f, 1.f};
    SkPaint paint;
    paint.setShader(SkShaders::RadialGradient(at, size,
        SkGradient({colors, stops, SkTileMode::kClamp}, SkGradient::Interpolation{})));
    paint.setAlphaf(heat);
    canvas.drawCircle(at, size, paint);
}

// 一次迸发先拉出橙色长线，末端再分叉。残留的火星按抛物线落下，倒放和跳帧不需要模拟前一帧。
void spark(SkCanvas& canvas, unsigned key, SkPoint root, float t, float size) {
    const float angle = 6.2831853f * fxUnitHash(key, 95);
    const float reach = (.46f + .78f * fxUnitHash(key, 96)) * size;
    const SkVector ray{std::cos(angle), std::sin(angle) - .26f};
    const auto point = [&](float u) {
        return root + ray * (reach * u) + SkVector{0.f, size * .45f * u*u};
    };
    const float hot = ease(0, .08f, t) * (1.f - ease(.53f, 1.f, t));
    const float head = 1.f - (1.f - t)*(1.f - t);
    const auto tip = point(head);
    const auto fork = point(.66f);
    SkPaint brush;
    brush.setAntiAlias(true);
    brush.setStrokeCap(SkPaint::kRound_Cap);
    const float width = std::max(1.f, .017f * size);
    const auto line = [&](SkPoint a, SkPoint b, SkColor color, float alpha, float w) {
        brush.setColor(color);
        brush.setAlphaf(hot * alpha);
        brush.setStrokeWidth(w * width);
        canvas.drawLine(a, b, brush);
    };
    const float start = head * ease(.15f, .86f, t);
    const auto tail = point(start);
    const auto middle = point(.5f * (start + head));
    line(tail, middle, 0xffff590b, .33f, 3.4f);
    line(middle, tip, 0xffff590b, .33f, 3.4f);
    line(tail, middle, 0xffff7822, .81f, 1.f);
    line(middle, tip, 0xffffb72a, .98f, 1.05f);
    if (head > .66f && fxUnitHash(key, 97) > .27f) {
        for (float side : {-1.f, 1.f}) {
            const auto across = SkVector{-ray.y(), ray.x()} * side;
            const auto twig = (ray + across * .86f + SkVector{0.f, .42f}) * ((head - .66f) * reach);
            const auto branch = fork + twig;
            line(fork + twig * ease(.57f, .91f, t), branch, 0xffffbc46, .94f, .81f);
            line(branch, branch + across * (size * .053f), 0xfffff9ce, .97f, .92f);
        }
    }
    line(point(head * .95f), tip, 0xfffff5be, 1.f, 1.41f);
}

} // namespace

void VisualExit::drawSparklers(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
                               std::span<const BurstSeed> seeds) const {
    // 笔画慢慢染上琥珀色，亮芯留给各自点燃的火种。余温与第一波火枝交叠。
    const float hot = ease(0.f, .18f, p) * (1.f - ease(.18f, .39f, p));
    if (hot > 0) drawInkGlow(canvas, source, em, .24f * hot, 0xffff520a, 0xffffad39);
    if (p < .39f) {
        SkPaint paint;
        paint.setAlphaf(1.f - ease(.13f, .39f, p));
        paint.setColorFilter(SkColorFilters::Blend(SkColorSetARGB(unsigned(155 * hot), 255, 178, 69),
                                                   SkBlendMode::kSrcATop));
        canvas.drawImage(&source, 0.f, 0.f, SkSamplingOptions(), &paint);
    }
    if (p <= .035f) return;
    const SkPoint corner{ink.left(), ink.top()};
    // 最后只留靠近行中心的一粒。注音与标点散成细星，不各自挂一盏火。
    const BurstSeed* last = nullptr;
    float nearest = ink.width() + em;
    for (const auto& seed : seeds) {
        if (seed.rank || seed.small) continue;
        const float d = std::abs(seed.offset.x() + seed.toCenter.x() - .5f * ink.width());
        if (d < nearest) {
            nearest = d;
            last = &seed;
        }
    }
    for (unsigned i = 0; i < seeds.size(); ++i) {
        const auto& seed = seeds[i];
        const auto start = corner + seed.offset;
        if (start.x() < 0 || start.x() >= source.width() || start.y() < 0 || start.y() >= source.height()) continue;
        if (seed.small || seed.rank) {
            const float t = (p - .08f - .18f * fxUnitHash(i, 88)) / (.27f + .31f * fxUnitHash(i, 89));
            if (t <= 0.f || t >= 1.f) continue;
            const float drift = fxUnitHash(i, 90) - .5f;
            const auto at = start + SkVector{drift * t, t * (1.17f * t - fxUnitHash(i, 91))} * em;
            const float size = std::max(1.8f, em * (.025f + .048f * fxUnitHash(i, 92)));
            ember(canvas, at, size, std::sin(3.14159265f * t));
            continue;
        }
        const bool linger = &seed == last;
        const float end = linger ? 1.f : .52f + .27f * fxUnitHash(i, 93);
        if (p >= end) continue;
        const float birth = .035f + .16f * fxUnitHash(i, 94);
        if (p <= birth) continue;
        const float t = (p - birth) / (end - birth);
        const float drop = std::max(0.f, (t - .78f) / .22f);
        const float heat = ease(0.f, .17f, t) * (1.f - ease(.76f, 1.f, t));
        const auto at = start + seed.toCenter * ease(0.f, .22f, t)
            + SkVector{.03f * std::sin(63.f * t + i), .39f * ease(0.f, .32f, t) + .07f*t
                       + (linger ? 1.03f : .43f) * drop*drop} * em;
        const float size = std::clamp(seed.length, .52f, 1.f) * em;
        for (unsigned j = 0; j < 22; ++j) {
            const unsigned key = i * 23 + j;
            const float life = .17f + .20f * fxUnitHash(key, 98);
            const float age = (t - fxUnitHash(key, 99) * (.95f - life)) / life;
            if (age > 0.f && age < 1.f) spark(canvas, key, at, age, size * (1.12f - .55f*t));
        }
        const float radius = .29f + .048f * std::sin(56.f*t + i);
        ember(canvas, at, std::lerp(.12f, radius, ease(0.f, .22f, t)) * size, heat);
    }
}
} // namespace subtitle::skia
