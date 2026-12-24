#include "visualizer_kit.h"
#include "post_filter.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkSamplingOptions.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkMaskFilter.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>
#include <array>
#include <optional>

namespace subtitle::skia::viz {

SkColor4f turnHue(SkColor4f color, float degrees) {
    const float high = std::max({color.fR, color.fG, color.fB}), low = std::min({color.fR, color.fG, color.fB});
    const float range = high - low;
    if (range <= 1e-5f) return color;
    float hue = high == color.fR   ? std::fmod((color.fG - color.fB) / range + 6.f, 6.f)
                : high == color.fG ? (color.fB - color.fR) / range + 2.f
                                   : (color.fR - color.fG) / range + 4.f;
    SkColor4f turned = hsv(hue * 60.f + degrees, range / high, high);
    turned.fA = color.fA;
    return turned;
}

SkColor4f rgb(std::uint32_t value, float alpha) {
    return {float((value >> 16) & 0xff) / 255.f, float((value >> 8) & 0xff) / 255.f, float(value & 0xff) / 255.f,
            alpha};
}

SkColor4f withAlpha(SkColor4f color, float alpha) {
    color.fA = std::clamp(alpha, 0.f, 1.f);
    return color;
}

SkColor4f mix(SkColor4f a, SkColor4f b, float t) {
    return {a.fR + (b.fR - a.fR) * t, a.fG + (b.fG - a.fG) * t, a.fB + (b.fB - a.fB) * t, a.fA + (b.fA - a.fA) * t};
}

sk_sp<SkShader> radial(SkPoint center, float radius, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops, const SkMatrix* local) {
    const std::vector<SkColor4f> c(colors);
    const std::vector<float> p(stops);
    const SkGradient gradient({c, p, SkTileMode::kClamp}, SkGradient::Interpolation{});
    return SkShaders::RadialGradient(center, std::max(radius, 1.f), gradient, local);
}

sk_sp<SkShader> linear(SkPoint from, SkPoint to, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops) {
    const std::vector<SkColor4f> c(colors);
    const std::vector<float> p(stops);
    const SkGradient gradient({c, p, SkTileMode::kClamp}, SkGradient::Interpolation{});
    const SkPoint points[2] = {from, to};
    return SkShaders::LinearGradient(points, gradient);
}

float hash01(std::uint32_t index, std::uint32_t salt) {
    return krok::subtitle::native::effects::fxUnitHash(index, salt);
}

float smoothNoise(double t, std::uint32_t seed) {
    // Three incommensurate sines: smooth, never visibly periodic, cheap.
    const double a = double(hash01(seed, 0x51u)) * 6.2831853, b = double(hash01(seed, 0x52u)) * 6.2831853,
                 c = double(hash01(seed, 0x53u)) * 6.2831853;
    return float(.5 * std::sin(t + a) + .3 * std::sin(t * 1.731 + b) + .2 * std::sin(t * 2.417 + c));
}

float amplitudeAt(const VisualizerFeatures& features, double audioMs) {
    const auto& curve = features.amplitude;
    const double position = audioMs * double(features.rate) / 1000.0;
    if (curve.empty() || position < 0.0) return 0.f;
    const std::size_t first = std::min(std::size_t(position), curve.size() - 1);
    const std::size_t second = std::min(first + 1, curve.size() - 1);
    return curve[first] + (curve[second] - curve[first]) * std::min(float(position - double(first)), 1.f);
}

float energyAt(const VisualizerFeatures& features, double audioMs) {
    if (features.energy.empty()) return 0.f;
    const double at = std::clamp(audioMs * double(features.rate) / 1000.0, 0.0, double(features.energy.size() - 1));
    return features.energy[std::size_t(at)]; // changes over seconds: no need to interpolate
}

Rhythm rhythmAt(const VisualizerFeatures& features, double audioMs) {
    Rhythm rhythm;
    rhythm.energy = energyAt(features, audioMs);
    const float now = float(audioMs / 1000.0);
    for (const VisualizerBeat& beat : features.beats) {
        const float since = now - beat.seconds;
        if (since < -.16f) break;
        const float weight = beat.strength * (beat.bar ? 1.f : .8f);
        if (since < 0.f) {
            const float near = 1.f + since / .16f;
            rhythm.inhale = std::max(rhythm.inhale, weight * near * near);
            continue;
        }
        // The step overshoots its notch slightly and settles.
        const float x = std::min(since / .34f, 1.f) - 1.f;
        rhythm.turns += 1.f + 2.2f * x * x * x + 1.2f * x * x;
        rhythm.inhale = std::max(rhythm.inhale, weight * (1.f - since / .05f));
        rhythm.punch = std::max(rhythm.punch, weight * std::min(since / .025f, 1.f) * std::exp(-since / .15f));
    }
    rhythm.punch *= .4f + .6f * rhythm.energy;
    rhythm.inhale *= .4f + .6f * rhythm.energy;
    return rhythm;
}

int beatsPerBar(const VisualizerFeatures& features) {
    std::vector<int> lengths;
    int last = -1;
    for (int i = 0; i < int(features.beats.size()); ++i) {
        if (!features.beats[std::size_t(i)].bar) continue;
        if (last >= 0) lengths.push_back(i - last);
        last = i;
    }
    if (lengths.empty()) return 4;
    // A pause can cut a bar short; most of them are whole.
    std::nth_element(lengths.begin(), lengths.begin() + std::ptrdiff_t(lengths.size() / 2), lengths.end());
    return std::clamp(lengths[lengths.size() / 2], 2, 6);
}

std::vector<Strike> strikes(const VisualizerFeatures& features, int parts, int division, float until) {
    std::vector<Strike> out;
    float target = 0.f;
    for (std::size_t i = 0; i < features.beats.size() && features.beats[i].seconds <= until; ++i) {
        const VisualizerBeat& beat = features.beats[i];
        target = beat.bar ? std::floor(target + 1.f - 1e-3f) : target + 1.f / float(parts);
        out.push_back({beat.seconds, target, beat.bar, true});
        if (division < 2 || i + 1 >= features.beats.size()) continue;
        const float step = (features.beats[i + 1].seconds - beat.seconds) / float(division);
        for (int k = 1; k < division && beat.seconds + step * float(k) <= until && step < 1.f; ++k) {
            target += 1.f / float(parts);
            out.push_back({beat.seconds + step * float(k), target, false, false});
        }
    }
    return out;
}

NoteMap::NoteMap(const VisualizerFeatures& features, int count, float lowHz, float highHz)
    : count_(count), low_(lowHz), high_(highHz), notes_(source(features.spectrum)), struck_(source(features.snap)) {}

NoteMap::Source NoteMap::source(const LinearSpectrum& spectrum) const {
    Source source;
    const auto& hz = spectrum.hz;
    if (hz.size() < 2 || spectrum.peaks.size() != hz.size()) return source;
    source.spectrum = &spectrum;
    std::vector<float> peaks(std::size_t(count_), 0.f);
    for (int band = 0; band < count_; ++band) {
        for (int k = -2; k <= 2; ++k) {
            const float f = low_ * std::pow(high_ / low_, (float(band) + .25f * float(k)) / float(count_ - 1));
            const auto next = std::upper_bound(hz.begin(), hz.end(), f);
            const std::size_t j = std::clamp(std::size_t(next - hz.begin()), std::size_t(1), hz.size() - 1);
            const float share = std::clamp((f - hz[j - 1]) / std::max(hz[j] - hz[j - 1], 1e-3f), 0.f, 1.f);
            source.bin.push_back(j - 1);
            source.share.push_back(share);
            peaks[std::size_t(band)] = std::max(peaks[std::size_t(band)],
                                                spectrum.peaks[j - 1] + (spectrum.peaks[j] - spectrum.peaks[j - 1]) * share);
        }
    }
    const float loudest = std::max(*std::max_element(peaks.begin(), peaks.end()), .01f);
    for (const float peak : peaks)
        source.gain.push_back(1.f / (std::pow(std::max(peak, .02f * loudest), .75f) * std::pow(loudest, .25f)));
    return source;
}

void NoteMap::read(const Source& source, double audioMs, std::vector<float>& out) const {
    out.assign(std::size_t(count_), 0.f);
    if (!source.spectrum) return;
    const auto values = spectrumAt(*source.spectrum, audioMs);
    if (values.size() != source.spectrum->hz.size()) return;
    for (std::size_t i = 0; i < source.bin.size(); ++i) {
        const float v = values[source.bin[i]] + (values[source.bin[i] + 1] - values[source.bin[i]]) * source.share[i];
        out[i / 5] = std::max(out[i / 5], v * source.gain[i / 5]);
    }
}

// The slow spectrum tells neighbouring notes apart, the fast one tells when they are struck: a
// band needs both. Above the slow one's range the fast one has to do.
std::vector<float> NoteMap::at(double audioMs, int hold) const {
    std::vector<float> out(std::size_t(count_), 0.f), notes, struck, ordered;
    const float top = notes_.spectrum ? notes_.spectrum->hz.back() : 0.f;
    for (int back = 0; back < hold; ++back) {
        if (audioMs - 28.0 * back < 0.0) break;
        read(notes_, audioMs - 28.0 * back, notes);
        read(struck_, audioMs - 28.0 * back + 50.0, struck);
        for (int band = 0; band < count_; ++band) {
            const std::size_t i = std::size_t(band);
            const bool above = low_ * std::pow(high_ / low_, float(band) / float(count_ - 1)) > top;
            notes[i] = above ? struck[i] : std::sqrt(notes[i] * struck[i]);
        }
        ordered = notes;
        std::nth_element(ordered.begin(), ordered.begin() + count_ / 2, ordered.end());
        const float floor = 1.1f * ordered[std::size_t(count_ / 2)];
        const float fallen = std::exp(-.35f * float(back));
        for (std::size_t i = 0; i < out.size(); ++i)
            out[i] = std::max(out[i], fallen * std::min(std::pow(std::max(notes[i] - floor, 0.f), 1.15f) * 1.25f, 1.1f));
    }
    return out;
}

Stage stageFor(const AudioVisualizer& visualizer, SkPoint anchor, float width, float height) {
    Stage stage;
    stage.visible = SkRect::MakeWH(width, height);
    stage.corners = {SkPoint{0, 0}, SkPoint{width, 0}, SkPoint{width, height}, SkPoint{0, height}};
    stage.moved = visualizer.offsetX != 0.f || visualizer.offsetY != 0.f || visualizer.scale != 1.f ||
                  visualizer.rotation != 0.f || visualizer.mirror || visualizer.flip;
    if (!stage.moved) return stage;
    stage.matrix = SkMatrix::Translate(anchor.x() + visualizer.offsetX * width, anchor.y() + visualizer.offsetY * height);
    stage.matrix.preRotate(visualizer.rotation);
    stage.matrix.preScale(visualizer.mirror ? -visualizer.scale : visualizer.scale,
                          visualizer.flip ? -visualizer.scale : visualizer.scale);
    stage.matrix.preTranslate(-anchor.x(), -anchor.y());
    if (const auto back = stage.matrix.invert()) {
        stage.visible = back->mapRect(stage.visible);
        for (SkPoint& corner : stage.corners) corner = back->mapPoint(corner);
    }
    return stage;
}

SkMatrix groundMatrix(const AudioVisualizer& visualizer, float width, float height) {
    if (visualizer.rotation == 0.f && !visualizer.flip) return SkMatrix();
    const float angle = visualizer.rotation * kPi / 180.f;
    const float across = std::abs(std::cos(angle)), along = std::abs(std::sin(angle));
    const float tall = (across * height + along * width) / height;
    SkMatrix ground = SkMatrix::Translate(width * .5f, height * .5f);
    ground.preRotate(visualizer.rotation);
    ground.preScale((across * width + along * height) / width, visualizer.flip ? -tall : tall);
    ground.preTranslate(-width * .5f, -height * .5f);
    return ground;
}

float groundHeight(const SkMatrix& ground, SkPoint point) {
    const auto back = ground.invert();
    return back ? back->mapPoint(point).y() : point.y();
}

float Stage::reach(SkPoint center, float least) const {
    if (!moved) return least;
    for (const SkPoint& corner : corners) least = std::max(least, SkPoint::Distance(corner, center));
    return least;
}

PulsePalette pulsePalette(const AudioVisualizer& visualizer, const PulsePalette& own) {
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: {
        const auto& [main, accent, ground] = visualizer.custom;
        return {main, accent, ground, mix(ground, SkColor4f{0, 0, 0, 1}, .72f)};
    }
    case VisualizerScheme::Default: return own;
    case VisualizerScheme::Gold: return {rgb(0xffa51f), rgb(0xff3d14), rgb(0x3a1c10), rgb(0x0a0503)};
    case VisualizerScheme::Emerald: return {rgb(0x2dffa6), rgb(0x18a8ff), rgb(0x0c3338), rgb(0x03090b)};
    case VisualizerScheme::Ruby: return {rgb(0xff9a3c), rgb(0xff2a6d), rgb(0x3b1030), rgb(0x0b040b)};
    case VisualizerScheme::Violet: return {rgb(0xb06bff), rgb(0x3f7bff), rgb(0x24144e), rgb(0x070410)};
    case VisualizerScheme::Rose: return {rgb(0xff6ec7), rgb(0xff9f7a), rgb(0x42163a), rgb(0x0d050d)};
    }
    return own;
}

