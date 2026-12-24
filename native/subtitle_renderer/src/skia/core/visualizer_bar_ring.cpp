// Preset "bar_ring" (modelled on the standalone "Music Visualizer" by Cobalt, version 2): a ring
// of glowing square columns stands in black water, seen from above by a camera that slowly
// circles it. Each column is one stretch of the spectrum up to 1.5 kHz, its height the plain
// magnitude, so single notes shoot up beside columns that barely clear the water. The water
// throws back broken reflections and glitters where a column is lit; fine snow comes down.
// "Pulse": two rings on the song's beat, the outer one notes, the inner one bass; every beat
// sends a wave over the water, lifting the light as it passes, and pushes the camera on.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkVertices.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <functional>
#include <utility>

namespace subtitle::skia::viz {
namespace {

// The scene's units: a column is one wide, the water lies at height 0, the ring's middle is (0, 0).
constexpr float kRing = 17.f;
constexpr float kTall = 18.f;         // a column goes no higher
constexpr float kLeast = .25f;        // nor lower, so that the ring never opens
constexpr float kOrbit = 5.f;         // degrees per second
constexpr float kBin = 48000.f / 16384.f;
const SkColor4f kWhite{1, 1, 1, 1};

// How many bins of a 16384-point transform each column adds up, from the lowest: the kick has a
// column to itself, then notes get about one each, and the upper half of the ring takes wide bands.
struct Group {
    int columns, bins;
};
constexpr Group kGroups[] = {{1, 14}, {1, 1}, {1, 2}, {1, 1}, {1, 2}, {1, 1}, {1, 2}, {8, 3}, {8, 6}, {16, 10}, {13, 20}};
constexpr int kColumns = 52;

struct Vec {
    float x = 0, y = 0, z = 0; // right, up, away from the viewer
};

struct Camera {
    float sine, cosine, distance, zoom;
    SkPoint middle; // where the ring's middle appears
    Camera(float pitch, float distance_, float zoom_, SkPoint middle_)
        : sine(std::sin(pitch)), cosine(std::cos(pitch)), distance(distance_), zoom(zoom_), middle(middle_) {}
    float depth(Vec p) const { return distance - p.y * sine + p.z * cosine; }
    float unit(Vec p) const { return zoom / std::max(depth(p), 2.f); } // pixels per unit there
    SkPoint at(Vec p) const {
        const float k = unit(p);
        return {middle.x() + p.x * k, middle.y() - (p.y * cosine + p.z * sine) * k};
    }
    Vec eye() const { return {0.f, distance * sine, -distance * cosine}; }
};

struct Colors {
    SkColor4f body, crest, deep, glow, ground;
};

// The columns' own colours leave room for the halo that is added on top of them.
Colors faithful(const AudioVisualizer& visualizer) {
    const auto dim = [](SkColor4f c, float k) { return SkColor4f{c.fR * k, c.fG * k, c.fB * k, 1.f}; };
    const auto lamp = [&](SkColor4f main, SkColor4f accent, SkColor4f ground) {
        return Colors{dim(main, .66f), dim(mix(main, kWhite, .25f), .74f), dim(mix(main, accent, .7f), .55f), mix(main, accent, .8f), ground};
    };
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: {
        const auto& [main, accent, ground] = visualizer.custom;
        return lamp(main, mix(main, accent, .45f), ground);
    }
    case VisualizerScheme::Default:
        return {rgb(0x0078ec), rgb(0x0a98f4), rgb(0x0050dc), rgb(0x0030ff), rgb(0x000000)};
    case VisualizerScheme::Gold: return lamp(rgb(0xffa826), rgb(0xff5000), rgb(0x040200));
    case VisualizerScheme::Emerald: return lamp(rgb(0x1cf0a4), rgb(0x00a070), rgb(0x000302));
    case VisualizerScheme::Ruby: return lamp(rgb(0xff4a58), rgb(0xe00030), rgb(0x040001));
    case VisualizerScheme::Violet: return lamp(rgb(0xa070ff), rgb(0x5020ff), rgb(0x020005));
    case VisualizerScheme::Rose: return lamp(rgb(0xff62c0), rgb(0xf02090), rgb(0x040003));
    }
    return {};
}

struct Column {
    Vec foot;
    float height = 0, half = .5f, turn = 0; // half its width; turned about its own axis
    float light = 1.f;
    SkColor4f body, crest, deep;
};

// The faces of a column that look at the camera, as pairs of ground corners.
template <typename Visit>
void forEachSide(const Column& column, const Camera& camera, Visit&& visit) { // visit(a, b, lit)
    const Vec eye = camera.eye();
    for (int side = 0; side < 4; ++side) {
        const float angle = column.turn + float(side) * kPi * .5f;
        const float nx = std::sin(angle), nz = std::cos(angle), h = column.half;
        const Vec face{column.foot.x + nx * h, 0.f, column.foot.z + nz * h};
        const float tx = eye.x - face.x, tz = eye.z - face.z;
        const float facing = (nx * tx + nz * tz) / std::max(std::hypot(tx, tz), 1e-3f);
        if (facing <= 0.f) continue;
        visit(Vec{face.x - nz * h, 0.f, face.z + nx * h}, Vec{face.x + nz * h, 0.f, face.z - nx * h}, facing);
    }
}

SkPath quad(SkPoint a, SkPoint b, SkPoint c, SkPoint d) {
    SkPathBuilder path;
    path.moveTo(a).lineTo(b).lineTo(c).lineTo(d).close();
    return path.detach();
}

void drawColumn(SkCanvas& canvas, const Column& column, const Camera& camera, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    const float top = column.height;
    const float rise = std::clamp(top / kTall, 0.f, 1.f);
    const SkColor4f body = mix(column.deep, column.body, std::min(.35f + 2.6f * rise, 1.f));
    // Under the edges where two faces meet, or the ground would shine through between them.
    paint.setStrokeWidth(1.4f);
    paint.setColor4f({body.fR * column.light * .85f, body.fG * column.light * .85f, body.fB * column.light * .85f, alpha});
    std::array<SkPoint, 8> seams;
    std::size_t used = 0;
    Vec last{1e9f, 0, 0}, first = last;
    forEachSide(column, camera, [&](Vec a, Vec b, float) {
        if (used + 4 > seams.size()) return;
        seams[used++] = camera.at({a.x, top, a.z});
        seams[used++] = camera.at({b.x, top, b.z});
        const auto same = [](Vec p, Vec q) { return std::hypot(p.x - q.x, p.z - q.z) < 1e-2f; };
        const Vec* shared = same(b, first) ? &b : same(a, last) ? &a : nullptr;
        if (shared) {
            seams[used++] = camera.at(*shared);
            seams[used++] = camera.at({shared->x, top, shared->z});
        }
        first = a;
        last = b;
    });
    if (used > 0) canvas.drawPoints(SkCanvas::kLines_PointMode, {seams.data(), used}, paint);
    forEachSide(column, camera, [&](Vec a, Vec b, float facing) {
        const Vec above{a.x, top, a.z}, beside{b.x, top, b.z};
        const float shade = column.light * (.74f + .26f * facing);
        const auto lit = [&](SkColor4f c) { return SkColor4f{c.fR * shade, c.fG * shade, c.fB * shade, alpha}; };
        const SkPoint low = camera.at({(a.x + b.x) * .5f, 0.f, (a.z + b.z) * .5f});
        const SkPoint high = camera.at({(a.x + b.x) * .5f, std::max(top, .2f), (a.z + b.z) * .5f});
        paint.setShader(linear(low, high, {lit(mix(column.deep, body, .35f)), lit(body), lit(body)}, {0.f, .45f, 1.f}));
        canvas.drawPath(quad(camera.at(a), camera.at(b), camera.at(beside), camera.at(above)), paint);
    });
    // The top face, the brightest: a low column shows little else.
    std::array<SkPoint, 4> corners;
    for (int i = 0; i < 4; ++i) {
        const float angle = column.turn + (float(i) + .5f) * kPi * .5f, r = column.half * 1.41421f;
        corners[std::size_t(i)] = camera.at({column.foot.x + std::sin(angle) * r, top, column.foot.z + std::cos(angle) * r});
    }
    const SkColor4f crest = mix(body, column.crest, std::min(.25f + 1.8f * rise, 1.f));
    paint.setShader(nullptr);
    paint.setColor4f({crest.fR * column.light, crest.fG * column.light, crest.fB * column.light, alpha});
    canvas.drawPath(quad(corners[0], corners[1], corners[2], corners[3]), paint);
}

// Many small shaded pieces, drawn in one go in the order they came.
struct Mesh {
    std::vector<SkPoint> points;
    std::vector<SkColor> shades;
    void add(SkPoint a, SkPoint b, SkPoint c, SkColor shadeA, SkColor shadeB, SkColor shadeC) {
        points.insert(points.end(), {a, b, c});
        shades.insert(shades.end(), {shadeA, shadeB, shadeC});
    }
    void draw(SkCanvas& canvas, SkBlendMode mode) const {
        if (points.empty()) return;
        SkPaint paint;
        paint.setBlendMode(mode);
        canvas.drawVertices(SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(points.size()), points.data(), nullptr,
                                                 shades.data()), SkBlendMode::kDst, paint);
    }
};

