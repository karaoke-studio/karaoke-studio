#include "visualizer_elements.h"
#include "visualizer_kit.h"
#include "visualizer_player_art.h"

#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathTypes.h"
#include "include/core/SkRRect.h"
#include "include/core/SkSamplingOptions.h"
#include "include/effects/SkColorMatrix.h"
#include "include/effects/SkGradient.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>
#include <cmath>
#include <string>
#include <vector>

namespace subtitle::skia::viz {
namespace {
constexpr float kSpinSeconds = 18.f; // one turn of the cover
constexpr int kMostPieces = 40;      // segments or dots along one bar

SkRect frameRect(const ElementBox& box, float width, float height) {
    const float w = box.width * width, h = box.height * height;
    return SkRect::MakeXYWH(box.x * width - w * .5f, box.y * height - h * .5f, w, h);
}

// Every analysis band as it still rings: the loudest of its recent levels, each fading since. Being
// worked out from the song at this moment alone, it is the same however the frame was reached.
std::vector<float> ringing(const VisualizerFeatures& features, double audioMs, float smoothing) {
    const int bands = features.bands, last = features.frames - 1;
    std::vector<float> levels(std::size_t(std::max(bands, 0)), 0.f);
    if (last < 0) return levels;
    constexpr float kStep = 1.f / 60.f;
    const float fall = .02f + .7f * smoothing * smoothing; // seconds to a third of the level
    const int steps = smoothing <= 0.f ? 1 : int(3.5f * fall / kStep) + 1;
    for (int step = 0; step < steps; ++step) {
        const double at = audioMs * double(features.rate) / 1000.0 - double(step) * double(kStep) * features.rate;
        if (at < 0.0 && step > 0) break;
        const double place = std::clamp(at, 0.0, double(last));
        const int first = int(place), second = std::min(first + 1, last);
        const float part = float(place - double(first)), left = std::exp(-float(step) * kStep / fall);
        const float* a = &features.bandValues[std::size_t(first) * std::size_t(bands)];
        const float* b = &features.bandValues[std::size_t(second) * std::size_t(bands)];
        for (int band = 0; band < bands; ++band)
            levels[std::size_t(band)] = std::max(levels[std::size_t(band)], (a[band] + (b[band] - a[band]) * part) * left);
    }
    return levels;
}

// One level per bar from left to right, 0 to 1.
std::vector<float> barLevels(const SpectrumElement& spectrum, const VisualizerFeatures& features, double audioMs) {
    const auto bands = ringing(features, audioMs, spectrum.smoothing);
    const float size = float(bands.size());
    const float octaves = std::log(features.highHz / features.lowHz);
    const auto place = [&](float hz) { return std::log(hz / features.lowHz) / octaves * size - .5f; };
    const float low = place(spectrum.lowHz), high = place(spectrum.highHz);
    const auto read = [&](float at) {
        at = std::clamp(at, 0.f, size - 1.f);
        const std::size_t first = std::size_t(at), second = std::min(first + 1, bands.size() - 1);
        const float t = at - float(first), eased = t * t * (3.f - 2.f * t);
        return bands[first] + (bands[second] - bands[first]) * eased;
    };
    std::vector<float> result(std::size_t(spectrum.count), 0.f);
    if (bands.empty()) return result;
    const bool mirrored = spectrum.bass == SpectrumElement::Bass::Center;
    const float each = (high - low) * (mirrored ? 2.f : 1.f) / float(spectrum.count);
    for (int index = 0; index < spectrum.count; ++index) {
        const float x = (float(index) + .5f) / float(spectrum.count);
        const float u = mirrored ? std::abs(2.f * x - 1.f) : spectrum.bass == SpectrumElement::Bass::Left ? x : 1.f - x;
        const float at = low + (high - low) * u;
        float level = read(at);
        // A bar covering several bands shows the loudest of them.
        for (float band = std::ceil(at - each * .5f); band <= at + each * .5f; band += 1.f)
            level = std::max(level, read(band));
        level = std::pow(std::clamp(level, 0.f, 1.f), 1.9f) * spectrum.gain;
        if (spectrum.layout != SpectrumElement::Layout::Ring)
            level *= 1.f - spectrum.taper * (2.f * x - 1.f) * (2.f * x - 1.f);
        result[std::size_t(index)] = std::clamp(level, spectrum.minimum, 1.f);
    }
    return result;
}

// Where the bars stand and how far they reach.
struct Bed {
    SkRect box;
    SpectrumElement::Layout layout;
    SpectrumElement::Direction direction;
    int count = 0;
    SkPoint center{0, 0};
    float radius = 0.f; // of the arc the bars stand on
    float room = 0.f;   // the highest a bar gets on one side
    float step = 0.f;   // from one bar to the next