SkPoint polar(SkPoint center, float radius, float angle) {
    return {center.x() + std::cos(angle) * radius, center.y() + std::sin(angle) * radius};
}

namespace {
std::vector<float> spectrumRow(const LinearSpectrum& source, const std::vector<float>& values, float low, float high,
                               int count, float width, float referenceLow, float referenceHigh) {
    std::vector<float> out(static_cast<std::size_t>(std::max(count, 1)), 0.f);
    const std::vector<float>& hz = source.hz;
    const std::vector<float>& peaks = source.peaks;
    if (hz.size() < 2 || values.size() != hz.size()) return out;
    float loudest = 0.f;
    for (std::size_t bin = 0; bin < hz.size(); ++bin)
        if (hz[bin] >= referenceLow - 2.f && hz[bin] <= referenceHigh + 2.f) loudest = std::max(loudest, peaks[bin]);
    // A range that is all but silent beside the rest of the song is not blown up to full height.
    const float gain = 1.f / std::max(loudest, .01f);
    const auto level = [&](float f) {
        const auto next = std::upper_bound(hz.begin(), hz.end(), f);
        if (next == hz.begin()) return values.front();
        if (next == hz.end()) return values.back();
        const std::size_t j = std::size_t(next - hz.begin());
        const float t = (f - hz[j - 1]) / std::max(hz[j] - hz[j - 1], 1e-3f);
        return values[j - 1] + (values[j] - values[j - 1]) * t;
    };
    for (std::size_t i = 0; i < out.size(); ++i) {
        const float f = out.size() == 1 ? .5f * (low + high) : low + (high - low) * float(i) / float(out.size() - 1);
        if (width <= 0.f) {
            out[i] = gain * level(f);
            continue;
        }
        float energy = 0.f;
        for (int k = -2; k <= 2; ++k) {
            const float v = level(f + width * .25f * float(k));
            energy += v * v;
        }
        out[i] = gain * std::sqrt(energy / 5.f);
    }
    return out;
}
} // namespace

