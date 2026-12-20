// Preset "led_equalizer": an LED-cell spectrum analyser with falling peak caps
// and a floor reflection (or mirrored about the centre line), over a dark grid
// with drifting dust and a timeline with a pulsing pointer.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkRRect.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

constexpr int kColumns = 48;
constexpr int kRows = 16;
constexpr float kPeakHoldMs = 520.f;
constexpr float kPeakFallMs = 900.f; // a held peak then falls the full height in this time

struct Palette {
    SkColor4f bgTop, bgBottom, low, mid, high, peak, grid;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default:
        return {rgb(0x05070f), rgb(0x0b1630), rgb(0x22e07a), rgb(0xf6e33a), rgb(0xff3b3b), rgb(0xffffff), rgb(0x2a6cff)};
    case VisualizerScheme::Gold:
        return {rgb(0x0b0603), rgb(0x2a1406), rgb(0xd9821e), rgb(0xffc94d), rgb(0xfff2c4), rgb(0xffffff), rgb(0xff9a2a)};
    case VisualizerScheme::Emerald:
        return {rgb(0x020a0a), rgb(0x062a2a), rgb(0x0fbf86), rgb(0x3ef0d0), rgb(0xa8fbff), rgb(0xffffff), rgb(0x1fd6b4)};
    case VisualizerScheme::Ruby:
        return {rgb(0x0b0206), rgb(0x2c0614), rgb(0xb0123a), rgb(0xff3d6a), rgb(0xffb0c4), rgb(0xffffff), rgb(0xff2a55)};
    case VisualizerScheme::Violet:
        return {rgb(0x06040e), rgb(0x1a0d3c), rgb(0x6a3cff), rgb(0xb06bff), rgb(0x7fe6ff), rgb(0xffffff), rgb(0x8a5cff)};
    case VisualizerScheme::Rose:
        return {rgb(0x0e0509), rgb(0x34122a), rgb(0xff5fa2), rgb(0xffa6cf), rgb(0xfff0f7), rgb(0xffffff), rgb(0xff7ab8)};
    }
    return palette(VisualizerScheme::Default);
}

SkColor4f rowColor(const Palette& colors, float t) {
    return t < .55f ? mix(colors.low, colors.mid, t / .55f) : mix(colors.mid, colors.high, (t - .55f) / .45f);
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float width,
                    float height, float baseline, float unit, float alpha) {
    SkPaint paint;
    paint.setShader(linear({0.f, 0.f}, {0.f, height},
                           {withAlpha(colors.bgTop, alpha), withAlpha(colors.bgBottom, alpha),
                            withAlpha(colors.bgTop, alpha)},
                           {0.f, .72f, 1.f}));
    canvas.drawPaint(paint);
    // A coloured glow behind the analyser, breathing with the bass.
    paint.setBlendMode(SkBlendMode::kPlus);
    SkMatrix squash = SkMatrix::Scale(1.f, .45f);
    squash.postTranslate(0.f, baseline * .55f);
    paint.setShader(radial({width * .5f, baseline}, width * .55f,
                           {withAlpha(colors.grid, alpha * (.16f + .14f * frame.low)), withAlpha(colors.grid, 0.f)},
                           {0.f, 1.f}, &squash));
    canvas.drawPaint(paint);
    // The grid: thin lines drifting slowly to the left, brighter near the analyser.
    const float step = 36.f * unit;
    const float drift = std::fmod(float(tMs) * .004f * unit, step);
    SkPaint line;
    line.setAntiAlias(false);
    line.setStrokeWidth(std::max(unit, 1.f));
    line.setBlendMode(SkBlendMode::kPlus);
    line.setShader(radial({width * .5f, baseline}, width * .6f,
                          {withAlpha(colors.grid, alpha * .10f), withAlpha(colors.grid, alpha * .025f)}, {0.f, 1.f}));
    for (float x = -drift; x < width; x += step) canvas.drawLine(x, 0.f, x, height, line);
    for (float y = std::fmod(baseline, step); y < height; y += step) canvas.drawLine(0.f, y, width, y, line);
    // Vignette.
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setShader(radial({width * .5f, height * .5f}, std::hypot(width, height) * .6f,
                           {SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, .55f * alpha}},
                           {0.f, .5f, 1.f}));
    canvas.drawPaint(paint);
}