    Bed(const SpectrumElement& spectrum, const SkRect& rect)
        : box(rect), layout(spectrum.layout), direction(spectrum.direction), count(spectrum.count) {
        const bool both = direction == SpectrumElement::Direction::Both;
        if (layout == SpectrumElement::Layout::Line) {
            room = both ? box.height() * .5f : box.height();
            step = box.width() / float(count);
            return;
        }
        const bool ring = layout == SpectrumElement::Layout::Ring;
        const float outer = ring ? std::min(box.width(), box.height()) * .5f : std::min(box.width() * .5f, box.height());
        center = {box.centerX(), ring ? box.centerY() : box.bottom()};
        radius = outer * (both ? .8f : direction == SpectrumElement::Direction::In ? 1.f : .62f);
        room = outer * (both ? .2f : .38f);
        step = (ring ? 2.f : 1.f) * kPi * radius / float(count);
    }
    struct Post {
        SkPoint foot;
        SkVector up;
        SkPoint at(float height) const { return {foot.x() + up.x() * height, foot.y() + up.y() * height}; }
    };
    Post post(float index) const { // bars stand on whole numbers
        if (layout == SpectrumElement::Layout::Line) {
            const float y = direction == SpectrumElement::Direction::Both ? box.centerY()
                          : direction == SpectrumElement::Direction::Out  ? box.bottom()
                                                                          : box.top();
            return {{box.left() + step * (index + .5f), y},
                    {0.f, direction == SpectrumElement::Direction::In ? 1.f : -1.f}};
        }
        const float turn = (index + .5f) / float(count);
        const float angle = layout == SpectrumElement::Layout::Ring ? kPi * (.5f + 2.f * turn) : kPi * (1.f + turn);
        const float way = direction == SpectrumElement::Direction::In ? -1.f : 1.f;
        const SkVector out{std::cos(angle), std::sin(angle)};
        return {{center.x() + out.x() * radius, center.y() + out.y() * radius}, {out.x() * way, out.y() * way}};
    }
};

struct Figure {
    SkPath path;
    float stroke = 0.f; // 0: filled
    bool round = false;
};

void addQuad(SkPathBuilder& path, const Bed::Post& post, float from, float to, float width) {
    const SkVector side{-post.up.y() * width * .5f, post.up.x() * width * .5f};
    const SkPoint low = post.at(from), high = post.at(to);
    path.moveTo(low.x() - side.x(), low.y() - side.y());
    path.lineTo(high.x() - side.x(), high.y() - side.y());
    path.lineTo(high.x() + side.x(), high.y() + side.y());
    path.lineTo(low.x() + side.x(), low.y() + side.y());
    path.close();
}

// A smooth line through the middles between the points, reaching the first and the last.
void addCurve(SkPathBuilder& path, const std::vector<SkPoint>& points, bool closed, bool start) {
    const auto middle = [](SkPoint a, SkPoint b) { return SkPoint{(a.x() + b.x()) * .5f, (a.y() + b.y()) * .5f}; };
    const std::size_t size = points.size();
    if (closed) {
        path.moveTo(middle(points[size - 1], points[0]));
        for (std::size_t index = 0; index < size; ++index)
            path.quadTo(points[index], middle(points[index], points[(index + 1) % size]));
        path.close();
        return;
    }
    start ? path.moveTo(points[0]) : path.lineTo(points[0]);
    for (std::size_t index = 1; index + 1 < size; ++index)
        path.quadTo(points[index], index + 2 == size ? points[index + 1] : middle(points[index], points[index + 1]));
}

Figure figureOf(const SpectrumElement& spectrum, const Bed& bed, const std::vector<float>& levels) {
    using Shape = SpectrumElement::Shape;
    const bool both = spectrum.direction == SpectrumElement::Direction::Both;
    const bool ring = spectrum.layout == SpectrumElement::Layout::Ring;
    const float width = std::max(bed.step * spectrum.thickness, .6f);
    SkPathBuilder path;
    Figure figure;
    if (spectrum.shape == Shape::Line || spectrum.shape == Shape::Area) {
        std::vector<SkPoint> near, far;
        for (int index = 0; index < bed.count; ++index) {
            const auto post = bed.post(float(index));
            const float height = bed.room * levels[std::size_t(index)];
            far.push_back(post.at(height));
            near.push_back(post.at(both ? -height : 0.f));
        }
        const bool area = spectrum.shape == Shape::Area;
        addCurve(path, far, ring, true);
        if (area && ring) {
            path.setFillType(SkPathFillType::kEvenOdd);
            addCurve(path, near, true, true);
        } else if (area) {
            std::reverse(near.begin(), near.end());
            addCurve(path, near, false, false);
            path.close();
        } else if (both) {
            addCurve(path, near, ring, true);
        }
        figure.path = path.detach();
        figure.stroke = area ? 0.f : std::max(spectrum.thickness * bed.room * (both ? .12f : .06f), 1.f);
        figure.round = true;
        return figure;
    }
    // Segments and dots keep an even distance; very thin ones are spread out rather than counted in hundreds.
    const float pitch = std::max(width * (spectrum.shape == Shape::Dot ? 1.45f : .73f), bed.room / float(kMostPieces));
    for (int index = 0; index < bed.count; ++index) {
        const auto post = bed.post(float(index));
        const float height = bed.room * levels[std::size_t(index)];
        switch (spectrum.shape) {
        case Shape::Pill: {
            const float reach = std::max(height - width * .5f, .01f); // the round end is part of the height
            path.moveTo(post.at(both ? -reach : std::min(width * .5f, reach)));
            path.lineTo(post.at(std::max(reach, both ? 0.f : width * .5f + .01f)));
            break;
        }
        case Shape::Bar:
            addQuad(path, post, both ? -std::max(height, .5f) : 0.f, std::max(height, .5f), width);
            break;
        default: {
            const bool dots = spectrum.shape == Shape::Dot;
            const int pieces = std::max(int((height + (dots && both ? pitch * .5f : 0.f)) / pitch + .5f), 1);
            for (int side = both ? -1 : 1; side <= 1; side += 2) {
                for (int piece = 0; piece < pieces; ++piece) {
                    if (dots) {
                        if (both && side < 0 && piece == 0) continue; // the two halves share the middle one
                        const SkPoint at = post.at(float(side) * (float(piece) * pitch + (both ? 0.f : width * .5f)));
                        path.addCircle(at.x(), at.y(), width * .5f);
                    } else {
                        const float from = (float(piece) + .19f) * pitch;
                        addQuad(path, post, float(side) * from, float(side) * (from + pitch * .62f), width);
                    }
                }
            }
        }
        }
    }
    figure.path = path.detach();
    if (spectrum.shape == Shape::Pill) {
        figure.stroke = width;
        figure.round = true;
    }
    return figure;
}

sk_sp<SkShader> spectrumShader(const SpectrumElement& spectrum, const Bed& bed) {
    using Direction = SpectrumElement::Direction;
    const SkColor4f a = spectrum.a, b = spectrum.b;
    const bool line = spectrum.layout == SpectrumElement::Layout::Line;
    if (spectrum.paint == SpectrumElement::Paint::Along) {
        if (spectrum.layout == SpectrumElement::Layout::Ring) { // a at the bottom, where the ring starts, b at the top
            const SkMatrix turned = SkMatrix::RotateDeg(90.f, bed.center);
            const SkColor4f colors[] = {a, b, a};
            const float stops[] = {0.f, .5f, 1.f};
            return SkShaders::SweepGradient(bed.center, SkGradient({colors, stops, SkTileMode::kClamp}, {}), &turned);
        }
        return linear({bed.box.left(), 0.f}, {bed.box.right(), 0.f}, {a, b}, {0.f, 1.f});
    }
    if (line) {
        const SkPoint top{0.f, bed.box.top()}, bottom{0.f, bed.box.bottom()};
        if (bed.direction == Direction::Both) return linear(bottom, top, {b, a, b}, {0.f, .5f, 1.f});
        return bed.direction == Direction::Out ? linear(bottom, top, {a, b}, {0.f, 1.f})
                                               : linear(top, bottom, {a, b}, {0.f, 1.f});
    }
    const float outer = bed.radius + (bed.direction == Direction::In ? 0.f : bed.room);
    const float foot = bed.radius / outer, inner = (bed.radius - bed.room) / outer;
    if (bed.direction == Direction::Both) return radial(bed.center, outer, {b, a, b}, {inner, foot, 1.f});
    return bed.direction == Direction::Out ? radial(bed.center, outer, {a, b}, {foot, 1.f})
                                           : radial(bed.center, outer, {b, a}, {inner, 1.f});
}

void drawSpectrum(SkCanvas& canvas, const SpectrumElement& spectrum, const VisualizerFeatures& features,
                  double audioMs, float width, float height, float alpha) {
    const SkRect rect = frameRect(spectrum.box, width, height);
    const Bed bed(spectrum, rect);
    const Figure figure = figureOf(spectrum, bed, barLevels(spectrum, features, audioMs));
    const float unit = height / 1080.f, outline = spectrum.outline * 8.f * unit;
    const bool layered = alpha < 1.f && (outline > 0.f || spectrum.glow > 0.f);
    SkAutoCanvasRestore restore(&canvas, true);
    // Overlapping layers must fade as one picture, not each on its own.
    if (layered) canvas.saveLayerAlphaf(nullptr, alpha);
    canvas.rotate(spectrum.rotation, rect.centerX(), rect.centerY());
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeCap(figure.round ? SkPaint::kRound_Cap : SkPaint::kButt_Cap);
    if (outline > 0.f) {
        SkPaint edge = paint;
        edge.setStyle(figure.stroke > 0.f ? SkPaint::kStroke_Style : SkPaint::kStrokeAndFill_Style);
        edge.setStrokeWidth(figure.stroke + 2.f * outline);
        edge.setColor4f(spectrum.outlineColor);
        canvas.drawPath(figure.path, edge);
    }
    paint.setStyle(figure.stroke > 0.f ? SkPaint::kStroke_Style : SkPaint::kFill_Style);
    paint.setStrokeWidth(figure.stroke);
    paint.setColor4f(spectrum.a);
    if (spectrum.paint != SpectrumElement::Paint::Solid) {
        paint.setShader(spectrumShader(spectrum, bed));
        paint.setColor4f({0, 0, 0, 1});
    }
    if (spectrum.glow > 0.f) {
        SkPaint glow = paint;
        glow.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, std::max(spectrum.glow * 18.f * unit, .5f)));
        canvas.drawPath(figure.path, glow);
        canvas.drawPath(figure.path, glow); // thin bars alone leave only a breath of light
    }
    if (!layered) paint.setAlphaf(alpha);
    canvas.drawPath(figure.path, paint);
}