// The column upside down in the water: cut into slices, each pushed aside by the ripples there,
// more and more the deeper it reaches, and lost altogether further down.
void addReflection(Mesh& mesh, const Column& column, const Camera& camera, double seconds, float swell,
                   float alpha) {
    const float depth = std::min(column.height, 11.f);
    const int slices = std::clamp(int(depth / .42f) + 1, 1, 26);
    const float step = depth / float(slices);
    const auto push = [&](float y) {
        const double wave = double(y) * 2.1 + double(column.foot.x) * .7 + double(column.foot.z) * .5;
        return swell * std::min(.10f + .075f * y, .62f)
            * (.65f * float(std::sin(wave * 1.7 - seconds * 3.1)) + .8f * smoothNoise(wave * .9 - seconds * 1.9, 0x3a7u));
    };
    for (int slice = 0; slice < slices; ++slice) {
        const float y = step * float(slice), mid = y + step * .5f;
        const float fade = std::exp(-mid / 4.6f) * std::min(1.f, 1.3f - mid / 11.f);
        const float gap = std::clamp(.75f + .55f * smoothNoise(double(mid) * 3.3 + double(column.foot.x) - seconds * 2.3, 0x51u), .25f, 1.f);
        const float seen = alpha * column.light * .50f * fade * (1.f + (gap - 1.f) * std::min(mid * .5f, 1.f));
        if (seen < .008f) continue;
        const SkColor shade = withAlpha(mix(column.body, column.deep, std::min(.45f + mid * .08f, 1.f)), seen).toSkColor();
        const float shift = push(mid);
        forEachSide(column, camera, [&](Vec a, Vec b, float) {
            const auto down = [&](Vec v, float at) { return camera.at({v.x + shift, -at, v.z}); };
            const SkPoint p = down(a, y), q = down(b, y), u = down(b, y + step * 1.06f), v = down(a, y + step * 1.06f);
            mesh.add(p, q, u, shade, shade, shade);
            mesh.add(p, u, v, shade, shade, shade);
        });
    }
}

