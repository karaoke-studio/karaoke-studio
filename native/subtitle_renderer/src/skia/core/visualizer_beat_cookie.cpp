// Preset "beat_cookie", the hidden one: a homage to the round logo that bounces in the main menu
// of the rhythm game osu!, its movements measured on a recording of it. A disc with a white rim and
// the outlines of triangles rising in it; every beat presses it in a little and it swells again until
// the next. The spectrum stands around it, repeated five times and carried on by five bars every
// twentieth of a second, each bar sinking slowly, so that a note becomes a turning comb. In a chorus
// every beat lights up the face, and as it begins two streams of stars rise from below. The lettering
// is our own; a cover takes its place.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0xff66ab), rgb(0x8c66ff), rgb(0x43213f), rgb(0x120812)};

constexpr int kBars = 200, kRounds = 5, kCarry = 5;
constexpr float kStepMs = 50.f, kDecay = .0024f, kSink = .03f; // a bar loses this much of itself (and of `kSink`) a millisecond

float outQuint(float x) { return 1.f - std::pow(1.f - std::clamp(x, 0.f, 1.f), 5.f); }
float chorusAt(const VisualizerFeatures& features, float seconds) {
    return std::clamp((energyAt(features, double(seconds) * 1000.0) - .55f) / .3f, 0.f, 1.f);
}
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
            const float level = std::min(std::max(levels[std::size_t(source)] * (1.f + 3.0f * float(source) / kBars) - .12f, 0.f) * 1.35f, 1.1f);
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

// When the chorus under way began: on the first bar that was loud again after a quieter passage.
float chorusStart(const VisualizerFeatures& features, float until) {
    float began = -100.f;
    bool quiet = true;
    for (const VisualizerBeat& hit : features.beats) {
        if (hit.seconds > until) break;
        const float loud = chorusAt(features, hit.seconds);
        if (loud < .4f) quiet = true;
        if (quiet && hit.bar && loud > .85f) began = hit.seconds, quiet = false;
    }
    return began;
}

// Two streams of glowing stars from below, swept from outside inwards while they rise.
void starStreams(SkCanvas& canvas, float since, float width, float height, SkColor4f glow, float alpha) {
    constexpr int kStars = 120, kShades = 5;
    constexpr float kPouring = .95f;
    if (since < 0.f || since > kPouring + 1.4f) return;
    std::array<SkPathBuilder, kShades> shades;
    for (std::uint32_t star = 0; star < 2 * kStars; ++star) {
        const float born = float(star / 2) / float(kStars), age = since - born * kPouring;
        const float left = 1.f - age / (.95f + .45f * hash01(star, 0x57a2u));
        if (age <= 0.f || left <= 0.f) continue;
        const float side = star % 2 ? 1.f : -1.f, drift = .54f - 1.12f * born + .10f * (hash01(star, 0x57a3u) - .5f);
        const float rise = 1.52f + .12f * (hash01(star, 0x57a4u) - .5f);
        const SkPoint at{width * .5f + side * height * (.42f + .02f * (hash01(star, 0x57a5u) - .5f) + drift * age),
                         height * (1.03f - rise * age + .86f * age * age)};
        const float big = height * (.015f + .008f * hash01(star, 0x57a6u)), turn = 7.f * hash01(star, 0x57a7u) + side * 2.4f * age;
        SkPathBuilder& into = shades[std::size_t(std::min(int(std::min(left * 2.4f, 1.f) * kShades), kShades - 1))];
        for (int corner = 0; corner < 10; ++corner) {
            const SkPoint tip = polar(at, corner % 2 ? big * .56f : big, turn + float(corner) * kPi / 5.f);
            corner == 0 ? into.moveTo(tip) : into.lineTo(tip);
        }
        into.close();
    }
    SkPaint light;
    light.setAntiAlias(true);
    light.setBlendMode(SkBlendMode::kPlus);
    for (int shade = 0; shade < kShades; ++shade) {
        if (shades[std::size_t(shade)].isEmpty()) continue;
        const SkPath stars = shades[std::size_t(shade)].detach();
        const float strength = alpha * float(shade + 1) / float(kShades);
        light.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, height * .009f));
        light.setColor4f(withAlpha(glow, strength * .9f));
        canvas.drawPath(stars, light);
        light.setMaskFilter(nullptr);
        light.setColor4f(withAlpha(mix(glow, kWhite, .8f), strength * .85f));
        canvas.drawPath(stars, light);
    }
}

} // namespace