// ------------------------------------------------------------------ progress

std::string clockText(int seconds, bool hours) {
    const auto two = [](int value) { return std::string{char('0' + value / 10), char('0' + value % 10)}; };
    return hours ? std::to_string(seconds / 3600) + ":" + two(seconds / 60 % 60) + ":" + two(seconds % 60)
                 : std::to_string(seconds / 60) + ":" + two(seconds % 60);
}

// Digits all as wide as the widest one, so that the time does not jitter.
class Clock {
public:
    Clock(const SongInfo& info, float size) : info_(info), k_(size / SongInfo::kEm), size_(size) {
        for (int index = 0; index < 10; ++index) digit_ = std::max(digit_, info.clock[std::size_t(index)].width);
    }
    float width(const std::string& text) const {
        float sum = 0.f;
        for (const char c : text) sum += k_ * room(c);
        return sum;
    }
    void draw(SkCanvas& canvas, const std::string& text, float left, float middle, const SkPaint& paint) const {
        for (const char c : text) {
            if (c == '-') { // not one of the glyphs the scene carries
                const float w = k_ * room(c), h = std::max(size_ * .07f, 1.f);
                canvas.drawRect(SkRect::MakeXYWH(left + w * .12f, middle - h * .5f, w * .7f, h), paint);
            } else {
                const auto& glyph = info_.clock[c == ':' ? 10u : std::size_t(c - '0')];
                SkMatrix place = SkMatrix::Translate(left + k_ * .5f * (room(c) - glyph.width), middle + size_ * .35f);
                place.preScale(k_, k_);
                canvas.drawPath(glyph.path.makeTransform(place), paint);
            }
            left += k_ * room(c);
        }
    }

private:
    float room(char c) const { return c == ':' ? info_.clock[10].width : c == '-' ? digit_ * .8f : digit_; }
    const SongInfo& info_;
    float k_, size_, digit_ = 0.f;
};