// Glitter on the water: short level dashes that flash up where light falls on them.
// `lightAt(x, z)` is how much, about 0..1, and where it lies between the two colours.
template <typename LightAt>
void drawGlitter(SkCanvas& canvas, const Camera& camera, float turn, double seconds, int count, float from, float to,
                 SkColor4f a, SkColor4f b, float alpha, LightAt&& lightAt) {
    // Each a flat diamond, bright in the middle and gone at its corners: one draw for all of them.
    Mesh mesh;
    for (int i = 0; i < count; ++i) {
        const auto h = [&](std::uint32_t salt) { return hash01(std::uint32_t(i), salt); };
        const float r = std::sqrt(from * from + (to * to - from * from) * h(0x61u));
        const float angle = h(0x62u) * 2.f * kPi + turn;
        const Vec p{std::sin(angle) * r, 0.f, std::cos(angle) * r};
        const auto [light, tone] = lightAt(p);
        if (light < .02f) continue;
        const float flash = .5f + .5f * float(std::sin(seconds * (1.6 + 3.4 * double(h(0x63u))) + double(h(0x64u)) * 6.283));
        const float bright = std::min(light, 1.f) * (.22f + .78f * flash * flash * flash);
        if (bright < .03f) continue;
        const SkPoint at = camera.at(p);
        const float k = camera.unit(p), wide = k * (.09f + .20f * h(0x65u)), high = std::max(k * .058f, 1.f);
        const SkColor lit = withAlpha(mix(mix(a, b, tone), kWhite, .3f * bright), alpha * std::min(1.25f * bright, 1.f)).toSkColor();
        const SkColor dark = SkColorSetA(lit, 0);
        const SkPoint around[4] = {{at.x() - wide, at.y()}, {at.x(), at.y() - high}, {at.x() + wide, at.y()}, {at.x(), at.y() + high}};
        for (int corner = 0; corner < 4; ++corner) mesh.add(at, around[corner], around[(corner + 1) % 4], lit, dark, dark);
    }
    mesh.draw(canvas, SkBlendMode::kPlus);
}

