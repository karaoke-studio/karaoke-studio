#include "solid_outline.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPathUtils.h"
#include "include/core/SkSurface.h"
#include "include/effects/SkRuntimeEffect.h"
#include "include/pathops/SkPathOps.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <utility>
#include <vector>

namespace subtitle::skia {
namespace {
struct BodyContour {
    SkPath path;
    double area; // Signed, over the contour's on-curve and control points.
};

std::vector<BodyContour> bodyContours(const SkPath& body) {
    std::vector<BodyContour> contours;
    SkPathBuilder contour;
    double area = 0;
    SkPoint start{}, last{};
    const auto edgeTo = [&](SkPoint point) {
        area += double(last.fX) * point.fY - double(point.fX) * last.fY;
        last = point;
    };
    bool open = false;
    const auto finish = [&] {
        if (!open) return;
        contour.close();
        edgeTo(start);
        contours.push_back({contour.detach(), area / 2});
        area = 0;
        open = false;
    };
    SkPath::Iter iterator(body, false);
    SkPoint points[4];
    for (auto verb = iterator.next(points); verb != SkPath::kDone_Verb; verb = iterator.next(points)) {
        if (verb == SkPath::kMove_Verb) {
            finish();
            contour.moveTo(points[0]);
            start = last = points[0];
            open = true;
        } else if (verb == SkPath::kLine_Verb) {
            contour.lineTo(points[1]);
            edgeTo(points[1]);
        } else if (verb == SkPath::kQuad_Verb || verb == SkPath::kConic_Verb) {
            if (verb == SkPath::kQuad_Verb) contour.quadTo(points[1], points[2]);
            else contour.conicTo(points[1], points[2], iterator.conicWeight());
            edgeTo(points[1]);
            edgeTo(points[2]);
        } else if (verb == SkPath::kCubic_Verb) {
            contour.cubicTo(points[1], points[2], points[3]);
            edgeTo(points[1]);
            edgeTo(points[2]);
            edgeTo(points[3]);
        } else if (verb == SkPath::kClose_Verb) finish();
    }
    finish();
    return contours;
}

// Traced artwork (a bitmap vectorised into pixel staircases, for example) can
// carry thousands of sub-pixel line segments. Its stroke then has a round join
// per step, and the counter union below runs PathOps over all of them, which
// takes minutes. Runs of line segments are collapsed to the points that leave
// their chord by more than a quarter device pixel before outlining. Curves stay
// as they are, and ordinary glyph outlines are far below the point limit.
constexpr int kDenseOutlinePoints = 2048;
constexpr float kDenseOutlineTolerance = 0.25f;

float segmentDistance(SkPoint point, SkPoint a, SkPoint b) {
    const SkVector ab = b - a;
    const float length = ab.dot(ab);
    if (!(length > 0)) return SkPoint::Distance(point, a);
    const float t = std::clamp((point - a).dot(ab) / length, 0.f, 1.f);
    return SkPoint::Distance(point, a + ab * t);
}

// Douglas-Peucker over run[0..n), appending the kept points after run[0].
void appendSimplifiedRun(const std::vector<SkPoint>& run, SkPathBuilder& out) {
    if (run.size() < 2) return;
    std::vector<bool> keep(run.size(), false);
    keep.front() = keep.back() = true;
    std::vector<std::pair<std::size_t, std::size_t>> pending{{0, run.size() - 1}};
    while (!pending.empty()) {
        const auto [first, last] = pending.back();
        pending.pop_back();
        float farthest = -1;
        std::size_t index = first;
        for (std::size_t i = first + 1; i < last; ++i) {
            const float distance = segmentDistance(run[i], run[first], run[last]);
            if (distance > farthest) farthest = distance, index = i;
        }
        if (farthest > kDenseOutlineTolerance) {
            keep[index] = true;
            pending.push_back({first, index});
            pending.push_back({index, last});
        }
    }
    for (std::size_t i = 1; i < run.size(); ++i)
        if (keep[i]) out.lineTo(run[i]);
}

// A closed contour traversed the other way: it starts where the last segment
// ends, and close() supplies the reversed closing edge.
SkPath reversedContour(const SkPath& contour) {
    struct Segment {
        SkPath::Verb verb;
        SkPoint points[4];
        float weight;
    };
    std::vector<Segment> segments;
    SkPath::Iter iterator(contour, false);
    Segment segment{};
    for (auto verb = iterator.next(segment.points); verb != SkPath::kDone_Verb; verb = iterator.next(segment.points)) {
        if (verb != SkPath::kMove_Verb && verb != SkPath::kClose_Verb) {
            segment.verb = verb;
            segment.weight = verb == SkPath::kConic_Verb ? iterator.conicWeight() : 1;
            segments.push_back(segment);
        }
    }
    SkPathBuilder out(contour.getFillType());
    if (segments.empty()) return out.detach();
    const auto end = [](const Segment& s) {
        return s.points[s.verb == SkPath::kLine_Verb ? 1 : s.verb == SkPath::kCubic_Verb ? 3 : 2];
    };
    out.moveTo(end(segments.back()));
    for (auto it = segments.rbegin(); it != segments.rend(); ++it) {
        const auto& p = it->points;
        if (it->verb == SkPath::kLine_Verb) out.lineTo(p[0]);
        else if (it->verb == SkPath::kQuad_Verb) out.quadTo(p[1], p[0]);
        else if (it->verb == SkPath::kConic_Verb) out.conicTo(p[1], p[0], it->weight);
        else out.cubicTo(p[2], p[1], p[0]);
    }
    out.close();
    return out.detach();
}

SkPath simplifiedDenseBody(const SkPath& body) {
    if (body.countPoints() <= kDenseOutlinePoints) return body;
    SkPathBuilder out(body.getFillType());
    std::vector<SkPoint> run;
    const auto flush = [&] {
        appendSimplifiedRun(run, out);
        if (!run.empty()) run.erase(run.begin(), run.end() - 1);
    };
    SkPath::Iter iterator(body, false);
    SkPoint points[4];
    for (auto verb = iterator.next(points); verb != SkPath::kDone_Verb; verb = iterator.next(points)) {
        if (verb == SkPath::kMove_Verb) {
            flush();
            run.assign(1, points[0]);
            out.moveTo(points[0]);
        } else if (verb == SkPath::kLine_Verb) {
            if (run.empty()) run.push_back(points[0]);
            run.push_back(points[1]);
        } else if (verb == SkPath::kClose_Verb) {
            flush();
            out.close();
        } else {
            flush();
            if (verb == SkPath::kQuad_Verb) out.quadTo(points[1], points[2]);
            else if (verb == SkPath::kConic_Verb) out.conicTo(points[1], points[2], iterator.conicWeight());
            else out.cubicTo(points[1], points[2], points[3]);
            run.assign(1, verb == SkPath::kCubic_Verb ? points[3] : points[2]);
        }
    }
    flush();
    return out.detach();
}
}

void SolidOutline::setBlur(float unsung, float sung) {
    if (phaseWidth(false) <= 0) unsung = 0;
    if (phaseWidth(true) <= 0) sung = 0;
    const auto filter = [](float radius) -> sk_sp<SkMaskFilter> {
        // Use the same three-sigma radius as soft shadows.
        if (radius <= 0) return nullptr;
        return SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, radius / 3.f);
    };
    blur[0] = filter(unsung);
    blur[1] = sung == unsung ? blur[0] : filter(sung);
    blurPad = std::ceil(std::max(unsung, sung));
}