SkPath markerPath(ProgressElement::Marker marker, SkPoint at, float r) {
    using Marker = ProgressElement::Marker;
    SkPathBuilder path;
    switch (marker) {
    case Marker::Flower:
        for (int petal = 0; petal < 5; ++petal) {
            const SkPoint middle = polar(at, r * .56f, -kPi * .5f + float(petal) * kPi * .4f);
            path.addCircle(middle.x(), middle.y(), r * .44f);
        }
        path.addCircle(at.x(), at.y(), r * .4f);
        break;
    case Marker::Dot:
        path.addCircle(at.x(), at.y(), r * .78f);
        break;
    case Marker::Diamond:
        for (int corner = 0; corner < 4; ++corner) {
            const SkPoint point = polar(at, r, float(corner) * kPi * .5f);
            corner == 0 ? path.moveTo(point) : path.lineTo(point);
        }
        path.close();
        break;
    case Marker::Bar:
        path.addRRect(SkRRect::MakeRectXY(SkRect::MakeXYWH(at.x() - r * .16f, at.y() - r * 1.1f, r * .32f, r * 2.2f),
                                          r * .16f, r * .16f));
        break;
    case Marker::Heart: {
        const auto to = [&](float x, float y) { return SkPoint{at.x() + x * r, at.y() + y * r}; };
        path.moveTo(to(0.f, .92f));
        path.cubicTo(to(-1.55f, -.1f), to(-.85f, -1.2f), to(0.f, -.42f));
        path.cubicTo(to(.85f, -1.2f), to(1.55f, -.1f), to(0.f, .92f));
        path.close();
        break;
    }
    case Marker::Star:
        for (int corner = 0; corner < 10; ++corner) {
            const SkPoint point = polar(at, corner % 2 ? r * .46f : r * 1.08f, -kPi * .5f + float(corner) * kPi * .2f);
            corner == 0 ? path.moveTo(point) : path.lineTo(point);
        }
        path.close();
        break;
    case Marker::None:
        break;
    }
    return path.detach();
}