std::vector<float> linearRow(const VisualizerFrame& frame, float low, float high, int count, float width) {
    if (!frame.features) return std::vector<float>(static_cast<std::size_t>(std::max(count, 1)), 0.f);
    return spectrumRow(frame.features->spectrum, frame.spectrum, low, high, count, width, low, high);
}

std::vector<float> snapRow(const VisualizerFrame& frame, float low, float high, int count) {
    if (!frame.features) return std::vector<float>(static_cast<std::size_t>(std::max(count, 1)), 0.f);
    return spectrumRow(frame.features->snap, frame.snap, low, high, count, 0.f, 100.f, 1000.f);
}

namespace {
// `at(position, offset)` maps 0..1 along the base and a signed distance from it to the canvas.
template <typename At>
SkPath spectrumPath(const VisualizerFrame& frame, const SpectrumRing& ring, At&& at, bool closed = false) {
    const std::vector<float> levels = snapRow(frame, ring.low, ring.high, ring.count);
    const int count = int(levels.size());
    const float step = 1.f / float(std::max(closed ? count : count - 1, 1));
    SkPathBuilder path;
    if (ring.style == SpectrumRing::Style::Line && ring.outside && ring.inside) {
        // One line across both sides swings from one to the other, band by band.
        for (int i = 0; i < count; ++i) {
            const SkPoint tip = at(float(i) * step, (i % 2 ? -1.f : 1.f) * ring.height * levels[std::size_t(i)]);
            i == 0 ? path.moveTo(tip) : path.lineTo(tip);
        }
        if (closed) path.close();
        return path.detach();
    }
    for (const float side : {1.f, -1.f}) {
        if (side > 0.f ? !ring.outside : !ring.inside) continue;
        for (int i = 0; i < count; ++i) {
            const SkPoint tip = at(float(i) * step, side * ring.height * levels[std::size_t(i)]);
            if (ring.style == SpectrumRing::Style::Line) {
                i == 0 ? path.moveTo(tip) : path.lineTo(tip);
                continue;
            }
            path.moveTo(ring.style == SpectrumRing::Style::Bars ? at(float(i) * step, 0.f) : tip);
            path.lineTo(tip.x() + .01f, tip.y()); // never empty, so round caps always draw
        }
        if (closed && ring.style == SpectrumRing::Style::Line) path.close();
    }
    return path.detach();
}
} // namespace

