#include "scanline_feather.h"
#include "character_wipe.h"

#include "include/core/SkBlender.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkSurface.h"
#include "include/effects/SkImageFilters.h"
#include "include/core/SkString.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// Explicit pixel coverage of [low, high] so Ganesh and Raster agree at the
// shared edge of adjacent slices.
sk_sp<SkShader> sliceCoverage(float low, float high, bool vertical) {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float2 edges;
            uniform float2 axis;
            half4 main(float2 p) {
                float along = dot(p, axis);
                float covered = min(along + 0.5, edges.y) - max(along - 0.5, edges.x);
                return half4(clamp(covered, 0.0, 1.0));
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    builder.uniform("edges") = SkV2{low, high};
    builder.uniform("axis") = vertical ? SkV2{0, 1} : SkV2{1, 0};
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia scanline slice shader unavailable");
    return shader;
}

void drawDstInMask(SkCanvas& canvas, sk_sp<SkShader> shader) {
    SkPaint paint;
    paint.setShader(std::move(shader));
    paint.setBlendMode(SkBlendMode::kDstIn);
    canvas.drawPaint(paint);
}
}

WipePaint hardWipePaint(const SkRect& bounds, float edge, bool vertical, bool reverse,
                        sk_sp<SkShader> before, SkColor beforeColor,
                        sk_sp<SkShader> after, SkColor afterColor) {
    // Preserve the solid brush's exact premultiplication and rounding when
    // there is no color transition, including translucent protected outlines.
    if (before == after && (before || beforeColor == afterColor)) return {false, std::move(before)};
    const float low = vertical ? bounds.top() : bounds.left();
    const float high = vertical ? bounds.bottom() : bounds.right();
    if (edge <= low || edge >= high) {
        const bool sung = (edge >= high) != reverse;
        return {sung, sung ? std::move(after) : std::move(before)};
    }
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader low;
            uniform shader high;
            uniform float2 axis;
            uniform float edge;
            half4 main(float2 p) {
                return dot(p, axis) < edge ? low.eval(p) : high.eval(p);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    if (!before) before = SkShaders::Color(beforeColor);
    if (!after) after = SkShaders::Color(afterColor);
    SkRuntimeShaderBuilder builder(effect);
    builder.child("low") = reverse ? before : after;
    builder.child("high") = reverse ? after : before;
    builder.uniform("axis") = vertical ? SkV2{0, 1} : SkV2{1, 0};
    builder.uniform("edge") = edge;
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia hard wipe shader unavailable");
    return {false, std::move(shader)};
}

void clipWipePixels(SkCanvas& canvas, const SkRect& pixels) {
    const auto bounds = SkRect::Make(canvas.getDeviceClipBounds());
    if (!SkRect::Intersects(bounds, pixels)) {
        canvas.clipRect(SkRect::MakeEmpty());
        return;
    }
    if (pixels.left() > bounds.left() || pixels.right() < bounds.right())
        canvas.clipShader(sliceCoverage(pixels.left(), pixels.right(), false));
    if (pixels.top() > bounds.top() || pixels.bottom() < bounds.bottom())
        canvas.clipShader(sliceCoverage(pixels.top(), pixels.bottom(), true));
}

void maskScanlineSlice(SkCanvas& canvas, float low, float high, bool vertical) {
    drawDstInMask(canvas, sliceCoverage(low, high, vertical));
}

void maskScanlineSide(SkCanvas& canvas, float front, float halfWidth, float softness, int count,
                      bool negativeSide, bool vertical) {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float front;
            uniform float halfWidth;
            uniform float softness;
            uniform float count;
            uniform float negativeSide;
            uniform float2 axis;
            half4 main(float2 p) {
                float along = dot(p, axis);
                float step = halfWidth * 2.0 / count;
                float alpha = 0.0;
                for (int i = 0; i < 64; ++i) {
                    if (float(i) >= count) break;
                    float left = -halfWidth + float(i) * step;
                    float distance = abs(left + step * 0.5);
                    float o = softness > 0.0 ? clamp((halfWidth - distance) / softness, 0.0, 1.0) : 1.0;
                    float lo = front + (negativeSide > 0.5 ? left : max(left, 0.0));
                    float hi = front + (negativeSide > 0.5 ? min(left + step, 0.0) : left + step);
                    if (lo < hi)
                        alpha += o * o * (3.0 - 2.0 * o)
                            * clamp(min(along + 0.5, hi) - max(along - 0.5, lo), 0.0, 1.0);
                }
                return half4(clamp(alpha, 0.0, 1.0));
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    builder.uniform("front") = front;
    builder.uniform("halfWidth") = halfWidth;
    builder.uniform("softness") = softness;
    builder.uniform("count") = float(std::clamp(count, 1, 64));
    builder.uniform("negativeSide") = negativeSide ? 1.f : 0.f;
    builder.uniform("axis") = vertical ? SkV2{0, 1} : SkV2{1, 0};
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia scanline side mask unavailable");
    drawDstInMask(canvas, std::move(shader));
}

void applyScanlineFeather(SkCanvas& canvas, const SkRect& layer, float front, float halfWidth,
                         float softness, float maskLeft, float maskTop, bool vertical) {
    // Reproduce the byte mask's texel centers and screen-aligned Bayer order.
    // DstIn applies the mask once to the composed band, including overlaps.
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float front;
            uniform float halfWidth;
            uniform float softness;
            uniform float2 origin;
            uniform float2 axis;

            half4 main(float2 p) {
                float2 pixel = floor(p - origin);
                float distance = abs(dot(origin + pixel, axis) + 0.5 - front);
                float strength = smoothstep(0.0, softness, halfWidth - distance);
                float2 bits = mod(pixel, 16.0);
                float bayer = 0.0;
                float weight = 1.0;
                for (int step = 0; step < 4; ++step) {
                    float2 low = mod(bits, 2.0);
                    bayer += weight * (2.0 * low.x + low.y * (3.0 - 4.0 * low.x));
                    bits = floor(bits * 0.5);
                    weight *= 4.0;
                }
                float alpha = clamp(floor(strength * 255.0 + bayer / 256.0), 0.0, 255.0) / 255.0;
                return half4(alpha);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    builder.uniform("front") = front;
    builder.uniform("halfWidth") = halfWidth;
    builder.uniform("softness") = softness;
    builder.uniform("origin") = SkV2{maskLeft, maskTop};
    builder.uniform("axis") = vertical ? SkV2{0, 1} : SkV2{1, 0};
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia scanline feather shader unavailable");
    SkPaint paint;
    paint.setShader(std::move(shader));
    paint.setBlendMode(SkBlendMode::kDstIn);
    canvas.drawRect(layer, paint);
}

namespace {
sk_sp<SkBlender> scanlineBlender(ScanlineBlendMode mode) {
    if (mode == ScanlineBlendMode::Normal) return nullptr;
    if (mode == ScanlineBlendMode::Screen) {
        static const auto screen = [] {
            auto result = SkRuntimeEffect::MakeForBlender(SkString(R"(
                half4 main(half4 src, half4 dst) {
                    if (dst.a <= 0.0 || src.a <= 0.0) return dst;
                    half3 d = dst.rgb / dst.a;
                    half3 s = src.rgb / src.a;
                    half3 blended = 1.0 - (1.0 - d) * (1.0 - s);
                    half3 outRgb = mix(d, blended, src.a) * dst.a;
                    return half4(outRgb, dst.a);
                }
            )"));
            if (!result.effect) throw std::runtime_error(result.errorText.c_str());
            return result.effect->makeBlender(nullptr);
        }();
        return screen;
    }
    static const auto add = [] {
        auto result = SkRuntimeEffect::MakeForBlender(SkString(R"(
            half4 main(half4 src, half4 dst) {
                if (dst.a <= 0.0 || src.a <= 0.0) return dst;
                half3 d = dst.rgb / dst.a;
                half3 s = src.rgb / src.a;
                half3 blended = min(d + s, half3(1.0));
                half3 outRgb = mix(d, blended, src.a) * dst.a;
                return half4(outRgb, dst.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect->makeBlender(nullptr);
    }();
    return add;
}
}

void drawScanlineLayer(SkCanvas& canvas, const SkRect* bounds, ScanlineBlendMode mode, float alpha,
                       const std::function<void(SkCanvas&)>& draw) {
    auto blender = scanlineBlender(mode);
    SkAutoCanvasRestore restore(&canvas, false);
    if (!blender || !canvas.recordingContext()) {
        SkPaint layer;
        layer.setAlphaf(std::min(alpha, 1.f));
        layer.setBlender(std::move(blender));
        canvas.saveLayer(bounds, &layer);
        draw(canvas);
        return;
    }

    // Ganesh's destination sampler stores the texture offset and reciprocal
    // size in half precision. At large coordinates this can shift the backdrop
    // by a pixel. Use the same blend equations as an image filter in device space.
    canvas.save();
    if (bounds) canvas.clipRect(*bounds);
    const auto clip = canvas.getDeviceClipBounds();
    if (clip.isEmpty()) return;
    const auto info = canvas.imageInfo().makeWH(clip.width(), clip.height()).makeAlphaType(kPremul_SkAlphaType);
    auto surface = canvas.makeSurface(info);
    if (!surface) throw std::runtime_error("Skia scanline surface unavailable");
    auto& band = *surface->getCanvas();
    band.clear(SK_ColorTRANSPARENT);
    band.translate(-clip.left(), -clip.top());
    band.concat(canvas.getLocalToDevice());
    draw(band);
    if (alpha < 1.f) {
        SkPaint fade;
        fade.setAlphaf(alpha);
        fade.setBlendMode(SkBlendMode::kDstIn);
        band.drawPaint(fade);
    }

    auto image = surface->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia scanline image unavailable");
    auto foreground = SkImageFilters::Image(image, SkRect::Make(image->bounds()), SkRect::Make(clip), {});
    auto blend = SkImageFilters::Blend(std::move(blender), nullptr, std::move(foreground));
    // The filtered backdrop already includes the destination alpha. Restore
    // it with Src so partially covered edges are not composited twice.
    canvas.resetMatrix();
    SkPaint replace;
    replace.setBlendMode(SkBlendMode::kSrc);
    canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, &replace, blend.get(), 0));
}

void applyWipeFeatherMask(SkCanvas& canvas, const SkRect& bounds, float edge, float halfFeather,
                          bool after, bool vertical, bool rtl) {
    if (halfFeather <= 0.f || bounds.isEmpty()) return;
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform float edge;
            uniform float halfFeather;
            uniform float2 axis;
            uniform float flip;
            uniform float keepAfter;

            half4 main(float2 p) {
                float along = dot(p, axis);
                float signedDist = (edge - along) * flip;
                float t = smoothstep(-halfFeather, halfFeather, signedDist);
                float weight = keepAfter > 0.5 ? t : (1.0 - t);
                return half4(weight);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    builder.uniform("edge") = edge;
    builder.uniform("halfFeather") = halfFeather;
    builder.uniform("axis") = vertical ? SkV2{0.f, 1.f} : SkV2{1.f, 0.f};
    builder.uniform("flip") = rtl ? -1.f : 1.f;
    builder.uniform("keepAfter") = after ? 1.f : 0.f;
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia wipe feather shader unavailable");
    SkPaint paint;
    paint.setShader(std::move(shader));
    paint.setBlendMode(SkBlendMode::kDstIn);
    canvas.drawRect(bounds, paint);
}
}