// A printed transport row, part of the progress element. The pause bars are
// cut out so the project background shows through, even on a moving picture.
void drawTransport(SkCanvas& canvas, const SkRect& box, SkColor4f color, float alpha) {
    const float r = std::min(box.height() * .245f, box.width() * .064f);
    if (r <= 0.f) return;
    SkAutoCanvasRestore save(&canvas, true);
    canvas.translate(box.centerX(), box.top() + box.height() * .715f);
    canvas.scale(r, r);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setColor4f(withAlpha(color, alpha));
    SkPathBuilder pause;
    pause.setFillType(SkPathFillType::kEvenOdd);
    pause.addCircle(0, 0, 1);
    for (float x : {-.23f, .23f})
        pause.addRRect(SkRRect::MakeRectXY(SkRect::MakeXYWH(x - .11f, -.43f, .22f, .86f), .055f, .055f));
    canvas.drawPath(pause.detach(), paint);
    for (float direction : {-1.f, 1.f}) {
        SkAutoCanvasRestore side(&canvas, true);
        canvas.scale(direction, 1);
        SkPathBuilder skip;
        skip.moveTo(2.68f, -.48f).lineTo(3.4f, 0).lineTo(2.68f, .48f).close();
        skip.addRRect(SkRRect::MakeRectXY(SkRect::MakeXYWH(3.4f, -.47f, .15f, .94f), .05f, .05f));
        canvas.drawPath(skip.detach(), paint);
    }
    paint.setColor4f(withAlpha(color, .82f * alpha));
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeWidth(.11f);
    SkPathBuilder shuffle;
    shuffle.moveTo(-6.36f, .28f).cubicTo(-5.88f, .28f, -5.94f, -.28f, -5.46f, -.28f)
           .moveTo(-6.36f, -.28f).quadTo(-6.15f, -.28f, -6.04f, -.13f)
           .moveTo(-5.79f, .13f).quadTo(-5.69f, .28f, -5.46f, .28f);
    for (float y : {-.28f, .28f})
        shuffle.moveTo(-5.6f, y - .14f).lineTo(-5.45f, y).lineTo(-5.6f, y + .14f);
    canvas.drawPath(shuffle.detach(), paint);
    for (int side = 0; side < 2; ++side) {
        SkPathBuilder repeat;
        repeat.moveTo(5.48f, .11f).lineTo(5.48f, -.08f).quadTo(5.48f, -.29f, 5.69f, -.29f)
              .lineTo(6.19f, -.29f).moveTo(6.04f, -.44f).lineTo(6.19f, -.29f).lineTo(6.04f, -.14f);
        canvas.drawPath(repeat.detach(), paint);
        canvas.rotate(180.f, 5.92f, 0);
    }
}