SkPath spectrumRing(const VisualizerFrame& frame, const SpectrumRing& ring, SkPoint center) {
    return spectrumPath(frame, ring, [&](float t, float offset) {
        return polar(center, std::max(ring.radius + offset, 0.f), ring.start - t * 2.f * kPi);
    }, true);
}

SkPath spectrumLine(const VisualizerFrame& frame, const SpectrumRing& ring, float left, float right, float y) {
    return spectrumPath(frame, ring, [&](float t, float offset) {
        return SkPoint{left + (right - left) * t, y - offset};
    });
}

void drawFourColors(SkCanvas& canvas, const ColorPoint (&points)[4], float width, float height, float alpha,
                    float brightness) {
    // Far too smooth to need a colour per pixel: a coarse grid, stretched.
    constexpr int kColumns = 48, kRows = 27;
    SkBitmap grid;
    if (!grid.tryAllocPixels(SkImageInfo::Make(kColumns, kRows, kRGBA_F32_SkColorType, kPremul_SkAlphaType))) return;
    for (int row = 0; row < kRows; ++row) {
        for (int column = 0; column < kColumns; ++column) {
            const SkPoint p{(float(column) + .5f) * width / float(kColumns), (float(row) + .5f) * height / float(kRows)};
            float total = 0.f, sum[3] = {};
            for (const ColorPoint& point : points) {
                const float distance = SkPoint::Distance(p, point.at) / height;
                const float weight = 1.f / (1e-4f + distance * distance);
                total += weight;
                sum[0] += weight * point.color.fR;
                sum[1] += weight * point.color.fG;
                sum[2] += weight * point.color.fB;
            }
            auto* cell = static_cast<float*>(grid.getAddr(column, row));
            for (int channel = 0; channel < 3; ++channel) cell[channel] = brightness * sum[channel] / total;
            cell[3] = 1.f;
        }
    }
    grid.setImmutable();
    SkPaint paint;
    paint.setAlphaf(alpha);
    // Half a cell in from the edges is where the outermost samples lie.
    canvas.drawImageRect(grid.asImage(), SkRect::MakeLTRB(.5f, .5f, float(kColumns) - .5f, float(kRows) - .5f),
                         SkRect::MakeWH(width, height), SkSamplingOptions(SkFilterMode::kLinear), &paint,
                         SkCanvas::kFast_SrcRectConstraint);
}

SkColor4f hsv(float degrees, float saturation, float value) {
    const float h = (degrees - 360.f * std::floor(degrees / 360.f)) / 60.f;
    const auto channel = [&](float n) {
        const float k = std::fmod(n + h, 6.f);
        return value * (1.f - saturation * std::clamp(std::min(k, 4.f - k), 0.f, 1.f));
    };
    return {channel(5.f), channel(3.f), channel(1.f), 1.f};
}

std::vector<float> displayHeights(const std::vector<float>& bands, int count, float scale, float intensity) {
    const int source = int(bands.size());
    // Always exactly `count` values: with more groups than bands, neighbouring groups share a band.
    count = std::max(count, 1);
    std::vector<float> grouped(static_cast<std::size_t>(count), 0.f);
    for (int index = 0; index < count; ++index) {
        const int first = index * source / count, last = std::max((index + 1) * source / count, first + 1);
        for (int band = first; band < last && band < source; ++band)
            grouped[std::size_t(index)] = std::max(grouped[std::size_t(index)], bands[std::size_t(band)]);
    }
    std::vector<float> out(static_cast<std::size_t>(count));
    for (int i = 0; i < count; ++i) {
        const float left = grouped[std::size_t(std::max(i - 1, 0))];
        const float right = grouped[std::size_t(std::min(i + 1, count - 1))];
        const float v = std::clamp(.2f * left + .6f * grouped[std::size_t(i)] + .2f * right, 0.f, 1.f);
        out[std::size_t(i)] = scale * intensity * std::pow(v, 1.6f);
    }
    return out;
}