// Dust motes floating upwards, twinkling with the treble.
void drawDust(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float width,
              float height, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, .9f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    forEachParticle(70, clock, 9.f, .4f, 0xd057u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float x = h(1) * width + 30.f * unit * std::sin(p.age * 6.f + h(2) * 6.28f);
        const float y = height * (1.05f - 1.15f * p.age);
        const float size = (1.2f + 3.2f * h(3) * h(3)) * unit;
        const float life = std::sin(p.age * kPi);
        const float a = alpha * life * (.25f + .5f * h(4)) * (.6f + .6f * frame.high);
        const SkColor4f tint = mix(colors.mid, colors.peak, h(5));
        paint.setShader(radial({x, y}, size * 3.f, {withAlpha(tint, a), withAlpha(tint, a * .25f), withAlpha(tint, 0.f)},
                               {0.f, .3f, 1.f}));
        canvas.drawCircle(x, y, size * 3.f, paint);
    });
}

// Column heights now, and the peak caps: the highest recent level held briefly,
// then falling. Recomputed from past frames so no state is kept.
void heights(const AudioVisualizer& visualizer, int tMs, std::vector<float>& now, std::vector<float>& peaks) {
    const auto& features = *visualizer.features;
    const double audioMs = double(tMs - visualizer.startMs);
    const auto sample = [&](double ms) {
        return displayHeights(sampleVisualizerFrame(features, std::max(ms, 0.0)).bands, kColumns, 1.f,
                              visualizer.intensity);
    };
    now = sample(audioMs);
    peaks = now;
    constexpr int kSteps = 24;
    const float span = kPeakHoldMs + kPeakFallMs;
    for (int step = 1; step <= kSteps; ++step) {
        const float ago = span * float(step) / float(kSteps);
        if (audioMs - double(ago) < 0.0) break;
        const auto past = sample(audioMs - double(ago));
        const float fall = std::max(ago - kPeakHoldMs, 0.f) / kPeakFallMs;
        for (int column = 0; column < kColumns; ++column)
            peaks[std::size_t(column)] = std::max(peaks[std::size_t(column)], past[std::size_t(column)] - fall * fall);
    }
}

struct Grid {
    float left, cell, size, baseline;
    bool mirrored;
};

// One column's lit cells; `direction` is -1 upwards, +1 downwards (reflection).
void drawColumn(SkCanvas& canvas, const Palette& colors, const Grid& grid, int column, float level, float peak,
                int direction, float strength, float flash, float alpha, SkPaint& cell, SkPaint& dim) {
    const float x = grid.left + float(column) * grid.cell + (grid.cell - grid.size) * .5f;
    const int lit = int(std::round(std::clamp(level, 0.f, 1.f) * float(kRows)));
    const int peakRow = std::clamp(int(std::round(peak * float(kRows))), 1, kRows) - 1;
    const float radius = grid.size * .18f;
    for (int row = 0; row < kRows; ++row) {
        const float offset = (float(row) + .5f) * grid.cell;
        const float y = grid.baseline + float(direction) * offset - grid.size * .5f;
        const SkRect rect = SkRect::MakeXYWH(x, y, grid.size, grid.size);
        const float fade = direction > 0 && !grid.mirrored ? std::max(1.f - float(row) / float(kRows) * 2.2f, 0.f)
                                                            : 1.f;
        if (fade <= 0.f) break;
        const SkColor4f tint = rowColor(colors, float(row) / float(kRows - 1));
        if (row < lit) {
            cell.setColor4f(withAlpha(mix(tint, colors.peak, flash * .35f), alpha * strength * fade));
            canvas.drawRoundRect(rect, radius, radius, cell);
        } else if (row == peakRow && peak > level + .5f / float(kRows)) {
            cell.setColor4f(withAlpha(mix(tint, colors.peak, .55f), alpha * strength * fade * .95f));
            canvas.drawRoundRect(rect, radius, radius, cell);
        } else {
            dim.setColor4f(withAlpha(tint, alpha * .07f * fade));
            canvas.drawRoundRect(rect, radius, radius, dim);
        }
    }
}

} // namespace