void drawProgress(SkCanvas& canvas, const ProgressElement& progress, const AudioVisualizer& visualizer, int tMs,
                  float width, float height, float alpha) {
    SkRect box = frameRect(progress.box, width, height);
    if (progress.controls) {
        drawTransport(canvas, box, progress.rest, alpha);
        box.fBottom = box.top() + box.height() / 3.f;
    }
    const float middle = box.centerY(), size = std::min(box.height() * .72f, box.width() * .07f);
    SkPaint paint;
    paint.setAntiAlias(true);
    float left = box.left(), right = box.right();
    if (progress.time != ProgressElement::Time::None && visualizer.info) {
        const int total = std::max(visualizer.endMs - visualizer.startMs, 0) / 1000;
        const int now = std::clamp((tMs - visualizer.startMs) / 1000, 0, total);
        const bool hours = total >= 3600, remaining = progress.time == ProgressElement::Time::Remaining;
        const Clock clock(*visualizer.info, size);
        const std::string end = remaining ? "-" + clockText(total - now, hours) : clockText(total, hours);
        const float room = clock.width((remaining ? "-" : "") + clockText(total, hours)) + size * .6f;
        paint.setColor4f(withAlpha(progress.rest, alpha));
        clock.draw(canvas, clockText(now, hours), left, middle, paint);
        clock.draw(canvas, end, right - clock.width(end), middle, paint);
        left += room;
        right -= room;
    }
    const float line = std::max(box.height() * progress.thickness * .33f, 1.f);
    left += line * .5f; // the round ends stay within the box
    right -= line * .5f;
    if (right <= left) return;
    const float head = left + (right - left) * progressAt(visualizer, tMs);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(line);
    paint.setColor4f(withAlpha(progress.rest, .38f * alpha));
    canvas.drawLine(left, middle, right, middle, paint);
    paint.setColor4f(withAlpha(progress.played, alpha));
    canvas.drawLine(left, middle, head, middle, paint);
    if (progress.marker == ProgressElement::Marker::None) return;
    const float r = std::max(box.height() * .36f, line * .9f);
    paint.setStyle(SkPaint::kFill_Style);
    canvas.drawPath(markerPath(progress.marker, {head, middle}, r), paint);
    if (progress.marker == ProgressElement::Marker::Flower) {
        paint.setColor4f(withAlpha(mix(progress.played, {1, 1, 1, 1}, .8f), alpha));
        canvas.drawCircle(head, middle, r * .24f, paint);
    }
}

// ------------------------------------------------------------------ cover and title