// The light a column throws on the water at its foot.
void drawPool(SkCanvas& canvas, const Camera& camera, Vec foot, float reach, SkColor4f color, float alpha) {
    if (alpha < .01f) return;
    const SkPoint at = camera.at(foot);
    const float k = camera.unit(foot);
    SkMatrix flat = SkMatrix::Translate(at.x(), at.y());
    flat.preScale(k * reach, k * reach * camera.sine);
    SkPaint paint;
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(radial({0, 0}, 1.f, {withAlpha(color, alpha), withAlpha(color, alpha * .38f), withAlpha(color, alpha * .1f), withAlpha(color, 0.f)},
                           {0.f, .3f, .62f, 1.f}));
    canvas.save();
    canvas.concat(flat);
    canvas.drawRect(SkRect::MakeLTRB(-1, -1, 1, 1), paint);
    canvas.restore();
}

// Fine snow over the whole scene; it turns with the ring, so it belongs to the place.
void drawSnow(SkCanvas& canvas, const Camera& camera, float turn, double seconds, SkColor4f color, float unit, float alpha) {
    LightMap map(2, 6); // near flakes are out of focus
    forEachParticle(330, seconds, 11.f, .3f, 0x5e0fu, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float x = (h(1) - .5f) * 64.f + 1.6f * smoothNoise(seconds * .3, p.seed & 0xffffu) + 2.f * (h(5) - .5f) * p.age;
        const float z = (h(2) - .5f) * 64.f + 1.6f * smoothNoise(seconds * .3 + 40.0, p.seed & 0xffffu);
        const Vec at{x * std::cos(turn) + z * std::sin(turn), (1.f - p.age) * (14.f + 8.f * h(3)), z * std::cos(turn) - x * std::sin(turn)};
        if (camera.depth(at) < 9.f) return;
        const float size = std::min(camera.unit(at) * (.030f + .075f * h(4) * h(4)), 5.5f * unit);
        const float seen = std::min({p.age / .12f, (1.f - p.age) / .1f, 1.f}) * (.18f + .5f * h(6) * h(6));
        const float near = size > 2.6f * unit ? 1.f : 0.f;
        if (SkPathBuilder* path = map.at(near * .9f, seen * (near > 0.f ? .55f : 1.f)))
            path->addCircle(camera.at(at).x(), camera.at(at).y(), std::max(size, .55f * unit));
    });
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    map.forEach([&](float tone, float bright, const SkPath& path) {
        (void)tone;
        paint.setColor4f(withAlpha(color, alpha * bright));
        canvas.drawPath(path, paint);
    });
}

// A circle lying on the water, from `from` to `to` turns clockwise from the far side.
SkPath circleOnWater(const Camera& camera, float radius, float from = 0.f, float to = 1.f) {
    SkPathBuilder path;
    const int steps = std::max(int(std::ceil(140.f * (to - from))), 2);
    for (int i = 0; i <= steps; ++i) {
        const float angle = (from + (to - from) * float(i) / float(steps)) * 2.f * kPi;
        const SkPoint at = camera.at({std::sin(angle) * radius, 0.f, std::cos(angle) * radius});
        i == 0 ? path.moveTo(at) : path.lineTo(at);
    }
    return path.detach();
}

