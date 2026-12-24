// Preset "beat_cookie", the hidden one: a homage to the round logo that bounces in the main menu
// of the rhythm game osu!. A disc with a white rim and triangles rising in it; on every beat it is
// pressed in and springs back, leaving a pale copy of itself behind. The spectrum stands around it,
// repeated five times and carried on by five bars every twentieth of a second, each bar sinking
// slowly, so that a note becomes a turning comb. Rings close in on the rim and meet it on the first
// beat of every bar. The lettering is our own; a cover takes its place.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0xff66ab), rgb(0x8c66ff), rgb(0x43213f), rgb(0x120812)};

constexpr int kBars = 200, kRounds = 5, kCarry = 5;
constexpr float kStepMs = 50.f, kDecay = .0024f, kSink = .03f; // a bar loses this much of itself (and of `kSink`) a millisecond

float outQuint(float x) { return 1.f - std::pow(1.f - std::clamp(x, 0.f, 1.f), 5.f); }
SkColor4f shade(SkColor4f color, float by) { return {color.fR * by, color.fG * by, color.fB * by, color.fA}; }

SkPath circle(SkPoint center, float radius) {
    SkPathBuilder path;
    path.addCircle(center.x(), center.y(), radius);
    return path.detach();
}

// The bars as they stand now: the highest of what every update of the last second left behind.
std::vector<float> standing(const VisualizerFeatures& features, double now) {
    std::vector<float> bars(kBars, 0.f);
    const int latest = int(std::floor(now / kStepMs));
    for (int step = std::max(latest - 24, 0); step <= latest; ++step) {
        const float since = float(now - double(step) * kStepMs);
        VisualizerFrame heard;
        heard.features = &features;
        heard.snap = spectrumAt(features.snap, double(step) * kStepMs + 50.0);
        const auto levels = snapRow(heard, 40.f, 6500.f, kBars);
        const float left = std::exp(-kDecay * since), rise = std::min(since / 35.f, 1.f);
        for (int bar = 0; bar < kBars; ++bar) {
            const int source = (bar + step * kCarry) % kBars;
            // Treble is far weaker than bass; lifted, it shows between the tall bars. What is left of
            // the hiss between the notes would only blur the rim.
            const float level = std::min(std::max(levels[std::size_t(source)] * (1.f + 3.5f * float(source) / kBars) - .07f, 0.f) * 1.05f, 1.1f);
            bars[std::size_t(bar)] = std::max(bars[std::size_t(bar)], ((level + kSink) * left - kSink) * rise);
        }
    }
    return bars;
}

// Triangles rising through a box, every one at its own size, shade and pace. `travel` is how far
// the quickest have come, in box heights.
template <typename Paint>
void risingTriangles(SkCanvas& canvas, SkRect box, int count, float least, float most, float travel, std::uint32_t salt, Paint&& paint) {
    for (std::uint32_t one = 0; one < std::uint32_t(count); ++one) {
        const float share = hash01(one, salt), size = least + (most - least) * share * share;
        const float tall = size * .866f, way = box.height() + tall;
        const float path = hash01(one, salt + 1) + travel * (.45f + .55f * hash01(one, salt + 2));
        const float lap = std::floor(path);
        const std::uint32_t seed = one * 7919u + std::uint32_t(std::int64_t(lap)) * 104729u;
        const float x = box.left() + box.width() * hash01(seed, salt + 3), y = box.bottom() + tall - (path - lap) * way;
        SkPathBuilder shape;
        shape.moveTo(x, y - tall).lineTo(x + size * .5f, y).lineTo(x - size * .5f, y).close();
        paint(shape.detach(), hash01(seed, salt + 4), (y - box.top()) / box.height());
    }
}