SkPath prepareOutlinePath(const SkPath& sourceBody, float width, bool includeBody) {
    const SkPath body = simplifiedDenseBody(sourceBody);
    SkPaint stroke;
    stroke.setStyle(includeBody ? SkPaint::kStrokeAndFill_Style : SkPaint::kStroke_Style);
    stroke.setStrokeWidth(width);
    stroke.setStrokeJoin(SkPaint::kRound_Join);
    bool isFill = false;
    auto path = skpathutils::FillPathWithPaint(body, stroke, &isFill);
    if (!isFill || !path.isFinite())
        throw std::runtime_error("Skia 无法准备正文描边轮廓");
    if (!includeBody) return path;
    // A counter narrower than the stroke should close. Skia's expanded path
    // can leave a tiny hole where the counter's opposing edges meet, so fill
    // those counters in the outline layer, underneath the body paint.
    // Counters wind against the outer contours. Filling an outer contour
    // changes nothing, so only counters are merged, and only when present.
    const auto contours = bodyContours(body);
    const auto outer = std::ranges::max_element(contours, {}, [](const BodyContour& contour) {
        return std::abs(contour.area);
    });
    if (outer == contours.end()) return path;
    std::vector<const BodyContour*> counters;
    for (const auto& contour : contours) {
        const auto bounds = contour.path.computeTightBounds();
        if (contour.area * outer->area < 0 && std::min(bounds.width(), bounds.height()) <= width)
            counters.push_back(&contour);
    }
    if (counters.empty()) return path;
    // Skia appends the body after its stroke, reversed (contour order too)
    // when that keeps the fill winding with the stroke. Inside a body counter
    // the stroke and that copy wind only the way of the copy's outer contour,
    // or cancel to zero where the counter is left open. A counter added with
    // that winding therefore unions exactly under the nonzero rule, and every
    // other edge keeps the stroker's own curves. PathOps re-fits all of them,
    // takes minutes on traced artwork with thousands of curves, and can fail.
    const auto stroked = bodyContours(path);
    const auto outerIndex = std::size_t(outer - contours.begin());
    if (stroked.size() >= contours.size()) {
        const auto tail = stroked.size() - contours.size();
        const auto outerBounds = outer->path.computeTightBounds();
        for (const auto index : {tail + outerIndex, tail + contours.size() - 1 - outerIndex}) {
            const auto& copy = stroked[index];
            if (copy.path.computeTightBounds() != outerBounds || !(copy.area * outer->area != 0)) continue;
            // In the body counters wind against the outer contour: keep them
            // so only when the copy was reversed.
            const bool reverse = copy.area * outer->area > 0;
            SkPathBuilder united(path);
            for (const auto* counter : counters)
                united.addPath(reverse ? reversedContour(counter->path) : counter->path);
            return united.detach();
        }
    }
    SkPathBuilder merged;
    for (const auto* counter : counters) merged.addPath(counter->path);
    // On failure keep the stroked fill: the counter is then only left open.
    if (auto united = Op(path, merged.detach(), kUnion_SkPathOp); united && united->isFinite())
        return std::move(*united);
    return path;
}
void drawFixedOutline(SkCanvas& canvas, const SkPath& path, const SkPaint& paint, float width) {
    SkPaint stroke = paint;
    stroke.setStyle(SkPaint::kStroke_Style);
    stroke.setStrokeWidth(width);
    stroke.setStrokeJoin(SkPaint::kRound_Join);
    canvas.drawPath(path, stroke);
}