// Playback progress as a line on the water inside the ring, filling clockwise from the far side.
void drawProgress(SkCanvas& canvas, const AudioVisualizer& visualizer, const Camera& camera, int tMs, float radius,
                  SkColor4f color, float unit, float alpha) {
    const float done = progressAt(visualizer, tMs);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(std::max(1.5f * unit, .8f));
    paint.setColor4f(withAlpha(color, .22f * alpha));
    canvas.drawPath(circleOnWater(camera, radius), paint);
    if (done <= 0.f) return;
    paint.setStrokeWidth(std::max(2.6f * unit, 1.f));
    paint.setColor4f(withAlpha(mix(color, kWhite, .3f), .9f * alpha));
    canvas.drawPath(circleOnWater(camera, radius, 0.f, std::max(done, .001f)), paint);
    const float angle = done * 2.f * kPi;
    drawHotDot(canvas, camera.at({std::sin(angle) * radius, 0.f, std::cos(angle) * radius}), 4.f * unit, color, alpha);
}

// The cover hangs in the middle, just over the water, with its own faint reflection.
void drawFloatingCover(SkCanvas& canvas, const AudioVisualizer& visualizer, const Camera& camera, float size, float alpha) {
    constexpr float kNear = -3.6f; // a little towards the viewer, clear of the far columns
    const float k = camera.unit({0, size, kNear}), radius = size * k;
    const SkPoint middle = camera.at({0, size + .6f, kNear}), water = camera.at({0, 0, kNear});
    const float under = 2.f * water.y() - middle.y();
    const SkRect area = SkRect::MakeLTRB(middle.x() - radius * 1.2f, under - radius * 1.2f, middle.x() + radius * 1.2f, under + radius * 1.2f);
    canvas.saveLayer(area, nullptr);
    canvas.save();
    canvas.translate(0.f, 2.f * water.y());
    canvas.scale(1.f, -1.f);
    drawCover(canvas, visualizer, middle, radius, alpha);
    canvas.restore();
    SkPaint fade;
    fade.setBlendMode(SkBlendMode::kDstIn);
    fade.setShader(linear({0, under - radius}, {0, under + radius * .5f}, {{0, 0, 0, .34f}, {0, 0, 0, 0}}, {0.f, 1.f}));
    canvas.drawRect(area, fade);
    canvas.restore();
    drawCover(canvas, visualizer, middle, radius, alpha);
}

// One height per column, 0..1. 1 is what the loudest columns reach over the song.
std::vector<float> columnLevels(const VisualizerFrame& frame) {
    std::vector<float> levels(std::size_t(kColumns), 0.f), most(std::size_t(kColumns), 0.f);
    if (!frame.features) return levels;
    const LinearSpectrum& source = frame.features->spectrum;
    if (source.hz.size() < 2 || frame.spectrum.size() != source.hz.size()) return levels;
    int bin = 1, column = 0;
    std::size_t next = 1;
    for (const Group& group : kGroups)
        for (int i = 0; i < group.columns; ++i, ++column)
            for (int k = 0; k < group.bins; ++k, ++bin) {
                const float hz = float(bin) * kBin;
                if (hz < source.hz.front()) continue;
                while (next + 1 < source.hz.size() && source.hz[next] < hz) ++next;
                const float t = std::clamp((hz - source.hz[next - 1]) / (source.hz[next] - source.hz[next - 1]), 0.f, 1.f);
                levels[std::size_t(column)] += frame.spectrum[next - 1] * (1.f - t) + frame.spectrum[next] * t;
                most[std::size_t(column)] += source.peaks[next - 1] * (1.f - t) + source.peaks[next] * t;
            }
    // A few columns may run into the ceiling, as they do in the original; the faint edges of a
    // lone note may not.
    std::vector<float> ordered = most;
    std::nth_element(ordered.begin(), ordered.begin() + 5, ordered.end(), std::greater<>());
    const float loudest = *std::max_element(most.begin(), most.end());
    const float gain = 1.f / std::max({ordered[5], .3f * loudest, .02f});
    // Slightly steeper than the plain magnitude: this spectrum smears a loud note wider than theirs.
    for (float& level : levels) level = std::pow(level * gain, 1.35f);
    return levels;
}