// "Lin-K!" in round strokes, set in a box 5.02 wide and 1.4 high about the origin.
SkPath lettering() {
    SkPathBuilder path;
    path.moveTo(-2.51f, -.7f).lineTo(-2.51f, .7f).lineTo(-1.75f, .7f);
    path.moveTo(-1.18f, -.18f).lineTo(-1.18f, .7f);
    path.moveTo(-.62f, .7f).lineTo(-.62f, -.18f);
    path.moveTo(-.62f, .22f).cubicTo(-.62f, -.32f, .20f, -.32f, .20f, .22f).lineTo(.20f, .7f);
    path.moveTo(.66f, .12f).lineTo(1.02f, .12f);
    path.moveTo(1.46f, -.7f).lineTo(1.46f, .7f);
    path.moveTo(2.16f, -.7f).lineTo(1.46f, .08f).lineTo(2.18f, .7f);
    path.moveTo(2.72f, -.7f).lineTo(2.72f, .22f);
    return path.detach();
}

} // namespace

void drawBeatCookie(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                    float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float seconds = float(now / 1000.0), unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const float chorus = std::clamp((beat.energy - .55f) / .3f, 0.f, 1.f);
    const SkPoint center{width * .5f, height * .5f};

    // Pressed in just before a beat, let go on it: over within two beats.
    float press = 0.f;
    for (const VisualizerBeat& hit : features.beats) {
        const float since = seconds - hit.seconds;
        if (since < -.06f) break;
        if (since > 1.6f) continue;
        const float force = hit.strength * (hit.bar ? 1.f : .75f) * (.45f + .55f * beat.energy);
        press = std::max(press, force * (since < 0.f ? 1.f - since * since / (.06f * .06f) : 1.f - outQuint(since / .85f)));
    }
    const float size = (1.f - .055f * press) * (1.f - .03f * std::max(amplitudeAt(features, now) - .4f, 0.f)) * (1.f + .02f * chorus);
    const float full = 305.f * unit, disc = full * size, rim = disc * .092f;

    SkPaint fill;
    fill.setAntiAlias(true);
    const float travel = seconds * .035f + .022f * beat.turns + .03f * float(frame.levelIntegral);

    if (visualizer.background) {
        fill.setShader(linear({0, 0}, {0, height}, {withAlpha(mix(colors.bgInner, colors.a, .05f * beat.punch), alpha), withAlpha(colors.bgOuter, alpha)}, {0.f, 1.f}));
        canvas.drawPaint(fill);
        fill.setShader(nullptr);
        risingTriangles(canvas, SkRect::MakeWH(width, height), 46, 90.f * unit, 520.f * unit, travel * .55f, 0x05a0u,
                        [&](const SkPath& shape, float tone, float down) {
                            const SkColor4f tint = mix(colors.b, colors.a, tone);
                            fill.setColor4f(withAlpha(tint, alpha * (.030f + .055f * tone) * std::clamp(down + .15f, 0.f, 1.f) * (1.f + 1.1f * beat.punch)));
                            canvas.drawPath(shape, fill);
                        });
        // The edges of the picture flash: both on a bar, turn and turn about on the beats of a chorus.
        fill.setBlendMode(SkBlendMode::kPlus);
        forEachRecentBeat(features, now, .9f, [&](const VisualizerBeat& hit, int index) {
            const float since = seconds - hit.seconds;
            const float strength = hit.strength * (.25f + .75f * beat.energy) * std::min(since / .04f, 1.f) * std::exp(-since / .22f);
            for (const bool left : {true, false}) {
                if (!hit.bar && (chorus <= 0.f || (index % 2 == 0) != left)) continue;
                const float edge = left ? 0.f : width, inside = left ? width * .2f : width * .8f;
                fill.setShader(linear({edge, 0}, {inside, 0}, {withAlpha(colors.a, alpha * strength * (hit.bar ? .42f : .34f * chorus)), withAlpha(colors.a, 0.f)}, {0.f, 1.f}));
                canvas.drawRect(SkRect::MakeLTRB(std::min(edge, inside), 0, std::max(edge, inside), height), fill);
            }
        });
        fill.setShader(nullptr);
        fill.setBlendMode(SkBlendMode::kSrcOver);
    }

    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    SkPaint line;
    line.setAntiAlias(true);
    line.setStyle(SkPaint::kStroke_Style);

    if (visualizer.decor) {
        // A chorus throws up stars from below on both sides, bar by bar.
        fill.setBlendMode(SkBlendMode::kPlus);
        forEachRecentBeat(features, now, 2.2f, [&](const VisualizerBeat& hit, int index) {
            const float loud = std::clamp((energyAt(features, double(hit.seconds) * 1000.0) - .55f) / .3f, 0.f, 1.f);
            if (!hit.bar || loud <= 0.f) return;
            const float since = seconds - hit.seconds;
            for (std::uint32_t star = 0; star < 44; ++star) {
                const std::uint32_t seed = std::uint32_t(index) * 977u + star;
                const float age = since - .28f * hash01(seed, 1), side = star % 2 ? 1.f : -1.f;
                if (age <= 0.f) continue;
                const float left = 1.f - age / (1.1f + .8f * hash01(seed, 2));
                if (left <= 0.f) continue;
                const SkPoint at{center.x() + side * (.30f * width - (hash01(seed, 3) - .3f) * 420.f * unit * age),
                                 height * 1.02f - (1050.f + 620.f * hash01(seed, 4)) * unit * age + 820.f * unit * age * age};
                const float big = (7.f + 10.f * hash01(seed, 5)) * unit * (.5f + .5f * left), turn = seconds * 3.f + float(star);
                SkPathBuilder shape;
                for (int corner = 0; corner < 10; ++corner) {
                    const SkPoint tip = polar(at, corner % 2 ? big * .45f : big, turn + float(corner) * kPi / 5.f);
                    corner == 0 ? shape.moveTo(tip) : shape.lineTo(tip);
                }
                fill.setColor4f(withAlpha(mix(hash01(seed, 6) < .5f ? colors.a : colors.b, kWhite, .45f), alpha * loud * std::min(left * 1.6f, 1.f) * .9f));
                canvas.drawPath(shape.close().detach(), fill);
            }
        });
        fill.setBlendMode(SkBlendMode::kSrcOver);
    }

    {
        // Bars: every one drawn in all five rounds, light added to light where they overlap.
        const auto bars = standing(features, now);
        const float foot = disc * .95f, tall = 560.f * unit * visualizer.intensity * (.62f + .38f * chorus);
        const float half = foot * kPi / float(kBars) * .66f;
        SkPaint light;
        light.setAntiAlias(true);
        light.setBlendMode(SkBlendMode::kPlus);
        light.setColor4f(withAlpha(mix(kWhite, colors.a, .30f), alpha * (.17f + .10f * beat.punch * chorus)));
        for (int round = 0; round < kRounds; ++round) {
            SkPathBuilder path;
            for (int bar = 0; bar < kBars; ++bar) {
                const float level = bars[std::size_t(bar)];
                if (level < .004f) continue;
                const float at = (float(bar) / float(kBars) + float(round) / float(kRounds)) * 2.f * kPi;
                const SkVector out{std::cos(at), std::sin(at)}, across{-out.y() * half, out.x() * half};
                const SkPoint a = center + out * foot, b = center + out * (foot + (disc - foot) + tall * level);
                path.moveTo(a - across).lineTo(b - across).lineTo(b + across).lineTo(a + across).close();
            }
            canvas.drawPath(path.detach(), light);
        }
    }

    // Pale copies left behind by the beats.
    forEachRecentBeat(features, now, .8f, [&](const VisualizerBeat& hit, int) {
        const float x = (seconds - hit.seconds) / .8f, strength = hit.strength * (hit.bar ? 1.f : .7f) * (.35f + .65f * beat.energy);
        fill.setColor4f(withAlpha(kWhite, alpha * .30f * strength * (1.f - outQuint(x * .75f))));
        fill.setBlendMode(SkBlendMode::kPlus);
        canvas.drawCircle(center, full * (1.f + (hit.bar ? .20f : .11f) * outQuint(x)), fill);
        fill.setBlendMode(SkBlendMode::kSrcOver);
    });

    // Rings closing in, to meet the rim on the first beat of the bar.
    if (visualizer.decor)
        for (const VisualizerBeat& hit : features.beats) {
            const float ahead = hit.seconds - seconds;
            if (ahead > .9f) break;
            if (ahead < 0.f || !hit.bar) continue;
            const float near = 1.f - ahead / .9f;
            line.setStrokeWidth((3.f + 4.f * near) * unit);
            line.setColor4f(withAlpha(mix(colors.b, kWhite, .5f), alpha * .75f * near * near * hit.strength));
            canvas.drawCircle(center, full * (1.f + 1.05f * (1.f - near)), line);
        }

    // The cookie: its shadow, the rim, the face.
    fill.setShader(radial({center.x(), center.y() + 8.f * unit}, disc * 1.12f, {withAlpha({0, 0, 0, 1}, alpha * .55f), withAlpha({0, 0, 0, 1}, alpha * .55f), withAlpha({0, 0, 0, 1}, 0.f)}, {0.f, .86f, 1.f}));
    canvas.drawCircle({center.x(), center.y() + 8.f * unit}, disc * 1.12f, fill);
    fill.setShader(nullptr);
    fill.setColor4f(withAlpha(kWhite, alpha));
    canvas.drawCircle(center, disc, fill);
    const float face = disc - rim;
    if (visualizer.cover) {
        drawCover(canvas, visualizer, center, face, alpha);
    } else {
        SkAutoCanvasRestore clipped(&canvas, true);
        canvas.clipPath(circle(center, face), true);
        const SkRect box = SkRect::MakeLTRB(center.x() - face, center.y() - face, center.x() + face, center.y() + face);
        fill.setShader(linear({0, box.top()}, {0, box.bottom()}, {withAlpha(colors.a, alpha), withAlpha(shade(colors.a, .80f), alpha)}, {0.f, 1.f}));
        canvas.drawRect(box, fill);
        fill.setShader(nullptr);
        risingTriangles(canvas, box, 34, face * .16f, face * .85f, travel * 1.9f, 0xc00cu, [&](const SkPath& shape, float tone, float) {
            fill.setColor4f(withAlpha(tone < .5f ? mix(colors.a, kWhite, .55f) : shade(colors.a, .62f), alpha * (.10f + .20f * std::abs(tone - .5f) * 2.f)));
            canvas.drawPath(shape, fill);
        });
        // The lettering stays readable however the picture is turned.
        canvas.translate(center.x(), center.y());
        canvas.scale(visualizer.mirror ? -1.f : 1.f, visualizer.flip ? -1.f : 1.f);
        canvas.rotate(-visualizer.rotation);
        const float em = face * .292f;
        canvas.scale(em, em);
        const SkPath letters = lettering();
        line.setStrokeCap(SkPaint::kRound_Cap);
        line.setStrokeJoin(SkPaint::kRound_Join);
        line.setStrokeWidth(.34f);
        for (const bool shadow : {true, false}) {
            const float down = shadow ? .05f : 0.f;
            const SkColor4f tint = shadow ? withAlpha(shade(colors.a, .45f), alpha * .45f) : withAlpha(kWhite, alpha);
            SkAutoCanvasRestore moved(&canvas, true);
            canvas.translate(-.10f, down);
            line.setColor4f(tint);
            canvas.drawPath(letters, line);
            fill.setColor4f(tint);
            canvas.drawCircle(-1.18f, -.66f, .20f, fill); // the dots of the i and the exclamation mark
            canvas.drawCircle(2.72f, .68f, .20f, fill);
        }
    }
    // A beat lights the whole face for a moment in a chorus.
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setColor4f(withAlpha(kWhite, alpha * (.05f + .20f * chorus) * beat.punch));
    canvas.drawCircle(center, face, fill);

    if (visualizer.progress) {
        // How far the song is, let into the rim.
        const float radius = disc - rim * .5f, wide = rim * .34f;
        const SkRect box = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius, center.y() + radius);
        SkPathBuilder path;
        path.addArc(box, -90.f, std::max(progressAt(visualizer, tMs), .002f) * 359.9f);
        line.setStrokeCap(SkPaint::kRound_Cap);
        line.setStrokeWidth(wide);
        line.setColor4f(withAlpha(mix(colors.a, kWhite, .15f), alpha));
        canvas.drawPath(path.detach(), line);
    }
}

} // namespace subtitle::skia::viz
