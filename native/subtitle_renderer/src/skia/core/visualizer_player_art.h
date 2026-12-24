#pragma once

#include "visualizer_kit.h"
#include "include/core/SkPaint.h"

namespace subtitle::skia::viz::player {

SkPaint ink(SkColor4f color, float stroke = 0.f);
SkPaint wash(sk_sp<SkShader> shader);
void panel(SkCanvas& canvas, SkRect bounds, float corner, const SkPaint& paint);
void edge(SkCanvas& canvas, const CoverElement& cover, SkRect bounds, float corner);
void artwork(SkCanvas& canvas, const SkImage* image, SkRect frame, float corner, bool blue = false);

float objectWidth(CoverElement::Shape shape);
void drawObject(SkCanvas& canvas, const CoverElement& cover, const SkImage* image, float turn);

} // namespace subtitle::skia::viz::player