void drawScene(SkCanvas& canvas, const AudioVisualizer& visualizer, std::vector<Column>& columns, const Camera& camera,
               double seconds, float swell, float unit, float glow, SkColor4f tint, float coverSize, float alpha) {
    std::sort(columns.begin(), columns.end(), [](const Column& a, const Column& b) { return a.foot.z > b.foot.z; });
    const auto front = visualizer.cover
        ? std::find_if(columns.begin(), columns.end(), [](const Column& c) { return c.foot.z < 0.f; }) : columns.end();
    {
        BloomLayer bloom(canvas, unit, glow, 1.f, tint);
        Mesh reflections;
        for (const Column& column : columns) addReflection(reflections, column, camera, seconds, swell, alpha);
        reflections.draw(canvas, SkBlendMode::kSrcOver);
        for (auto it = columns.begin(); it != front; ++it) drawColumn(canvas, *it, camera, alpha);
        bloom.finish();
    }
    if (!visualizer.cover) return;
    drawFloatingCover(canvas, visualizer, camera, coverSize, alpha);
    BloomLayer bloom(canvas, unit, glow, 1.f, tint);
    for (auto it = front; it != columns.end(); ++it) drawColumn(canvas, *it, camera, alpha);
    bloom.finish();
}

void drawFaithful(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                  float height, float alpha) {
    const Colors colors = faithful(visualizer);
    const double seconds = double(tMs - visualizer.startMs) / 1000.0;
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .54f};
    if (visualizer.background) canvas.drawColor(withAlpha(colors.ground, alpha), SkBlendMode::kSrcOver);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stageFor(visualizer, center, width, height).matrix);
    const Camera camera(.706f, 42.6f, 1020.f * unit, center);

    // The circling camera, seen from the camera: the ring turns the other way.
    const float turn = float(std::fmod(seconds * double(kOrbit), 360.0)) * kPi / 180.f;
    const auto levels = columnLevels(frame);
    std::vector<Column> columns;
    std::array<float, kColumns> heights{};
    for (int i = 0; i < kColumns; ++i) {
        const float tall = std::min(levels[std::size_t(i)] * visualizer.intensity, 1.f);
        const float angle = 2.f - float(i) * 2.f * kPi / float(kColumns) - turn;
        heights[std::size_t(i)] = tall;
        columns.push_back({{std::sin(angle) * kRing, 0.f, std::cos(angle) * kRing}, kLeast + (kTall - kLeast) * tall,
                           .5f, -turn, 1.f, colors.body, colors.crest, colors.deep});
    }
    drawGlitter(canvas, camera, -turn, seconds, 6500, 3.f, 30.f, colors.glow, colors.body, alpha, [&](Vec p) {
        const float along = (2.f - turn - std::atan2(p.x, p.z)) / (2.f * kPi) * float(kColumns);
        const float r = std::hypot(p.x, p.z);
        float light = .035f;
        const int nearest = int(std::lround(along));
        for (int k = -4; k <= 4; ++k) {
            const int i = ((nearest + k) % kColumns + kColumns) % kColumns;
            const float aside = (along - float(nearest + k)) * 2.f * kPi * std::min(r, kRing) / float(kColumns), h = heights[std::size_t(i)];
            const float d = aside * aside + (r - kRing) * (r - kRing), reach = 1.8f + 6.5f * h;
            light += (.10f + 1.5f * h) * std::exp(-d / (reach * reach));
        }
        return std::pair{light, std::min(light * .8f, 1.f)};
    });
    for (int i = 0; i < kColumns; ++i)
        drawPool(canvas, camera, columns[std::size_t(i)].foot, 4.5f + 6.f * heights[std::size_t(i)], colors.glow,
                 alpha * .62f * std::min(1.8f * heights[std::size_t(i)], 1.f));
    if (visualizer.progress) drawProgress(canvas, visualizer, camera, tMs, kRing - 3.2f, colors.body, unit, alpha);
    drawScene(canvas, visualizer, columns, camera, seconds, 1.f, unit, .95f, withAlpha(colors.glow, .9f), 4.6f, alpha);
    if (visualizer.decor) drawSnow(canvas, camera, -turn, seconds, {.72f, .78f, .86f, 1.f}, unit, alpha);
}