void drawPosedGlyphPath(SkCanvas& canvas, const SkPath& path, const SkPaint& paint) {
    if (!canvas.recordingContext()) {
        canvas.drawPath(path, paint);
        return;
    }
    // Ganesh's TriangulatingPathRenderer accepts coverage-AA fills up to this many verbs.
    constexpr int analyticVerbLimit = 10;
    const SkMatrix ctm = canvas.getTotalMatrix();
    if (!paint.isAntiAlias() || paint.getStyle() != SkPaint::kFill_Style || paint.getMaskFilter()
        || paint.getPathEffect() || paint.getImageFilter() || ctm.hasPerspective() || path.isInverseFillType()
        || !(path.isConvex() || path.countVerbs() <= analyticVerbLimit)) {
        canvas.drawPath(path, paint);
        return;
    }
    const auto devicePath = path.makeTransform(ctm);
    auto bounds = devicePath.getBounds().makeOutset(1.f, 1.f).roundOut();
    if (!bounds.intersect(canvas.getDeviceClipBounds())) return;
    SkBitmap coverage;
    if (!coverage.tryAllocPixels(SkImageInfo::MakeA8(bounds.width(), bounds.height())))
        throw std::runtime_error("Skia 字形覆盖遮罩分配失败");
    coverage.eraseColor(SK_ColorTRANSPARENT);
    {
        SkCanvas mask(coverage);
        mask.translate(float(-bounds.left()), float(-bounds.top()));
        SkPaint cover;
        cover.setAntiAlias(true);
        mask.drawPath(devicePath, cover);
    }
    coverage.setImmutable();
    const auto image = coverage.asImage();
    if (!image) throw std::runtime_error("Skia 字形覆盖遮罩读取失败");
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.resetMatrix();
    canvas.clipRect(SkRect::Make(bounds));
    canvas.clipShader(image->makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions{},
                                        SkMatrix::Translate(float(bounds.left()), float(bounds.top()))));
    canvas.setMatrix(ctm);
    canvas.drawPaint(paint);
}

