// Preset "led_equalizer", shape "pulse": not modelled on a template. The spectrum of this very
// moment stands in front, pitch running from left to right; what sounded before it recedes
// towards the horizon line by line, so a melody leaves a mountain range behind. Silent bands
// are flat ground. Every beat leaves a bright line across and swells the sun behind it all.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0x18c4ff), rgb(0xff3fa8), rgb(0x141a5c), rgb(0x03040f)};

constexpr int kBands = 60;
constexpr float kRowMs = 45.f, kPastSeconds = 2.7f;

struct View {
    float width, horizon, front, unit;
    float depth(float age) const { return 1.f + .62f * age; }
    float ground(float z) const { return horizon + (front - horizon) / z; }
    float left(float z) const { return width * .5f - width * .485f / z; }
    float right(float z) const { return width * .5f + width * .485f / z; }
};

// The level at a share of the way across, peaks rounded off just enough not to look jagged.
float levelAt(const std::vector<float>& bands, float across) {
    const float x = std::clamp(across, 0.f, 1.f) * float(bands.size() - 1);
    const std::size_t i = std::min(std::size_t(x), bands.size() - 2);
    const float t = x - float(i);
    return bands[i] + (bands[i + 1] - bands[i]) * (.35f * t + .65f * t * t * (3.f - 2.f * t));
}

// Flat ground at both ends, and a note filling two bands still ends in one point.
std::vector<float> ridge(const NoteMap& notes, double ms) {
    std::vector<float> bands = notes.at(ms, 2);
    for (std::size_t i = 1; i + 2 < bands.size(); ++i)
        if (bands[i] > .1f && std::abs(bands[i] - bands[i + 1]) < .15f * bands[i] && bands[i - 1] < bands[i] && bands[i + 2] < bands[i + 1])
            (bands[i - 1] < bands[i + 2] ? bands[i] : bands[i + 1]) *= .75f;
    bands.insert(bands.begin(), 2, 0.f);
    bands.insert(bands.end(), 2, 0.f);
    return bands;
}

void drawSky(SkCanvas& canvas, const PulsePalette& colors, const Rhythm& beat, const View& view, float height,
             float alpha) {
    SkPaint paint;
    paint.setShader(linear({0, 0}, {0, height},
                           {withAlpha(colors.bgOuter, alpha),
                            withAlpha(mix(colors.bgOuter, colors.bgInner, .75f + .25f * beat.energy), alpha),
                            withAlpha(mix(colors.bgOuter, colors.bgInner, .25f), alpha), withAlpha(colors.bgOuter, alpha)},
                           {0.f, view.horizon / height + .12f, view.horizon / height + .3f, 1.f}));
    canvas.drawPaint(paint);
}

// Stars above the horizon, a few of them twinkling on each beat.
void drawStars(SkCanvas& canvas, const Rhythm& beat, double seconds, const View& view, const SkMatrix& ground,
               float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    for (int i = 0; i < 130; ++i) {
        const auto h = [i](std::uint32_t salt) { return hash01(std::uint32_t(i), salt ^ 0x57a2u); };
        const SkPoint at{view.width * h(1), view.horizon * 1.25f * std::pow(h(2), .8f)};
        const float twinkle = .5f + .5f * smoothNoise(seconds * .9, std::uint32_t(i) + 900u);
        const float flash = h(3) < .3f ? beat.punch : 0.f;
        paint.setColor4f(withAlpha(kWhite, alpha * (.12f + .4f * twinkle * h(4) + .6f * flash)
                                               * (1.f - .8f * at.y() / (view.horizon * 1.25f))));
        canvas.drawCircle(ground.mapPoint(at), (.8f + 1.5f * h(5) * h(5) + 1.2f * flash) * view.unit, paint);
    }
}