constexpr PulsePalette kPulse{{.05f, .80f, 1.f, 1.f}, {1.f, .24f, .62f, 1.f}, {.030f, .052f, .150f, 1.f}, {.004f, .006f, .020f, 1.f}};
constexpr int kOuter = 60, kInner = 24;
constexpr float kInnerRing = 8.6f, kWaveSeconds = 1.5f;

void drawPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
               float height, float alpha) {
    const PulsePalette colors = pulsePalette(visualizer, kPulse);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs), seconds = now / 1000.0;
    const float unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const SkPoint center{width * .5f, height * .55f};
    if (visualizer.background) {
        SkPaint paint;
        const SkMatrix ground = groundMatrix(visualizer, width, height);
        paint.setShader(radial({width * .5f, height * .56f}, std::hypot(width, height) * .55f,
                               {withAlpha(mix(colors.bgOuter, colors.bgInner, .75f + .25f * beat.energy), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .3f), alpha), withAlpha(colors.bgOuter, alpha)},
                               {0.f, .5f, 1.f}, &ground));
        canvas.drawPaint(paint);
    }
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stageFor(visualizer, center, width, height).matrix);
    // The camera dips and climbs over half a minute, and leans in on the beat.
    const float pitch = .60f + .11f * float(std::sin(seconds * .21));
    const Camera camera(pitch, 42.f * (1.f - .035f * beat.punch + .022f * beat.inhale), 1050.f * unit, center);
    const float turn = float(std::fmod(seconds * .05 + double(beat.turns) * .105, 2.0 * double(kPi)));

    // From one light to the other by way of the deep hue between them, not through grey.
    const SkColor4f between{.5f * (colors.a.fR + colors.b.fR) * .9f, .5f * (colors.a.fG + colors.b.fG) * .42f,
                            std::min(.5f * (colors.a.fB + colors.b.fB) * 1.15f, 1.f), 1.f};
    const auto toneOf = [&](float t) { return t < .5f ? mix(colors.a, between, t * 2.f) : mix(between, colors.b, t * 2.f - 1.f); };
    // Low to high, and quickly back again, so the ring closes without a seam.
    const auto roundTone = [](float column) {
        const float t = column / float(kOuter);
        return std::clamp(t < .82f ? t / .82f : (1.f - t) / .18f, 0.f, 1.f);
    };
    const auto shadeOf = [](SkColor4f c, float k) { return SkColor4f{c.fR * k, c.fG * k, c.fB * k, 1.f}; };

    struct Wave {
        float radius, strength;
    };
    std::vector<Wave> waves;
    forEachRecentBeat(features, now, kWaveSeconds, [&](const VisualizerBeat& hit, int) {
        const float age = float(seconds - double(hit.seconds)) / kWaveSeconds;
        waves.push_back({3.f + 29.f * (1.f - (1.f - age) * (1.f - age) * .55f - .45f * (1.f - age)),
                         (hit.bar ? 1.f : .62f) * (.45f + .55f * hit.strength) * std::pow(1.f - age, 1.4f)});
    });
    const auto lifted = [&](float r) { // by the waves passing there
        float sum = 0.f;
        for (const Wave& wave : waves) sum += wave.strength * std::exp(-(r - wave.radius) * (r - wave.radius) / 2.6f);
        return std::min(sum, 1.2f);
    };

    const auto notes = NoteMap(features, kOuter, 65.f, 3200.f).at(now, 7);
    std::vector<Column> columns;
    std::array<float, kOuter> heights{};
    const float outerLift = lifted(kRing), innerLift = lifted(kInnerRing);
    for (int i = 0; i < kOuter; ++i) {
        const float tall = std::min(notes[std::size_t(i)] * visualizer.intensity, 1.1f);
        const float angle = turn + float(i) * 2.f * kPi / float(kOuter), pitchTone = roundTone(float(i));
        const SkColor4f body = shadeOf(toneOf(pitchTone), .86f);
        heights[std::size_t(i)] = tall;
        columns.push_back({{std::sin(angle) * kRing, 0.f, std::cos(angle) * kRing},
                           kLeast + 13.f * tall * (.86f + .20f * beat.punch) + .9f * outerLift, .56f, angle,
                           std::min(.40f + 1.5f * tall + .35f * outerLift, 1.f), body, mix(body, kWhite, .38f),
                           mix(shadeOf(body, .55f), between, .25f)});
    }
    // The inner ring: bass, the two halves alike, so it breathes as one body.
    const int bands = int(frame.bands.size());
    for (int i = 0; i < kInner; ++i) {
        const int fold = std::min(i, kInner - i);
        const int band = std::min(fold * std::max(bands / 40, 1), std::max(bands - 1, 0));
        const float bass = bands > 0 ? frame.bands[std::size_t(band)] : 0.f;
        const float tall = std::min(bass * bass * (.35f + .85f * beat.punch) * visualizer.intensity, 1.2f);
        const float angle = -turn * 1.5f + float(i) * 2.f * kPi / float(kInner);
        const SkColor4f body = shadeOf(mix(colors.b, between, .5f * float(fold) / float(kInner)), .74f);
        columns.push_back({{std::sin(angle) * kInnerRing, 0.f, std::cos(angle) * kInnerRing}, .3f + 4.2f * tall + .7f * innerLift, .62f,
                           angle, std::min(.42f + .8f * tall + .3f * innerLift, 1.f), body, mix(body, kWhite, .30f),
                           mix(shadeOf(body, .45f), between, .35f)});
    }

    // The waves themselves, then the glitter they and the columns stir up.
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    for (const Wave& wave : waves) {
        const SkPath ring = circleOnWater(camera, wave.radius);
        const SkColor4f color = mix(colors.b, colors.a, std::min(wave.radius / 24.f, 1.f));
        for (const auto& [wide, share] : {std::pair{46.f, .10f}, std::pair{16.f, .22f}, std::pair{3.4f, .95f}}) {
            paint.setStrokeWidth(wide * unit);
            paint.setColor4f(withAlpha(color, alpha * share * wave.strength));
            canvas.drawPath(ring, paint);
        }
    }
    drawGlitter(canvas, camera, turn, seconds, 6500, 2.f, 33.f, colors.a, colors.b, alpha, [&](Vec p) {
        const float r = std::hypot(p.x, p.z);
        float along = (std::atan2(p.x, p.z) - turn) / (2.f * kPi);
        along = (along - std::floor(along)) * float(kOuter);
        float light = .05f + 1.3f * lifted(r);
        const int nearest = int(std::lround(along));
        for (int k = -3; k <= 3; ++k) {
            const float aside = (along - float(nearest + k)) * 2.f * kPi * std::min(r, kRing) / float(kOuter);
            const float h = heights[std::size_t(((nearest + k) % kOuter + kOuter) % kOuter)], reach = 1.5f + 4.f * h;
            light += 1.1f * h * std::exp(-(aside * aside + (r - kRing) * (r - kRing)) / (reach * reach));
        }
        return std::pair{light, roundTone(along)};
    });
    for (std::size_t i = 0; i < columns.size(); ++i) {
        const float tall = std::min(columns[i].height / 13.f, 1.f);
        drawPool(canvas, camera, columns[i].foot, 3.f + 6.f * tall, columns[i].body, alpha * .30f * std::min(1.5f * std::max(tall - .05f, 0.f), 1.f));
    }
    if (visualizer.progress) drawProgress(canvas, visualizer, camera, tMs, 12.8f, colors.a, unit, alpha);
    drawScene(canvas, visualizer, columns, camera, seconds, 1.f + .8f * outerLift, unit, .58f + .22f * beat.punch,
              SkColor4f{0, 0, 0, 0}, 3.6f + .25f * beat.punch, alpha);
    if (visualizer.decor) drawSnow(canvas, camera, turn, seconds, mix(colors.a, kWhite, .6f), unit, alpha * .9f);
}
} // namespace

void drawBarRing(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                 float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse)
        drawPulse(canvas, visualizer, frame, tMs, width, height, alpha);
    else
        drawFaithful(canvas, visualizer, frame, tMs, width, height, alpha);
}

} // namespace subtitle::skia::viz