void drawLedEqualizer(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha) {
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const auto colors = palette(visualizer.scheme);
    const bool mirrored = visualizer.variant == VisualizerVariant::LedMirror;
    const bool cover = visualizer.cover != nullptr;

    // Mirrored, both halves must fit between the cover (if any) and the timeline.
    const float tallest = height * (mirrored ? (cover ? .56f : .78f) : .5f) / float(mirrored ? 2 * kRows : kRows);
    const float span = std::min(width * .8f, tallest * float(kColumns));
    Grid grid;
    grid.cell = span / float(kColumns);
    grid.size = grid.cell * .74f;
    grid.left = (width - span) * .5f;
    grid.mirrored = mirrored;
    const float analyserHeight = grid.cell * float(kRows);
    grid.baseline = mirrored ? height * (cover ? .62f : .48f)
                             : std::min(height * .5f + analyserHeight * .5f + (cover ? 60.f * unit : 0.f),
                                        height * .86f);

    if (visualizer.background)
        drawBackground(canvas, colors, frame, tMs, width, height, grid.baseline, unit, alpha);
    drawDust(canvas, colors, frame, tMs, width, height, unit, alpha);

    std::vector<float> now, peaks;
    heights(visualizer, tMs, now, peaks);
    const float flash = std::clamp(frame.pulse, 0.f, 1.f);

    SkPaint cell;
    cell.setAntiAlias(true);
    SkPaint dim = cell;
    // Lit cells glow: draw them once blurred and additive under the sharp pass.
    const SkRect bounds = SkRect::MakeLTRB(grid.left - grid.cell, grid.baseline - analyserHeight - grid.cell,
                                           grid.left + float(kColumns + 1) * grid.cell,
                                           grid.baseline + analyserHeight + grid.cell);
    for (int pass = 0; pass < 2; ++pass) {
        const bool glow = pass == 0;
        SkPaint layer;
        if (glow) {
            layer.setBlendMode(SkBlendMode::kPlus);
            layer.setImageFilter(SkImageFilters::Blur(7.f * unit, 7.f * unit, SkTileMode::kDecal, nullptr));
            canvas.saveLayer(&bounds, &layer);
        }
        SkPaint none = dim;
        none.setColor4f(SkColor4f{0, 0, 0, 0});
        for (int column = 0; column < kColumns; ++column) {
            const float level = now[std::size_t(column)], peak = peaks[std::size_t(column)];
            const float strength = glow ? .75f + .5f * flash : 1.f;
            drawColumn(canvas, colors, grid, column, level, peak, -1, strength, flash, alpha, cell, glow ? none : dim);
            // The reflection (or the mirrored half) below the baseline.
            drawColumn(canvas, colors, grid, column, level, peak, 1, (mirrored ? 1.f : .28f) * strength, flash, alpha,
                       cell, glow ? none : dim);
        }
        if (glow) canvas.restore();
    }

    if (cover) {
        const float radius = std::min(height * .14f, 150.f * unit);
        const SkPoint center{width * .5f, mirrored ? height * .2f : std::max(grid.baseline - analyserHeight - radius - 40.f * unit, radius + 30.f * unit)};
        drawCover(canvas, *visualizer.cover, center, radius, alpha);
        SkPaint ring;
        ring.setAntiAlias(true);
        ring.setStyle(SkPaint::kStroke_Style);
        ring.setStrokeWidth(3.f * unit);
        ring.setColor4f(withAlpha(mix(colors.mid, colors.peak, .5f), alpha * (.6f + .4f * flash)));
        canvas.drawCircle(center, radius + 5.f * unit, ring);
    }

    if (visualizer.progress) {
        const float progress = progressAt(visualizer, tMs);
        const float left = width * .1f, right = width * .9f, y = height - 54.f * unit;
        drawProgressBar(canvas, progress, left, right, y, colors.peak, colors.mid, unit, alpha);
        // The pointer pulses outwards on every beat, like the template's PulsPointer.
        const float head = left + (right - left) * progress;
        const float ripple = std::fmod(float(tMs) / 900.f, 1.f);
        SkPaint ring;
        ring.setAntiAlias(true);
        ring.setStyle(SkPaint::kStroke_Style);
        ring.setStrokeWidth(2.f * unit);
        ring.setBlendMode(SkBlendMode::kPlus);
        ring.setColor4f(withAlpha(colors.mid, alpha * (1.f - ripple) * (.35f + .5f * flash)));
        canvas.drawCircle(head, y, (5.f + 18.f * ripple) * unit, ring);
    }
}

} // namespace subtitle::skia::viz