void drawSupersampledSolidPath(SkCanvas& canvas, const SkPath& path, const SkPaint& fill, const SkPaint& composite) {
    const auto devicePath = path.makeTransform(canvas.getTotalMatrix());
    auto bounds = devicePath.computeTightBounds().makeOutset(1.f, 1.f).roundOut();
    if (!bounds.intersect(canvas.getDeviceClipBounds())) return;

    constexpr int samples = 2;
    auto surface = canvas.makeSurface(canvas.imageInfo().makeWH(samples * bounds.width(), samples * bounds.height()));
    if (!surface) throw std::runtime_error("Skia 字幕笔画覆盖表面分配失败");

    auto& mask = *surface->getCanvas();
    mask.clear(SK_ColorTRANSPARENT);
    mask.scale(float(samples), float(samples));
    mask.translate(float(-bounds.left()), float(-bounds.top()));
    mask.drawPath(devicePath, fill);
    auto image = surface->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia 字幕笔画覆盖表面读取失败");

    SkAutoCanvasRestore restore(&canvas, true);
    canvas.resetMatrix();
    canvas.drawImageRect(image, SkRect::Make(bounds), SkSamplingOptions(SkFilterMode::kLinear), &composite);
}

void drawSamplePatternPath(SkCanvas& canvas, const SkPath& path, const SkPaint& fill, bool quantize) {
    const auto devicePath = path.makeTransform(canvas.getTotalMatrix());
    auto bounds = devicePath.computeTightBounds().roundOut();
    if (!bounds.intersect(canvas.getDeviceClipBounds())) return;
    // The fixed sample locations are spaced at 1/16 of a device pixel.
    // Bound the coverage mask when an authored sprite is enlarged.
    constexpr int scale = 16;
    constexpr int maxExtent = 200;
    if (bounds.width() > maxExtent || bounds.height() > maxExtent) {
        canvas.drawPath(path, fill);
        return;
    }
    auto surface = canvas.makeSurface(
        SkImageInfo::MakeA8(bounds.width() * scale, bounds.height() * scale));
    if (!surface) surface = canvas.makeSurface(
        SkImageInfo::MakeN32Premul(bounds.width() * scale, bounds.height() * scale));
    if (!surface) throw std::runtime_error("Skia 粒子采样覆盖表面分配失败");
    auto& mask = *surface->getCanvas();
    mask.clear(SK_ColorTRANSPARENT);
    mask.translate(.5f, .5f);
    mask.scale(scale, scale);
    mask.translate(float(-bounds.left()), float(-bounds.top()));
    mask.drawPath(devicePath, SkPaint{});
    auto image = surface->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia 粒子采样覆盖表面读取失败");
    auto shader = image->makeShader(SkTileMode::kDecal, SkTileMode::kDecal, SkSamplingOptions{});
    static const auto effect = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader mask;
        uniform float2 origin;
        uniform float4 tint;
        uniform int quantize;
        half4 main(float2 position) {
            float2 p = (position - origin) * 16.0 + 0.5;
            float count = mask.eval(p + float2(1,1)).a + mask.eval(p + float2(-1,-3)).a
                + mask.eval(p + float2(-3,2)).a + mask.eval(p + float2(4,-1)).a
                + mask.eval(p + float2(-5,-2)).a + mask.eval(p + float2(2,5)).a
                + mask.eval(p + float2(5,3)).a + mask.eval(p + float2(3,-5)).a
                + mask.eval(p + float2(-2,6)).a + mask.eval(p + float2(0,-7)).a
                + mask.eval(p + float2(-4,-6)).a + mask.eval(p + float2(-6,4)).a
                + mask.eval(p + float2(-8,0)).a + mask.eval(p + float2(7,-4)).a
                + mask.eval(p + float2(6,7)).a + mask.eval(p + float2(-7,-8)).a;
            float amount = count / 16.0;
            if (quantize != 0) return half4(floor(tint * amount * 255.0 + 0.5) / 255.0);
            return half4(tint) * half(amount);
        }
    )"));
    if (!effect.effect) throw std::runtime_error(effect.errorText.c_str());
    SkRuntimeShaderBuilder builder(effect.effect);
    builder.child("mask") = std::move(shader);
    builder.uniform("origin") = SkV2{float(bounds.left()), float(bounds.top())};
    const auto color = fill.getColor4f();
    constexpr float opacitySteps = 4096.f;
    const float alpha = quantize ? std::floor(color.fA * opacitySteps) / opacitySteps : color.fA;
    builder.uniform("tint") = SkV4{color.fR * alpha, color.fG * alpha, color.fB * alpha, alpha};
    builder.uniform("quantize") = int(quantize);
    auto coverage = builder.makeShader();
    if (!coverage) throw std::runtime_error("Skia 粒子采样覆盖着色器初始化失败");
    SkPaint paint;
    paint.setShader(std::move(coverage));
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.resetMatrix();
    canvas.drawRect(SkRect::Make(bounds), paint);
}
}