// Apply the shadow to the finished alpha silhouette, in screen space even for rotated images.
template <class Artwork>
void saveArtwork(SkCanvas& canvas, const Artwork& art, float unit, float alpha, const SkRect* bounds) {
    SkPaint layer;
    if (art.shadowStrength > 0.f) {
        const float sigma = .5f * art.shadowBlur * unit;
        layer.setImageFilter(SkImageFilters::DropShadow(0.f, art.shadowOffset * unit, sigma, sigma,
                                                        SkColor4f{0, 0, 0, art.shadowStrength}, nullptr, nullptr));
    }
    if (art.brightness != 1.f) {
        SkColorMatrix gain;
        gain.setScale(art.brightness, art.brightness, art.brightness);
        layer.setColorFilter(SkColorFilters::Matrix(gain));
    }
    layer.setAlphaf(alpha);
    canvas.saveLayer(bounds, &layer);
}

void drawPicture(SkCanvas& canvas, const ImageElement& art, float width, float height, float alpha) {
    const SkRect box = frameRect(art.box, width, height);
    SkAutoCanvasRestore restore(&canvas, true);
    if (art.shadowStrength > 0.f || art.brightness != 1.f) {
        const auto bounds = SkMatrix::RotateDeg(art.rotation, box.center()).mapRect(box).makeOutset(2.f, 2.f);
        saveArtwork(canvas, art, box.height() / 400.f, alpha, &bounds);
        alpha = 1.f;
    }
    canvas.rotate(art.rotation, box.centerX(), box.centerY());
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setAlphaf(alpha);
    canvas.drawImageRect(art.image.get(), box, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear), &paint);
}

void drawCoverElement(SkCanvas& canvas, const CoverElement& cover, const AudioVisualizer& visualizer, int tMs,
                      float width, float height, float alpha) {
    const SkRect box = frameRect(cover.box, width, height);
    using Shape = CoverElement::Shape;
    const bool playerArt = cover.shape != Shape::Circle && cover.shape != Shape::Rounded && cover.shape != Shape::Square;
    if (!playerArt && !visualizer.cover) return;
    const float unit = std::min(box.width() / player::objectWidth(cover.shape), box.height() / 400.f);
    if (unit <= 0.f || alpha <= 0.f) return;

    SkAutoCanvasRestore restore(&canvas, true);
    if (cover.shadowStrength > 0.f || cover.brightness != 1.f) {
        // Edge strokes, e.g. the fan's outer arc, can extend past the nominal artwork box.
        // Only bound the input. Skia expands the output for the offset and blur.
        const float pad = 4.f * unit + 2.f;
        const auto bounds = box.makeOutset(pad, pad);
        saveArtwork(canvas, cover, unit, alpha, &bounds);
        alpha = 1.f;
    } else if (alpha < 1.f && (playerArt || cover.border > 0.f)) {
        canvas.saveLayerAlphaf(playerArt ? &box : nullptr, alpha);
        alpha = 1.f;
    }
    if (playerArt) {
        drawPlayerCover(canvas, cover, visualizer, tMs, box, unit);
        return;
    }
    const float r = std::min(box.width(), box.height()) * .5f;
    if (r <= 1.f) return;
    const SkImage& image = *visualizer.cover;
    const bool circle = cover.shape == CoverElement::Shape::Circle;
    canvas.translate(box.centerX(), box.centerY());
    if (circle && cover.spin) canvas.rotate(std::fmod(float(tMs - visualizer.startMs) / 1000.f / kSpinSeconds, 1.f) * 360.f);
    const float corner = circle ? r : cover.shape == CoverElement::Shape::Rounded ? r * .18f : 0.f;
    const SkRRect outline = SkRRect::MakeRectXY(SkRect::MakeLTRB(-r, -r, r, r), corner, corner);
    // The shorter side spans the shape, the longer one is cropped evenly.
    const float side = float(std::min(image.width(), image.height())), k = 2.f * r / side;
    SkMatrix place = SkMatrix::Scale(k, k);
    place.preTranslate(-float(image.width()) * .5f, -float(image.height()) * .5f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setAlphaf(alpha);
    paint.setShader(image.makeShader(SkTileMode::kClamp, SkTileMode::kClamp,
                                     SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear), &place));
    if (cover.border <= 0.f) {
        canvas.drawRRect(outline, paint);
        return;
    }
    const float thick = std::max(cover.border * r * .16f, 1.f);
    SkRRect middle = outline; // of the border: the picture ends under it, not beside it
    middle.inset(thick * .5f, thick * .5f);
    canvas.drawRRect(middle, paint);
    SkPaint rim;
    rim.setAntiAlias(true);
    rim.setStyle(SkPaint::kStroke_Style);
    rim.setStrokeWidth(thick);
    rim.setColor4f(cover.borderColor);
    canvas.drawRRect(middle, rim);
}