double motionClock(int tMs, const VisualizerFrame& frame, float drive) {
    return double(tMs) / 1000.0 + double(drive) * frame.levelIntegral;
}

void drawNeon(SkCanvas& canvas, const SkPath& outline, const SkPath* fill, const NeonColors& colors, float unit,
              float alpha, float flash, float glowScale) {
    SkPaint paint;
    paint.setAntiAlias(true);
    if (fill) {
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor4f(withAlpha(colors.fill, alpha * (.10f + .12f * flash)));
        paint.setBlendMode(SkBlendMode::kPlus);
        canvas.drawPath(*fill, paint);
    }
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setBlendMode(SkBlendMode::kPlus);
    const float g = std::max(glowScale, 0.f);
    const std::array<std::array<float, 3>, 2> passes{
        {{5.f * unit * g, 10.f * unit * g, .45f}, {2.5f * unit * g, 3.f * unit * g, .55f}}};
    if (g > 0.f) {
        for (const auto& [strokeWidth, sigma, strength] : passes) {
            paint.setStrokeWidth(strokeWidth);
            paint.setColor4f(withAlpha(colors.glow, alpha * strength * (1.f + .5f * flash)));
            paint.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
            canvas.drawPath(outline, paint);
        }
    }
    paint.setImageFilter(nullptr);
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setStrokeWidth(std::max(1.7f * unit, .75f));
    paint.setColor4f(withAlpha(mix(colors.core, SkColor4f{1, 1, 1, 1}, .3f * flash), alpha * (.85f + .15f * flash)));
    canvas.drawPath(outline, paint);
}

SkMatrix cameraMatrix(int tMs, const VisualizerFrame& frame, SkPoint center, float unit, float zoomAmount,
                      float shakeAmount, float swayDegrees) {
    const float kick = std::clamp(frame.pulse, 0.f, 1.f);
    const double seconds = double(tMs) / 1000.0;
    const float shake = shakeAmount * unit * kick * kick;
    const float dx = smoothNoise(seconds * 23.0, 11u) * shake + smoothNoise(seconds * .17, 12u) * 5.f * unit;
    const float dy = smoothNoise(seconds * 21.0, 13u) * shake + smoothNoise(seconds * .13, 14u) * 4.f * unit;
    const float degrees = swayDegrees * smoothNoise(seconds * .11, 15u) + .35f * smoothNoise(seconds * 19.0, 16u) * kick;
    const float zoom = 1.f + zoomAmount * kick;
    SkMatrix matrix = SkMatrix::Translate(center.x() + dx, center.y() + dy);
    matrix.preRotate(degrees);
    matrix.preScale(zoom, zoom);
    matrix.preTranslate(-center.x(), -center.y());
    return matrix;
}

void drawStarFlare(SkCanvas& canvas, SkPoint center, SkColor4f tint, float unit, float strength, int tMs, float size) {
    strength = std::clamp(strength, 0.f, 1.5f);
    if (strength <= .002f) return;
    const SkColor4f white{1, 1, 1, 1};
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // Wide, faint halo first, then the hot core.
    const float halo = 330.f * unit * size;
    paint.setShader(radial(center, halo, {withAlpha(tint, .20f * strength), withAlpha(tint, .06f * strength),
                                          withAlpha(tint, 0.f)},
                           {0.f, .35f, 1.f}));
    canvas.drawCircle(center, halo, paint);
    const float core = 64.f * unit * size;
    paint.setShader(radial(center, core, {withAlpha(white, .85f * strength), withAlpha(tint, .45f * strength),
                                          withAlpha(tint, 0.f)},
                           {0.f, .3f, 1.f}));
    canvas.drawCircle(center, core, paint);
    // Anamorphic streak: a radial gradient squashed vertically.
    const float streak = 620.f * unit * size;
    SkMatrix squash;
    squash.setScale(1.f, .028f, center.x(), center.y());
    paint.setShader(radial(center, streak, {withAlpha(white, .55f * strength), withAlpha(tint, .22f * strength),
                                            withAlpha(tint, 0.f)},
                           {0.f, .25f, 1.f}, &squash));
    canvas.drawRect(SkRect::MakeLTRB(center.x() - streak, center.y() - streak * .03f, center.x() + streak,
                                     center.y() + streak * .03f),
                    paint);
    // Star rays: long and short alternate, the two sets turning opposite ways.
    const float turn = float(tMs) * .00002f;
    constexpr int kRays = 12;
    for (int ray = 0; ray < kRays; ++ray) {
        const bool longRay = ray % 2 == 0;
        const float angle = float(ray) / float(kRays) * 2.f * kPi + (longRay ? turn : -turn * 1.6f);
        const float length = (longRay ? 430.f : 200.f) * unit * size * (.65f + .35f * std::min(strength, 1.f));
        const float half = (longRay ? 2.2f : 1.4f) * unit * size;
        const SkPoint normal{-std::sin(angle) * half, std::cos(angle) * half};
        SkPathBuilder spike;
        spike.moveTo(center.x() + normal.x(), center.y() + normal.y());
        spike.lineTo(polar(center, length, angle));
        spike.lineTo(center.x() - normal.x(), center.y() - normal.y());
        spike.close();
        paint.setShader(radial(center, length, {withAlpha(white, .45f * strength), withAlpha(tint, .18f * strength),
                                                withAlpha(tint, 0.f)},
                               {0.f, .3f, 1.f}));
        canvas.drawPath(spike.detach(), paint);
    }
    // A thin halo ring, the classic lens artefact.
    paint.setShader(nullptr);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(5.f * unit * size);
    paint.setColor4f(withAlpha(tint, .045f * strength));
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 3.f * unit));
    canvas.drawCircle(center, 175.f * unit * size, paint);
}

