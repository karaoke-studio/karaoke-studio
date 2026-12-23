// Preset "dot_wave", shape "pulse": not modelled on a template. One flat sheet of small dots;
// the spectrum, low notes on the left and high ones on the right, blows up the dots of its
// columns outwards from the middle row. Silent columns keep their small dots. Every beat sends
// a ripple across the sheet that lifts the dots it passes.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0xffd2f0), rgb(0xff2f8e), rgb(0xb3004c), rgb(0x2a0a38)};
constexpr int kColumns = 64;
constexpr int kMostExtra = 160; // of a much smaller sheet, only so many dots are drawn

struct Ripple {
    float front, width, strength;
};
} // namespace

void drawDotPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame&, int tMs, float width,
                  float height, float alpha) {
    auto colors = pulsePalette(visualizer, kOwn);
    if (visualizer.scheme != VisualizerScheme::Default && visualizer.scheme != VisualizerScheme::Custom) { // a flat, saturated ground rather than near-black
        colors.bgInner = mix(colors.bgInner, colors.b, .42f);
        colors.bgOuter = mix(colors.bgOuter, colors.bgInner, .3f);
        colors.a = mix(colors.a, kWhite, .55f);
    }
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs), seconds = now / 1000.0;
    const float unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const float pitch = width / float(kColumns);
    const int half = int(height * .5f / pitch) + 1; // rows on either side of the middle one
    const SkPoint center{width * .5f, height * .46f};

    if (visualizer.background) {
        const float drift = float(seconds) * .08f + beat.turns * .05f;
        drawFourColors(canvas,
                       {{{width * (.3f + .2f * std::cos(drift)), height * 1.5f}, mix(colors.bgInner, colors.b, .35f)},
                        {{width * (.35f + .3f * std::sin(drift)), -height * .3f}, colors.bgInner},
                        {{-width * .05f, height * 1.1f}, colors.bgOuter},
                        {{width * 1.05f, height * (.9f + .3f * std::sin(drift))}, colors.bgOuter}},
                       width, height, alpha, .62f + .1f * beat.energy + .1f * beat.punch);
    }

    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);

    std::vector<Ripple> ripples;
    forEachRecentBeat(features, now, 1.3f, [&](const VisualizerBeat& hit, int) {
        const float age = float(seconds) - hit.seconds;
        const float fade = std::pow(std::max(1.f - age / 1.3f, 0.f), .9f);
        ripples.push_back({(40.f + 1150.f * age) * unit, (hit.bar ? 95.f : 60.f) * unit,
                           hit.strength * fade * (hit.bar ? 1.15f : .7f) * (.45f + .55f * beat.energy)});
    });

    const NoteMap notes(features, kColumns, 50.f, 5200.f);
    // A note leans on its neighbours, so it reads as a shape rather than a lone column.
    // Faint sounds are left out: most of the sheet has to lie still for the notes to stand out.
    auto struck = notes.at(now, 3);
    for (float& level : struck) level = std::max(level - .13f, 0.f) * 1.15f;
    std::vector<float> live = struck;
    for (int i = 0; i < kColumns; ++i)
        for (const int beside : {i - 1, i + 1})
            if (beside >= 0 && beside < kColumns)
                live[std::size_t(i)] = std::max(live[std::size_t(i)], .4f * (struck[std::size_t(beside)] - .15f));
    // Caps: the highest a column has lately been, sinking slowly.
    std::vector<float> caps = live;
    for (int back = 1; back <= 16; ++back) {
        const float fallen = 1.1f * std::pow(float(back) * .045f, 2.f);
        const auto then = notes.at(now - 45.0 * back);
        for (std::size_t i = 0; i < caps.size(); ++i) caps[i] = std::max(caps[i], then[i] - fallen);
    }

    const float cover = visualizer.cover ? 150.f * unit * (1.f + .05f * beat.punch - .03f * beat.inhale) : 0.f;
    const float rows = float(half) * .86f * std::min(visualizer.intensity, 1.3f);
    LightMap still(1, 6), lit(5, 1), capDots(1, 5);
    // The sheet covers the frame wherever the spectrum stands on it.
    int firstColumn = 0, lastColumn = kColumns - 1, firstRow = -half, lastRow = half;
    if (stage.moved) {
        firstColumn = std::max(int(std::floor(stage.visible.left() / pitch)), -kMostExtra);
        lastColumn = std::min(int(std::ceil(stage.visible.right() / pitch)), kColumns + kMostExtra);
        firstRow = std::max(int(std::floor((stage.visible.top() - center.y()) / pitch)), -kMostExtra);
        lastRow = std::min(int(std::ceil((stage.visible.bottom() - center.y()) / pitch)), kMostExtra);
    }
    for (int column = firstColumn; column <= lastColumn; ++column) {
        const float x = (float(column) + .5f) * pitch;
        const bool sounding = column >= 0 && column < kColumns;
        const float level = sounding ? live[std::size_t(column)] : 0.f, tall = level * rows;
        const float cap = sounding ? caps[std::size_t(column)] : 0.f, capRow = std::round(cap * rows);
        for (int row = firstRow; row <= lastRow; ++row) {
            SkPoint at{x, center.y() + float(row) * pitch};
            const float dx = at.x() - center.x(), dy = at.y() - center.y(), away = std::max(std::hypot(dx, dy), 1.f);
            if (cover > 0.f && away < cover + pitch * .7f) continue;
            float lift = 0.f;
            for (const Ripple& ripple : ripples) {
                const float d = (away - ripple.front) / ripple.width;
                if (d > -2.5f && d < 2.f) lift += ripple.strength * std::exp(-d * d * (d < 0.f ? 1.2f : 3.f));
            }
            lift = std::min(lift, 1.2f);
            at = {at.x() + dx / away * lift * 9.f * unit, at.y() + dy / away * lift * 9.f * unit};
            const float from = std::abs(float(row));
            const float inside = level > .05f ? std::clamp(tall - from + .8f, 0.f, 1.f) : 0.f;
            if (inside > 0.f) {
                // Fullest in the middle row, a little smaller towards the ends.
                const float along = from / std::max(tall, 1.f);
                const float r = pitch * (.13f + inside * (.31f - .10f * std::min(along, 1.f)) + .03f * lift);
                lit.at(std::min(along, .99f), 1.f)->addCircle(at.x(), at.y(), r);
            } else if (capRow >= 1.f && from == capRow) {
                if (SkPathBuilder* into = capDots.at(0.f, std::min(.35f + cap, 1.f)))
                    into->addCircle(at.x(), at.y(), pitch * (.2f + .04f * lift));
            } else if (SkPathBuilder* into = still.at(0.f, .2f + .8f * lift)) {
                into->addCircle(at.x(), at.y(), pitch * (.062f + .15f * lift));
            }
        }
    }

    SkPaint paint;
    paint.setAntiAlias(true);
    still.forEach([&](float, float brightness, const SkPath& path) {
        paint.setColor4f(withAlpha(mix(colors.a, kWhite, .4f), alpha * (.16f + .8f * brightness)));
        canvas.drawPath(path, paint);
    });
    {
        BloomLayer bloom(canvas, {{4.f * unit, .35f}, {20.f * unit, .4f + .3f * beat.punch}});
        lit.forEach([&](float along, float, const SkPath& path) {
            paint.setColor4f(withAlpha(mix(kWhite, mix(colors.a, colors.b, .45f), std::pow(along, 1.6f)), alpha));
            canvas.drawPath(path, paint);
        });
        capDots.forEach([&](float, float brightness, const SkPath& path) {
            paint.setColor4f(withAlpha(mix(colors.b, kWhite, .25f), alpha * brightness));
            canvas.drawPath(path, paint);
        });
    }
    if (visualizer.cover) {
        drawCover(canvas, *visualizer.cover, center, cover, alpha);
        SkPathBuilder rim;
        rim.addCircle(center.x(), center.y(), cover);
        strokeHot(canvas, rim.detach(), kWhite, (3.f + 3.f * beat.punch) * unit, alpha * .9f, 0.f);
    }
    placed.restore();
    if (visualizer.progress)
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .955f, kWhite, kWhite,
                        unit, alpha);
}

} // namespace subtitle::skia::viz
