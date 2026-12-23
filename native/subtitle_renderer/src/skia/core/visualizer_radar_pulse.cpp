// Preset "hud_radar", shape "pulse": not modelled on a template. A radar that scans the music:
// the hand goes round once every two bars, and every note it meets stays on the screen as an
// echo - the lower the note the nearer the middle - until the hand comes by again. A rhythm
// that repeats lands on the same spots, so it can be seen as a pattern. Outside the screen
// stands the spectrum of this very moment, and a mark for every beat lights up as it is hit.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0x2dffc0), rgb(0xff8a3c), rgb(0x0c2b3a), rgb(0x040810)};

constexpr int kBands = 36;
constexpr double kStepMs = 24.0;

// Where the hand points: whole numbers are the starts of a round of two bars.
class Hand {
public:
    explicit Hand(const VisualizerFeatures& features) {
        for (const VisualizerBeat& beat : features.beats)
            if (beat.bar) bars_.push_back(beat.seconds);
        if (bars_.size() >= 2) {
            std::vector<float> lengths;
            for (std::size_t i = 1; i < bars_.size(); ++i) lengths.push_back(bars_[i] - bars_[i - 1]);
            std::nth_element(lengths.begin(), lengths.begin() + std::ptrdiff_t(lengths.size() / 2), lengths.end());
            length_ = std::max(lengths[lengths.size() / 2], .4f);
        } else {
            bars_.assign(1, 0.f);
        }
    }
    float at(float seconds) const {
        const auto next = std::upper_bound(bars_.begin(), bars_.end(), seconds);
        if (next == bars_.begin()) return .5f * (seconds - bars_.front()) / length_;
        const float bar = float(next - bars_.begin() - 1);
        const float from = bars_[std::size_t(next - bars_.begin() - 1)];
        if (next == bars_.end()) return .5f * (bar + (seconds - from) / length_);
        return .5f * (bar + (seconds - from) / std::max(*next - from, .05f));
    }

private:
    std::vector<float> bars_;
    float length_ = 2.f;
};

float angleOf(float turn) { return (turn - std::floor(turn)) * 2.f * kPi - kPi * .5f; }

SkColor4f pitchColor(const PulsePalette& colors, float pitch) {
    return pitch < .3f ? mix(colors.b, mix(colors.a, colors.b, .25f), pitch / .3f)
                       : mix(mix(colors.a, colors.b, .25f), mix(colors.a, SkColor4f{.42f, .78f, 1.f, 1.f}, .85f), (pitch - .3f) / .7f);
}

SkPath circle(SkPoint center, float radius) {
    SkPathBuilder path;
    path.addCircle(center.x(), center.y(), radius);
    return path.detach();
}
} // namespace

void drawRadarPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame&, int tMs, float width,
                    float height, float alpha) {
    const auto colors = pulsePalette(visualizer.scheme, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float seconds = float(now / 1000.0), unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const Hand hand(features);
    const float turn = hand.at(seconds), pointing = angleOf(turn);
    const SkPoint center{width * .5f, height * .472f};
    const float inner = 84.f * unit, outer = 384.f * unit;
    const auto ringOf = [&](float band) { return inner + (outer - inner) * band / float(kBands); };

    SkPaint paint;
    if (visualizer.background) {
        paint.setShader(radial(center, std::hypot(width, height) * .55f,
                               {withAlpha(mix(colors.bgOuter, colors.bgInner, .8f + .2f * beat.energy), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .5f), alpha), withAlpha(colors.bgOuter, alpha)},
                               {0.f, .45f, 1.f}));
        canvas.drawPaint(paint);
        paint.setShader(nullptr);
        paint.setBlendMode(SkBlendMode::kPlus);
        paint.setStrokeWidth(1.f * unit);
        paint.setColor4f(withAlpha(colors.a, alpha * .045f));
        const float cell = 60.f * unit;
        for (float x = std::fmod(center.x(), cell); x < width; x += cell) canvas.drawLine({x, 0}, {x, height}, paint);
        for (float y = std::fmod(center.y(), cell); y < height; y += cell) canvas.drawLine({0, y}, {width, y}, paint);
    }
    // The screen itself is dark glass, over a picture too: the echoes need the contrast.
    paint = SkPaint();
    paint.setAntiAlias(true);
    paint.setColor4f(withAlpha(colors.bgOuter, alpha * .6f));
    canvas.drawCircle(center, outer, paint);

    // The echoes: everything heard during the hand's last round, where it was pointing then.
    const NoteMap notes(features, kBands, 50.f, 4200.f);
    LightMap echoes(6, 8);
    double from = now;
    while (from > 0.0) {
        const double to = from;
        from = std::max(std::ceil(from / kStepMs - 1.0) * kStepMs, 0.0);
        if (from >= to) from = std::max(from - kStepMs, 0.0);
        const float behind = turn - hand.at(float(from / 1000.0));
        if (behind >= .985f) break;
        const float fade = (.30f + .70f * std::exp(-2.6f * behind)) * std::min((.985f - behind) / .06f, 1.f);
        const auto levels = notes.at(.5 * (from + to), 2);
        const float a = angleOf(turn) - behind * 2.f * kPi, b = angleOf(turn) - (turn - hand.at(float(to / 1000.0))) * 2.f * kPi;
        for (int band = 0; band < kBands; ++band) {
            const float level = levels[std::size_t(band)];
            if (level < .07f) continue;
            SkPathBuilder* into = echoes.at(float(band) / float(kBands - 1), fade * std::min(.35f + 1.2f * level, 1.f));
            if (!into) continue;
            const float thick = std::min(.5f + .8f * level, .92f) * .5f; // louder notes fill their lane
            const float near = ringOf(float(band) + .5f - thick), far = ringOf(float(band) + .5f + thick);
            into->moveTo(polar(center, near, a)).lineTo(polar(center, far, a)).lineTo(polar(center, far, b))
                .lineTo(polar(center, near, b)).close();
        }
    }

    {
        BloomLayer bloom(canvas, unit, .5f + .25f * beat.punch, 1.2f);
        SkPaint line;
        line.setAntiAlias(true);
        line.setStyle(SkPaint::kStroke_Style);
        line.setBlendMode(SkBlendMode::kPlus);
        // The screen's own marks: range circles, and a spoke for each of the round's beats.
        line.setStrokeWidth(1.2f * unit);
        line.setColor4f(withAlpha(colors.a, alpha * .16f));
        for (const float share : {0.f, .25f, .5f, .75f}) canvas.drawCircle(center, inner + (outer - inner) * share, line);
        for (int i = 0; i < 8; ++i) {
            const float a = angleOf(float(i) / 8.f);
            line.setColor4f(withAlpha(colors.a, alpha * (i % 4 == 0 ? .30f : .13f)));
            canvas.drawLine(polar(center, inner, a), polar(center, outer, a), line);
        }

        // The light the hand drags behind it.
        {
            const std::vector<SkColor4f> tail{withAlpha(colors.a, 0.f), withAlpha(colors.a, 0.f), withAlpha(colors.a, alpha * .07f),
                                              withAlpha(colors.a, alpha * .20f)};
            const std::vector<float> stops{0.f, .72f, .9f, 1.f};
            const SkMatrix local = SkMatrix::RotateDeg(pointing * 180.f / kPi, center);
            SkPaint sweep;
            sweep.setAntiAlias(true);
            sweep.setBlendMode(SkBlendMode::kPlus);
            sweep.setShader(SkShaders::SweepGradient(center, SkGradient({tail, stops, SkTileMode::kClamp}, {}), &local));
            canvas.drawCircle(center, outer, sweep);
        }

        SkPaint fill;
        fill.setAntiAlias(true);
        fill.setBlendMode(SkBlendMode::kPlus);
        echoes.forEach([&](float pitch, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(mix(pitchColor(colors, pitch), kWhite, .45f * brightness * brightness), std::min(alpha * brightness * 1.15f, alpha)));
            canvas.drawPath(path, fill);
        });

        SkPathBuilder needle;
        needle.moveTo(polar(center, inner, pointing)).lineTo(polar(center, outer + 14.f * unit, pointing));
        strokeHot(canvas, needle.detach(), mix(colors.a, kWhite, .35f), (3.f + 2.f * beat.punch) * unit, alpha * .95f, .9f);

        // The rim, with the beats of the round marked on it: each lights up when it is hit and
        // goes dark again before the hand returns.
        strokeHot(canvas, circle(center, outer), colors.a, (2.f + 2.f * beat.punch) * unit, alpha * (.5f + .5f * beat.punch), .5f);
        SkPathBuilder ticks;
        for (int i = 0; i < 128; ++i) {
            const float a = angleOf(float(i) / 128.f);
            ticks.moveTo(polar(center, outer + 10.f * unit, a)).lineTo(polar(center, outer + (i % 4 ? 15.f : 21.f) * unit, a));
        }
        strokeHot(canvas, ticks.detach(), colors.a, 1.5f * unit, alpha * .38f, 0.f);
        forEachRecentBeat(features, now, 6.f, [&](const VisualizerBeat& hit, int) {
            const float at = hand.at(hit.seconds), behind = turn - at;
            if (behind >= 1.f) return;
            const float since = seconds - hit.seconds, a = angleOf(at);
            const float shine = std::max(std::exp(-since / .25f), .35f * (1.f - behind));
            const float size = (hit.bar ? 11.f : 7.f) * unit * (1.f + .7f * std::exp(-since / .12f));
            const SkPoint tip = polar(center, outer + 26.f * unit, a);
            SkPathBuilder mark;
            mark.moveTo(tip).lineTo(polar(tip, size * 2.f, a + .5f)).lineTo(polar(tip, size * 2.f, a - .5f)).close();
            fill.setColor4f(withAlpha(mix(hit.bar ? colors.b : colors.a, kWhite, .4f * shine), alpha * shine));
            canvas.drawPath(mark.detach(), fill);
        });

        // Now, all round the outside: low notes at the bottom, rising up both sides.
        const auto live = notes.at(now, 3);
        const float base = outer + 56.f * unit, tall = 92.f * unit * std::min(visualizer.intensity, 1.5f);
        const float half = kPi / float(kBands);
        LightMap bars(6, 5);
        SkPathBuilder feet;
        for (int band = 0; band < kBands; ++band)
            for (const float side : {1.f, -1.f}) {
                const float middle = kPi * .5f + side * (float(band) + .5f) * half, w = half * .30f, level = live[std::size_t(band)];
                feet.moveTo(polar(center, base, middle - w)).lineTo(polar(center, base, middle + w));
                if (level < .05f) continue;
                if (SkPathBuilder* into = bars.at(float(band) / float(kBands - 1), .4f + level))
                    into->moveTo(polar(center, base, middle - w)).lineTo(polar(center, base + tall * level, middle - w))
                        .lineTo(polar(center, base + tall * level, middle + w)).lineTo(polar(center, base, middle + w)).close();
            }
        strokeHot(canvas, feet.detach(), colors.a, 2.2f * unit, alpha * .5f, .2f);
        bars.forEach([&](float pitch, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(pitchColor(colors, pitch), alpha * brightness * .9f));
            canvas.drawPath(path, fill);
        });

        // A wave out of the middle on every beat.
        forEachRecentBeat(features, now, .8f, [&](const VisualizerBeat& hit, int) {
            const float x = (seconds - hit.seconds) / (hit.bar ? .8f : .55f);
            if (x >= 1.f) return;
            strokeHot(canvas, circle(center, inner + (outer - inner) * (1.f - std::pow(1.f - x, 2.f))), hit.bar ? colors.b : colors.a,
                      (hit.bar ? 3.f : 1.8f) * unit, alpha * hit.strength * std::pow(1.f - x, 1.6f) * (.3f + .4f * beat.energy), .4f);
        });
        const float hub = inner * .82f * (1.f + .08f * beat.punch - .05f * beat.inhale);
        if (!visualizer.cover) {
            fill.setShader(radial(center, hub, {withAlpha(mix(colors.a, kWhite, .5f), alpha * (.35f + .6f * beat.punch)),
                                                withAlpha(colors.a, alpha * (.14f + .3f * beat.punch)), withAlpha(colors.a, alpha * .04f)},
                                  {0.f, .4f, 1.f}));
            canvas.drawCircle(center, hub, fill);
        }
        strokeHot(canvas, circle(center, hub), colors.a, (2.f + 2.5f * beat.punch) * unit, alpha * .8f, .6f);
    }
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, inner * .8f, alpha);
    if (visualizer.progress)
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .955f,
                        mix(colors.a, kWhite, .5f), colors.a, unit, alpha);
}

} // namespace subtitle::skia::viz