void drawCover(SkCanvas& canvas, const AudioVisualizer& visualizer, SkPoint center, float radius, float alpha) {
    if (!visualizer.cover || radius <= 1.f || alpha <= 0.f) return;
    const SkImage& image = *visualizer.cover;
    SkAutoCanvasRestore restore(&canvas, true);
    if (visualizer.rotation != 0.f || visualizer.mirror || visualizer.flip) {
        canvas.translate(center.x(), center.y());
        canvas.scale(visualizer.mirror ? -1.f : 1.f, visualizer.flip ? -1.f : 1.f);
        canvas.rotate(-visualizer.rotation);
        canvas.translate(-center.x(), -center.y());
    }
    SkPathBuilder circle;
    circle.addCircle(center.x(), center.y(), radius);
    canvas.clipPath(circle.detach(), true);
    // Cover fit: the shorter side spans the diameter, the longer one is cropped evenly.
    const float side = float(std::min(image.width(), image.height()));
    const SkRect source = SkRect::MakeXYWH((float(image.width()) - side) * .5f, (float(image.height()) - side) * .5f,
                                           side, side);
    const SkRect target = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                           center.y() + radius);
    SkPaint paint;
    paint.setAlphaf(std::clamp(alpha, 0.f, 1.f));
    canvas.drawImageRect(&image, source, target, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear),
                         &paint, SkCanvas::kFast_SrcRectConstraint);
    SkPaint shade;
    shade.setShader(radial(center, radius, {SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, 0},
                                            SkColor4f{0, 0, 0, .45f * alpha}},
                           {0.f, .7f, 1.f}));
    canvas.drawCircle(center, radius, shade);
}

float progressAt(const AudioVisualizer& visualizer, int tMs) {
    const int span = visualizer.endMs - visualizer.startMs;
    if (span <= 0) return 0.f;
    return std::clamp(float(tMs - visualizer.startMs) / float(span), 0.f, 1.f);
}

void drawProgressBar(SkCanvas& canvas, float progress, float left, float right, float y, SkColor4f track,
                     SkColor4f fill, float unit, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(std::max(2.f * unit, 1.f));
    paint.setColor4f(withAlpha(track, alpha * .22f));
    canvas.drawLine(left, y, right, y, paint);
    const float head = left + (right - left) * std::clamp(progress, 0.f, 1.f);
    if (head > left) {
        paint.setBlendMode(SkBlendMode::kPlus);
        paint.setStrokeWidth(6.f * unit);
        paint.setColor4f(withAlpha(fill, alpha * .35f));
        paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 4.f * unit));
        canvas.drawLine(left, y, head, y, paint);
        paint.setMaskFilter(nullptr);
        paint.setBlendMode(SkBlendMode::kSrcOver);
        paint.setStrokeWidth(std::max(2.f * unit, 1.f));
        paint.setColor4f(withAlpha(mix(fill, SkColor4f{1, 1, 1, 1}, .4f), alpha * .95f));
        canvas.drawLine(left, y, head, y, paint);
    }
    SkPaint dot;
    dot.setAntiAlias(true);
    dot.setBlendMode(SkBlendMode::kPlus);
    dot.setShader(radial({head, y}, 12.f * unit, {withAlpha(SkColor4f{1, 1, 1, 1}, alpha * .9f), withAlpha(fill, alpha * .4f),
                                                 withAlpha(fill, 0.f)},
                         {0.f, .35f, 1.f}));
    canvas.drawCircle(head, y, 12.f * unit, dot);
}

void drawProgressArc(SkCanvas& canvas, float progress, SkPoint center, float radius, SkColor4f track, SkColor4f fill,
                     float unit, float alpha) {
    const SkRect oval = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                         center.y() + radius);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(std::max(3.f * unit, 1.f));
    paint.setColor4f(withAlpha(track, alpha * .18f));
    canvas.drawCircle(center, radius, paint);
    const float sweep = 360.f * std::clamp(progress, 0.f, 1.f);
    if (sweep <= 0.f) return;
    paint.setColor4f(withAlpha(fill, alpha * .95f));
    canvas.drawArc(oval, -90.f, sweep, false, paint);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(7.f * unit);
    paint.setColor4f(withAlpha(fill, alpha * .3f));
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 4.f * unit));
    canvas.drawArc(oval, -90.f, sweep, false, paint);
}

struct LensLayer::Impl {
    std::optional<PostFilterLayer> layer;
};

LensLayer::LensLayer(SkCanvas& canvas, int tMs, SkPoint center, float unit, float chromatic, float flare) {
    // The post filters never scale below a quarter of 1080p; scale the strength instead so
    // small canvases (thumbnails) keep the same proportions.
    const float below = std::min(unit / .25f, 1.f);
    chromatic *= below;
    flare *= below;
    PostFilterChain chain;
    if (chromatic > 0.f) {
        PostFilter filter;
        filter.kind = PostFilterKind::Chromatic;
        filter.strength = std::clamp(chromatic, 0.f, 1.f);
        filter.param = 0.f; // horizontal split
        filter.layoutScale = unit;
        chain.filters.push_back(filter);
    }
    if (flare > 0.f) {
        PostFilter filter;
        filter.kind = PostFilterKind::AnamorphicFlare;
        filter.strength = std::clamp(flare, 0.f, 1.f);
        filter.param = .55f;
        filter.layoutScale = unit;
        chain.filters.push_back(filter);
    }
    auto filter = chain.imageFilter(tMs, 0, 0, center);
    if (!filter) return;
    impl_ = new Impl;
    impl_->layer.emplace(canvas, std::move(filter), chain.extraReach());
}