void drawTitle(SkCanvas& canvas, const TitleElement& title, const SongInfo& info, float width, float height, float alpha) {
    const SkRect box = frameRect(title.box, width, height);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setColor4f(withAlpha(title.color, alpha));
    const auto row = [&](const SongInfo::Text& words, float middle, float size) {
        if (words.path.isEmpty()) return;
        size *= std::min(1.f, box.width() / std::max(words.width * size / SongInfo::kEm, 1.f));
        const float k = size / SongInfo::kEm, spare = box.width() - words.width * k;
        const float share = title.align == TitleElement::Align::Left ? 0.f : title.align == TitleElement::Align::Right ? 1.f : .5f;
        SkMatrix place = SkMatrix::Translate(box.left() + spare * share, middle + size * .36f);
        place.preScale(k, k);
        canvas.drawPath(words.path.makeTransform(place), paint);
    };
    const bool two = !info.title.path.isEmpty() && !info.artist.path.isEmpty();
    row(info.title, two ? box.top() + box.height() * .33f : box.centerY(), box.height() * (two ? .54f : .72f));
    row(info.artist, two ? box.top() + box.height() * .82f : box.centerY(), box.height() * (two ? .3f : .5f));
}
} // namespace

void drawElements(SkCanvas& canvas, const AudioVisualizer& visualizer, int tMs, float width, float height,
                  float originalAlpha, const AudioVisualizer::DrawSong& song) {
    const VisualizerElements& elements = *visualizer.elements;
    using Kind = VisualizerLayer::Kind;
    const auto draw = [&](Kind kind, float alpha, const ImageElement* picture = nullptr) {
        if (alpha <= 0.f) return;
        switch (kind) {
        case Kind::Cover:
            if (elements.cover)
                drawCoverElement(canvas, *elements.cover, visualizer, tMs, width, height, alpha * elements.cover->opacity);
            break;
        case Kind::Title:
            if (elements.title && visualizer.info)
                drawTitle(canvas, *elements.title, *visualizer.info, width, height, alpha * elements.title->opacity);
            else if (song) song(alpha);
            break;
        case Kind::Progress:
            if (elements.progress)
                drawProgress(canvas, *elements.progress, visualizer, tMs, width, height, alpha * elements.progress->opacity);
            break;
        case Kind::Spectrum:
            if (elements.spectrum)
                drawSpectrum(canvas, *elements.spectrum, *visualizer.features, double(tMs - visualizer.startMs),
                             width, height, alpha * elements.spectrum->opacity);
            break;
        case Kind::Image:
            if (picture) drawPicture(canvas, *picture, width, height, alpha * picture->opacity);
            break;
        }
    };
    if (elements.layers.empty()) {
        for (const auto kind : {Kind::Cover, Kind::Title, Kind::Progress, Kind::Spectrum})
            draw(kind, originalAlpha);
        return;
    }
    for (const auto& layer : elements.layers) {
        float alpha = 0.f;
        for (const auto& window : layer.windows) {
            if (tMs < window.startMs || tMs >= window.endMs) continue;
            const float head = window.fadeInMs ? float(tMs - window.startMs) / window.fadeInMs : 1.f;
            const float tail = window.fadeOutMs ? float(window.endMs - tMs) / window.fadeOutMs : 1.f;
            alpha = std::max(alpha, std::min({1.f, head, tail}));
        }
        draw(layer.kind, alpha, layer.picture ? &*layer.picture : nullptr);
    }
}
} // namespace subtitle::skia::viz