void drawSun(SkCanvas& canvas, const PulsePalette& colors, const AudioVisualizer& visualizer, const Rhythm& beat,
             const View& view, float height, float alpha) {
    const float radius = height * .19f * (.95f + .05f * beat.energy) * (1.f + .06f * beat.punch - .03f * beat.inhale);
    const SkPoint center{view.width * .5f, view.horizon + height * .015f};
    SkPaint paint;
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setAntiAlias(true);
    const float glow = alpha * (.22f + .12f * beat.energy + .4f * beat.punch);
    paint.setShader(radial(center, radius * 3.f,
                           {withAlpha(colors.b, glow), withAlpha(colors.b, glow * .8f), withAlpha(colors.b, glow * .2f),
                            withAlpha(colors.b, 0.f)},
                           {0.f, .3f, .55f, 1.f}));
    canvas.drawCircle(center, radius * 3.f, paint);
    if (visualizer.cover) {
        drawCover(canvas, visualizer, center, radius, alpha);
    } else {
        // Sliced by dark bars that widen downwards and sink with the beats.
        SkAutoCanvasRestore restore(&canvas, true);
        for (int i = 0; i < 9; ++i) {
            const float at = (float(i) + beat.turns - std::floor(beat.turns)) / 9.f;
            const float y = center.y() - radius * .25f + radius * 1.25f * at;
            canvas.clipRect(SkRect::MakeLTRB(center.x() - radius * 1.1f, y, center.x() + radius * 1.1f,
                                             y + radius * .085f * at),
                            SkClipOp::kDifference, true);
        }
        paint.setBlendMode(SkBlendMode::kSrcOver);
        paint.setShader(linear({0, center.y() - radius}, {0, center.y() + radius},
                               {withAlpha(mix(colors.b, SkColor4f{1, .85f, .45f, 1}, .75f), alpha),
                                withAlpha(mix(colors.b, SkColor4f{1, .5f, .4f, 1}, .3f), alpha),
                                withAlpha(mix(colors.b, colors.a, .35f), alpha * .9f)},
                               {0.f, .5f, 1.f}));
        canvas.drawCircle(center, radius, paint);
    }
    SkPathBuilder rim;
    rim.addCircle(center.x(), center.y(), radius);
    strokeHot(canvas, rim.detach(), mix(colors.b, kWhite, .35f), (2.f + 3.f * beat.punch) * view.unit,
              alpha * (.35f + .6f * beat.punch), .6f);
}

struct Row {
    double ms = 0;
    float beat = 0; // how hard a beat this row stands for, 0 for the rows in between
    bool bar = false;
};
} // namespace

void drawRidgePulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame&, int tMs, float width,
                    float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const View view{width, height * .36f, height * .83f, unit};
    const NoteMap notes(features, kBands, 50.f, 5200.f);
    const float tall = height * .40f * std::min(visualizer.intensity, 1.5f);

    const Stage stage = stageFor(visualizer, {width * .5f, view.front}, width, height);
    if (visualizer.background) {
        View sky = view; // the light over the horizon follows the mountains
        const SkMatrix ground = groundMatrix(visualizer, width, height);
        if (stage.moved)
            sky.horizon = std::clamp(groundHeight(ground, stage.map({width * .5f, view.horizon})), height * .1f, height * .68f);
        {
            SkAutoCanvasRestore turned(&canvas, true);
            canvas.concat(ground);
            drawSky(canvas, colors, beat, sky, height, alpha);
        }
        if (visualizer.decor) drawStars(canvas, beat, now / 1000.0, sky, ground, alpha);
    }
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);

    // From the front backwards, remembering how high the ground already reaches in every column:
    // whatever a later row has below that is hidden behind the earlier ones.
    std::vector<Row> rows{{now}};
    for (auto k = std::int64_t(std::floor(now / kRowMs)); k >= 0; --k) {
        if (now - double(k) * kRowMs > kPastSeconds * 1000.0) break;
        rows.push_back({double(k) * kRowMs});
    }
    forEachRecentBeat(features, now, kPastSeconds, [&](const VisualizerBeat& b, int) {
        rows.push_back({double(b.seconds) * 1000.0, b.strength, b.bar});
    });
    std::sort(rows.begin(), rows.end(), [](const Row& a, const Row& b) { return a.ms > b.ms; });

    const float step = 4.f * unit;
    const int columns = int(width / step) + 1;
    std::vector<float> top(std::size_t(columns), 1e9f);
    LightMap lines(4, 7), beats(1, 5), bars(1, 5);
    SkPathBuilder slopes, face, crest;
    for (std::size_t r = 0; r < rows.size(); ++r) {
        const Row& row = rows[r];
        const float age = float((now - row.ms) / 1000.0), z = view.depth(age);
        const auto bands = ridge(notes, row.ms);
        const float left = view.left(z), right = view.right(z), ground = view.ground(z);
        const float far = std::clamp(1.f - age / kPastSeconds, 0.f, 1.f), fade = std::sqrt(far);
        const int first = std::max(int(std::ceil(left / step)), 0), last = std::min(int(right / step), columns - 1);
        bool drawing = false;
        SkPoint previous{};
        for (int c = first; c <= last; ++c) {
            const float x = float(c) * step;
            const float level = levelAt(bands, (x - left) / (right - left));
            const float y = ground - tall * level / z;
            float& hidden = top[std::size_t(c)];
            const bool visible = y < hidden;
            if (r == 0) c == first ? crest.moveTo(x, y) : crest.lineTo(x, y);
            if (visible && drawing && r > 0) {
                const float shine = std::min(level * 1.35f, 1.f);
                SkPathBuilder* into = row.beat > 0.f
                    ? (row.bar ? bars : beats).at(0.f, fade * std::min(.25f + .75f * row.beat, 1.f))
                    : lines.at(1.f / z, fade * (.16f + .84f * std::sqrt(shine)));
                if (into) into->moveTo(previous).lineTo(x, y);
                // The lit slope between this ridge and the one hiding its foot.
                if (level > .06f && hidden < 1e8f && row.beat <= 0.f)
                    slopes.addRect(SkRect::MakeLTRB(x - step, y, x, std::min(hidden, ground)));
            }
            previous = {x, y};
            drawing = visible;
            hidden = std::min(hidden, y);
        }
    }

    const auto across = [&](float strength, float white) {
        return linear({0, 0}, {width, 0},
                      {withAlpha(mix(colors.a, kWhite, white), strength), withAlpha(mix(colors.a, colors.b, .5f), strength),
                       withAlpha(mix(colors.b, kWhite, white), strength)},
                      {.1f, .5f, .9f});
    };
    // The sun stands behind the mountains. It is part of the scenery, so it stays away from a
    // picture of the user's own, unless it is there to carry the cover.
    if ((visualizer.background && visualizer.decor) || visualizer.cover) {
        SkAutoCanvasRestore restore(&canvas, true);
        SkPathBuilder sky;
        const SkRect& seen = stage.visible;
        const float ground = view.ground(view.depth(kPastSeconds));
        sky.moveTo(seen.left() - 10.f, seen.top() - 10.f);
        if (stage.moved) sky.lineTo(seen.left() - 10.f, ground).lineTo(0.f, ground);
        for (int c = 0; c < columns; ++c)
            sky.lineTo(float(c) * step, std::min(top[std::size_t(c)], ground));
        if (stage.moved) sky.lineTo(width, ground).lineTo(seen.right() + 10.f, ground);
        sky.lineTo(seen.right() + 10.f, seen.top() - 10.f).close();
        canvas.clipPath(sky.detach(), true);
        drawSun(canvas, colors, visualizer, beat, view, height, alpha);
    }
    {
        BloomLayer bloom(canvas, unit, .5f + .3f * beat.punch, 1.3f);
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setBlendMode(SkBlendMode::kPlus);
        paint.setShader(across(1.f, 0.f));
        paint.setAlphaf(alpha * .15f);
        canvas.drawPath(slopes.detach(), paint);

        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeCap(SkPaint::kRound_Cap);
        paint.setShader(across(1.f, .12f));
        lines.forEach([&](float near, float brightness, const SkPath& path) {
            paint.setStrokeWidth((.7f + 1.9f * near) * unit);
            paint.setAlphaf(alpha * brightness);
            canvas.drawPath(path, paint);
        });
        paint.setShader(nullptr);
        for (LightMap* map : {&beats, &bars}) {
            const SkColor4f tint = mix(map == &bars ? colors.b : colors.a, kWhite, .55f);
            map->forEach([&](float, float brightness, const SkPath& path) {
                paint.setStrokeWidth((map == &bars ? 3.2f : 2.f) * unit);
                paint.setColor4f(withAlpha(tint, alpha * brightness * (map == &bars ? .95f : .6f)));
                canvas.drawPath(path, paint);
            });
        }

        // The live spectrum, lit from below, with its reflection in the ground before it.
        const SkPath edge = crest.detach();
        const auto closed = [&](float y) {
            SkPathBuilder shape(edge);
            shape.lineTo(view.right(1.f), y).lineTo(view.left(1.f), y).close();
            return shape.detach();
        };
        SkPaint fill;
        fill.setAntiAlias(true);
        fill.setBlendMode(SkBlendMode::kPlus);
        const auto down = [&](float from, float to, float strong, float weak) {
            return linear({0, from}, {0, to}, {withAlpha(kWhite, strong), withAlpha(kWhite, weak)}, {0.f, 1.f});
        };
        fill.setShader(SkShaders::Blend(SkBlendMode::kModulate, across(1.f, 0.f), down(view.front - tall, view.front, .75f, .06f)));
        fill.setAlphaf(alpha);
        canvas.drawPath(closed(view.front), fill);
        strokeHot(canvas, edge, mix(colors.a, kWhite, .35f), (3.4f + 1.2f * beat.punch) * unit, alpha, .9f);
        {
            SkAutoCanvasRestore restore(&canvas, true);
            canvas.translate(0.f, view.front * 1.38f + 4.f * unit);
            canvas.scale(1.f, -.38f);
            fill.setShader(SkShaders::Blend(SkBlendMode::kModulate, across(1.f, 0.f), down(view.front - tall, view.front, .02f, .4f)));
            canvas.drawPath(closed(view.front), fill);
        }
    }
    placed.restore();
    if (visualizer.progress)
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .955f,
                        mix(colors.a, kWhite, .5f), colors.a, unit, alpha);
}

} // namespace subtitle::skia::viz