void drawBeatCookie(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                    float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float seconds = float(now / 1000.0), unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const float chorus = chorusAt(features, seconds);
    const SkPoint center{width * .5f, height * .5f};

    // Pressed in just before a beat, let go on it, back to its size as the next one comes.
    float press = 0.f, light = 0.f;
    for (std::size_t i = 0; i < features.beats.size(); ++i) {
        const VisualizerBeat& hit = features.beats[i];
        const float since = seconds - hit.seconds;
        if (since < -.06f) break;
        const float gap = i + 1 < features.beats.size() ? features.beats[i + 1].seconds - hit.seconds : .5f;
        const float left = 1.f - std::max(since, 0.f) / std::clamp(gap, .25f, 1.f);
        if (left <= 0.f) continue;
        const float force = (.55f + .45f * hit.strength) * (.5f + .5f * beat.energy);
        press = std::max(press, force * (since < 0.f ? 1.f - since * since / (.06f * .06f) : left * left));
        light = std::max(light, force * left * std::min(since / .03f + 1.f, 1.f));
    }
    const float size = (1.f - .024f * press) * (1.f - .04f * std::max(amplitudeAt(features, now) - .4f, 0.f));
    const float full = 330.f * unit, disc = full * size, rim = disc * .094f;

    SkPaint fill;
    fill.setAntiAlias(true);
    const float travel = seconds * .03f + .03f * float(frame.levelIntegral);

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
    }

    if (visualizer.decor) {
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

    {
        // Bars: every one drawn in all five rounds, light added to light where they overlap.
        const auto bars = standing(features, now);
        const float foot = disc * .95f, tall = 720.f * unit * visualizer.intensity * (.55f + .45f * chorus);
        const float half = foot * kPi / float(kBars) * .92f;
        SkPaint white;
        white.setAntiAlias(true);
        white.setBlendMode(SkBlendMode::kPlus);
        white.setColor4f(withAlpha(mix(kWhite, colors.a, .08f), alpha * .165f));
        for (int round = 0; round < kRounds; ++round) {
            SkPathBuilder path;
            for (int bar = 0; bar < kBars; ++bar) {
                const float level = bars[std::size_t(bar)];
                if (level < .004f) continue;
                const float at = (float(bar) / float(kBars) + float(round) / float(kRounds)) * 2.f * kPi;
                const SkVector out{std::cos(at), std::sin(at)}, across{-out.y() * half, out.x() * half};
                const SkPoint a = center + out * foot, b = center + out * (disc + tall * level / (1.f + .9f * level));
                path.moveTo(a - across).lineTo(b - across).lineTo(b + across).lineTo(a + across).close();
            }
            canvas.drawPath(path.detach(), white);
        }
    }

    // A pale copy left behind by every beat.
    forEachRecentBeat(features, now, .8f, [&](const VisualizerBeat& hit, int) {
        const float x = (seconds - hit.seconds) / .8f;
        fill.setColor4f(withAlpha(kWhite, alpha * .12f * hit.strength * (.35f + .65f * beat.energy) * (1.f - outQuint(x * .75f))));
        fill.setBlendMode(SkBlendMode::kPlus);
        canvas.drawCircle(center, full * (1.f + .045f * outQuint(x)), fill);
        fill.setBlendMode(SkBlendMode::kSrcOver);
    });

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
        // Outlines that fade away on their way up.
        line.setStrokeJoin(SkPaint::kMiter_Join);
        line.setStrokeWidth(2.8f * unit);
        const SkColor4f outline{.8f * colors.a.fR * colors.a.fR, .8f * colors.a.fG * colors.a.fG, .8f * colors.a.fB * colors.a.fB, 1.f};
        risingTriangles(canvas, box, 24, face * .30f, face * 1.10f, travel * 1.6f, 0xc00cu, [&](const SkPath& shape, float tone, float down) {
            line.setColor4f(withAlpha(outline, alpha * (.32f + .36f * tone) * std::clamp(down * 1.3f, 0.f, 1.f)));
            canvas.drawPath(shape, line);
        });
        // The rim throws its shadow on the face.
        fill.setShader(radial({center.x(), center.y() + face * .03f}, face * 1.04f, {withAlpha(shade(colors.a, .3f), 0.f), withAlpha(shade(colors.a, .3f), 0.f), withAlpha(shade(colors.a, .3f), alpha * .42f)}, {0.f, .92f, 1.f}));
        canvas.drawRect(box, fill);
        fill.setShader(nullptr);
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
            const float down = shadow ? .07f : 0.f;
            const SkColor4f tint = shadow ? withAlpha(shade(colors.a, .40f), alpha * .55f) : withAlpha(kWhite, alpha);
            const auto soft = shadow ? SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, .07f) : nullptr;
            line.setMaskFilter(soft);
            fill.setMaskFilter(soft);
            SkAutoCanvasRestore moved(&canvas, true);
            canvas.translate(-.10f, down);
            line.setColor4f(tint);
            canvas.drawPath(letters, line);
            fill.setColor4f(tint);
            canvas.drawCircle(-1.18f, -.66f, .20f, fill); // the dots of the i and the exclamation mark
            canvas.drawCircle(2.72f, .68f, .20f, fill);
        }
    }
    // In a chorus every beat lights the whole face, which dims again until the next.
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setColor4f(withAlpha(kWhite, alpha * .25f * chorus * light));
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

    if (visualizer.decor) {
        placed.restore(); // the streams belong to the picture, wherever the cookie is
        starStreams(canvas, seconds - chorusStart(features, seconds), width, height, mix(colors.a, kWhite, .55f), alpha);
    }
}

} // namespace subtitle::skia::viz