void LensLayer::finish() {
    if (impl_ && impl_->layer) impl_->layer->finish();
}

LensLayer::~LensLayer() {
    delete impl_; // an unfinished layer restores its canvas unfiltered
}

struct BloomLayer::Impl {
    std::optional<PostFilterLayer> layer;
};

namespace {
sk_sp<SkImageFilter> gainedBlur(float sigma, float gain, SkColor4f tint) {
    // Identity blended towards "tint x luminance": white sources glow in the tint colour.
    const float k = std::clamp(tint.fA, 0.f, 1.f);
    const float tr[3] = {tint.fR, tint.fG, tint.fB};
    const float luma[3] = {.30f, .59f, .11f};
    float m[20] = {};
    for (int row = 0; row < 3; ++row)
        for (int col = 0; col < 3; ++col)
            m[row * 5 + col] = gain * ((1.f - k) * (row == col ? 1.f : 0.f) + k * tr[row] * luma[col] * 1.6f);
    m[18] = gain;
    return SkImageFilters::ColorFilter(SkColorFilters::Matrix(m),
                                       SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
}
} // namespace

BloomLayer::BloomLayer(SkCanvas& canvas, float unit, float strength, float spread, SkColor4f tint) {
    if (strength <= .001f) return;
    const float s = std::max(spread, .1f) * unit;
    SkColor4f soft = tint;
    soft.fA *= .5f; // the tight halo keeps more of the source colour
    sk_sp<SkImageFilter> filter =
        SkImageFilters::Blend(SkBlendMode::kPlus, nullptr, gainedBlur(3.f * s, .95f * strength, soft));
    filter = SkImageFilters::Blend(SkBlendMode::kPlus, filter, gainedBlur(12.f * s, .85f * strength, tint));
    filter = SkImageFilters::Blend(SkBlendMode::kPlus, filter, gainedBlur(46.f * s, 1.05f * strength, tint));
    impl_ = new Impl;
    impl_->layer.emplace(canvas, std::move(filter), 130.f * s);
}

BloomLayer::BloomLayer(SkCanvas& canvas, std::initializer_list<Halo> halos) {
    sk_sp<SkImageFilter> filter;
    float reach = 0.f;
    for (const Halo& halo : halos) {
        if (halo.sigma <= 0.f || halo.gain <= 0.f) continue;
        filter = SkImageFilters::Blend(SkBlendMode::kPlus, filter, gainedBlur(halo.sigma, halo.gain, {0, 0, 0, 0}));
        reach = std::max(reach, 3.f * halo.sigma);
    }
    if (!filter) return;
    impl_ = new Impl;
    impl_->layer.emplace(canvas, std::move(filter), reach);
}

void BloomLayer::finish() {
    if (impl_ && impl_->layer) impl_->layer->finish();
}

BloomLayer::~BloomLayer() {
    finish();
    delete impl_;
}

void strokeHot(SkCanvas& canvas, const SkPath& path, SkColor4f color, float width, float alpha, float heat,
               float blur) {
    if (alpha <= .002f || width <= 0.f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setBlendMode(SkBlendMode::kPlus);
    if (blur > .5f) paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, blur));
    paint.setStrokeWidth(width);
    paint.setColor4f(withAlpha(color, alpha));
    canvas.drawPath(path, paint);
    if (heat > 0.f && blur < width * 2.f) {
        paint.setStrokeWidth(std::max(width * .38f, .6f));
        paint.setColor4f(withAlpha(mix(color, SkColor4f{1, 1, 1, 1}, std::clamp(heat, 0.f, 1.f)), alpha * .9f));
        canvas.drawPath(path, paint);
    }
}

void drawHotDot(SkCanvas& canvas, SkPoint center, float radius, SkColor4f color, float alpha) {
    if (alpha <= .002f || radius <= 0.f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(radial(center, radius * 3.f,
                           {withAlpha(color, alpha * .55f), withAlpha(color, alpha * .18f), withAlpha(color, 0.f)},
                           {0.f, .35f, 1.f}));
    canvas.drawCircle(center, radius * 3.f, paint);
    paint.setShader(nullptr);
    paint.setColor4f(withAlpha(mix(color, SkColor4f{1, 1, 1, 1}, .85f), alpha));
    canvas.drawCircle(center, radius, paint);
}

void drawBokeh(SkCanvas& canvas, SkPoint center, float radius, SkColor4f color, float alpha, bool hexagon) {
    if (alpha <= .002f || radius <= 0.f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(radial(center, radius,
                           {withAlpha(color, alpha * .5f), withAlpha(color, alpha * .62f), withAlpha(color, alpha * .8f),
                            withAlpha(color, 0.f)},
                           {0.f, .72f, .9f, 1.f}));
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, std::max(radius * .12f, .5f)));
    if (!hexagon) {
        canvas.drawCircle(center, radius, paint);
        return;
    }
    SkPathBuilder hex;
    for (int corner = 0; corner < 6; ++corner) {
        const SkPoint p = polar(center, radius, float(corner) * kPi / 3.f + kPi / 6.f);
        corner == 0 ? hex.moveTo(p) : hex.lineTo(p);
    }
    hex.close();
    canvas.drawPath(hex.detach(), paint);
}

