#pragma once

#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPath.h"
#include <algorithm>
#include <array>
#include <cmath>

namespace subtitle::skia::sword {
using Pt = SkPoint;
constexpr float pi = 3.14159265f;
inline float sat(float x) {
    return std::clamp(x, 0.f, 1.f);
}
inline float smooth(float a, float b, float x) {
    const float t = sat((x - a) / (b - a));
    return t * t * (3 - 2 * t);
}
inline float sq(float x) {
    return x * x;
}
inline float rnd(int index) {
    return krok::subtitle::native::effects::fxUnitHash(unsigned(index), 94);
}

SkPaint solid(SkColor color, float opacity = 1.f);
void poly(SkCanvas&, std::initializer_list<Pt> vertices, SkColor color, float opacity = 1.f);
void needle(SkCanvas&, Pt from, Pt to, float radius, SkColor hue, float opacity);
void gleam(SkCanvas&, Pt center, float size, SkColor tint, float opacity, float ratio = 1.f);
void star(SkCanvas&, Pt center, float radius, SkColor tint, float opacity, float angle = 0.f);

// 沿参数曲线一次采样，白芯和光晕复用同一组法线，宽度随笔锋变化。
struct Stroke {
    static constexpr int segments = 96;
    struct Sample {
        Pt at, normal;
        float width;
    };
    std::array<Sample, segments + 1> samples;
    template <typename Path, typename Width> Stroke(Path path, Width width, float begin, float end) {
        for (int i = 0; i <= segments; i++) {
            const float t = std::lerp(begin, end, float(i) / segments);
            auto tangent = path(t + .0005f) - path(t - .0005f);
            tangent.normalize();
            samples[i] = {path(t), {-tangent.y(), tangent.x()}, sat(width(t))};
        }
    }
    void draw(SkCanvas&, float radius, SkColor color, float opacity) const;
    void light(SkCanvas&, float radius, SkColor tint, float opacity) const;
};

template <typename Path, typename Width>
void ribbon(SkCanvas& canvas, Path path, Width width, float a, float b, float radius, SkColor color,
            float opacity) {
    if (opacity > .001f && b > a + .001f) Stroke(path, width, a, b).draw(canvas, radius, color, opacity);
}

template <typename Path, typename Width>
void beam(SkCanvas& canvas, Path path, Width width, float a, float b, float radius, SkColor tint, float opacity) {
    if (opacity > .001f && b > a + .001f) Stroke(path, width, a, b).light(canvas, radius, tint, opacity);
}

// 局部 x 轴总沿行进方向。仅变换特效和切片，绘制原字幕时消去坐标变换。
struct Motion {
    SkCanvas& canvas;
    const SkImage& source;
    float p, em;
    SkMatrix imageToLocal;
    SkRect frame, ink;
    std::span<const SkRect> cells;

    Pt center() const { return {ink.centerX(), ink.centerY()}; }
    SkRect cellRect(int index) const;
    void body(float opacity = 1.f, SkColor tint = SK_ColorWHITE, float mix = 0.f) const;
    void iaiSlash() const;
    void swallowReturn() const;
    void twinBlades() const;
    void crescentSlash() const;
    void swordRain() const;
    void riftSlash() const;
    void inkSlash() const;
    void lightningCut() const;
    void piercingArrow() const;
    void bladeStorm() const;
    void snowMoonFlower() const;
};
} // namespace subtitle::skia::sword