void drawCube(SkCanvas& canvas, SkPoint center, float side, float yaw, float pitch, float roll, SkColor4f color,
              float blur, bool flat) {
    if (color.fA <= .003f || side <= .4f) return;
    const float cy = std::cos(yaw), sy = std::sin(yaw), cp = std::cos(pitch), sp = std::sin(pitch);
    const float cr = std::cos(roll), sr = std::sin(roll);
    const auto turned = [&](float x, float y, float z) {
        const float x1 = cy * x + sy * z, z1 = -sy * x + cy * z;
        const float y2 = cp * y - sp * z1, z2 = sp * y + cp * z1;
        return std::array<float, 3>{cr * x1 - sr * y2, sr * x1 + cr * y2, z2};
    };
    const std::array<std::array<float, 3>, 3> axes{turned(1, 0, 0), turned(0, 1, 0), turned(0, 0, 1)};
    const float half = side * .5f;
    SkPathBuilder faces, edges;
    for (int axis = 0; axis < 3; ++axis) {
        if (flat && axis != 2) continue;
        const auto& n = axes[std::size_t(axis)];
        const auto& u = axes[std::size_t((axis + 1) % 3)];
        const auto& v = axes[std::size_t((axis + 2) % 3)];
        const float toward = flat ? 0.f : n[2] >= 0.f ? 1.f : -1.f; // only the three faces turned to the camera
        SkPoint corner[4];
        const float du[4] = {-1, 1, 1, -1}, dv[4] = {-1, -1, 1, 1};
        for (int i = 0; i < 4; ++i)
            corner[i] = {center.x() + half * (toward * n[0] + du[i] * u[0] + dv[i] * v[0]),
                         center.y() + half * (toward * n[1] + du[i] * u[1] + dv[i] * v[1])};
        faces.moveTo(corner[0]).lineTo(corner[1]).lineTo(corner[2]).lineTo(corner[3]).close();
        edges.moveTo(corner[0]).lineTo(corner[1]).lineTo(corner[2]).lineTo(corner[3]).close();
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    if (blur > .5f) paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, blur));
    paint.setColor4f(color);
    canvas.drawPath(faces.detach(), paint);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(std::clamp(side * .03f, .5f, 1.2f));
    paint.setColor4f(withAlpha(color, color.fA * .45f));
    canvas.drawPath(edges.detach(), paint);
}

void drawShard(SkCanvas& canvas, const Shard& shard, SkColor4f edge, SkColor4f face) {
    if (shard.alpha <= .003f || shard.size <= .5f) return;
    const auto h = [&](std::uint32_t salt) { return hash01(shard.seed, 0x5a4du ^ salt); };
    // Local outline: a long, thin, irregular triangle (or a slightly skewed square).
    std::array<SkPoint, 4> corners;
    int count = 3;
    if (shard.square) {
        count = 4;
        const float skew = (h(1) - .5f) * .3f;
        corners = {SkPoint{-1.f + skew, -1.f}, SkPoint{1.f + skew, -1.f}, SkPoint{1.f - skew, 1.f},
                   SkPoint{-1.f - skew, 1.f}};
    } else if (shard.triangle) {
        for (int i = 0; i < 3; ++i) {
            const float a = float(i) * 2.f * kPi / 3.f + (h(2 + i) - .5f) * .5f;
            corners[std::size_t(i)] = {std::cos(a) * (.8f + .3f * h(5 + i)), std::sin(a) * (.8f + .3f * h(5 + i))};
        }
    } else {
        corners = {SkPoint{-.35f - .4f * h(2), -1.f}, SkPoint{.35f + .45f * h(3), -.7f + .5f * h(4)},
                   SkPoint{-.1f + .3f * h(5), 1.1f + .5f * h(6)}, SkPoint{0, 0}};
    }
    const float flatten = std::max(std::abs(std::cos(shard.tilt)), .08f);
    SkMatrix local = SkMatrix::Translate(shard.center.x(), shard.center.y());
    local.preRotate(shard.turn * 180.f / kPi);
    local.preScale(shard.size * flatten, shard.size);
    SkPathBuilder outline;
    for (int i = 0; i < count; ++i) {
        const SkPoint p = local.mapPoint(corners[std::size_t(i)]);
        i == 0 ? outline.moveTo(p) : outline.lineTo(p);
    }
    outline.close();
    const SkPath path = outline.detach();
    // Faces catch the light when turned towards the camera: brightest edge-on glints.
    const float glint = std::pow(1.f - flatten, 3.f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    if (shard.blur > .5f) paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, shard.blur));
    paint.setColor4f(withAlpha(face, shard.alpha * shard.face * (shard.square ? .05f + .08f * flatten : .12f + .25f * flatten)));
    canvas.drawPath(path, paint);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeJoin(SkPaint::kMiter_Join);
    paint.setStrokeWidth(std::max(shard.size * .07f, .8f));
    paint.setColor4f(withAlpha(mix(edge, SkColor4f{1, 1, 1, 1}, .35f + .5f * glint), shard.alpha * (.55f + .45f * glint)));
    canvas.drawPath(path, paint);
}

} // namespace subtitle::skia::viz
