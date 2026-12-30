#pragma once
// Building blocks shared by the audio visualizer presets. Everything here is a
// pure function of the frame time and the sampled audio features: no state is
// carried between frames, so any frame can be drawn on its own (preview seeks,
// parallel export workers) and always looks the same.
#include "audio_visualizer.h"
#include "include/core/SkColor.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkPath.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPoint.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"
#include "include/core/SkShader.h"

#include <cmath>
#include <cstdint>
#include <initializer_list>
#include <vector>

class SkCanvas;
class SkImage;

namespace subtitle::skia::viz {

constexpr float kPi = 3.14159265358979f;

SkColor4f rgb(std::uint32_t value, float alpha = 1.f);
SkColor4f withAlpha(SkColor4f color, float alpha);
SkColor4f mix(SkColor4f a, SkColor4f b, float t);

sk_sp<SkShader> radial(SkPoint center, float radius, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops, const SkMatrix* local = nullptr);
sk_sp<SkShader> linear(SkPoint from, SkPoint to, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops);

// Uniform hash in [0, 1).
float hash01(std::uint32_t index, std::uint32_t salt);
// Smooth deterministic noise in about [-1, 1].
float smoothNoise(double t, std::uint32_t seed);
SkPoint polar(SkPoint center, float radius, float angle);

// Analysis bands grouped into `count` drawn bands, each keeping its group's peak,
// blended with its neighbours and shaped so quiet bands stay low. Returns exactly `count` values.
std::vector<float> displayHeights(const std::vector<float>& bands, int count, float scale, float intensity);

// `count` levels spread evenly in Hz from `low` to `high`, as AE's Audio Spectrum spreads its
// bands: linear magnitudes, not decibels, so single notes stand up and the space between them
// falls back to nothing. 1 is the loudest the range gets over the song (briefly exceeded);
// `width` averages the energy over that many Hz around every level.
std::vector<float> linearRow(const VisualizerFrame& frame, float low, float high, int count, float width = 0.f);

// The same from 100 ms windows (20 Hz to 7 kHz): neighbouring notes run together, but every
// attack shows at once. 1 is the loudest 100 Hz to 1 kHz get over the song whatever the range,
// so rows of different ranges keep their proportions; `low` may be above `high`.
std::vector<float> snapRow(const VisualizerFrame& frame, float low, float high, int count);

// A spectrum bent around a circle, as AE's Audio Spectrum follows a round mask: band 0 sits at
// `start` (radians, clockwise from the right) and the bands run anticlockwise round to it again.
struct SpectrumRing {
    enum class Style { Bars, Line, Dots };
    float low = 100.f, high = 1000.f; // Hz, evenly spaced
    int count = 121;
    float radius = 0.f;
    float height = 0.f; // at level 1
    Style style = Style::Bars;
    bool outside = true, inside = false; // a Line on both sides swings between them
    float start = -kPi * .5f;
};
// Strokes for Bars and Line; for Dots, points to be stroked with round caps.
SkPath spectrumRing(const VisualizerFrame& frame, const SpectrumRing& ring, SkPoint center);
// The same along a horizontal line from `left` to `right` at height `y`.
SkPath spectrumLine(const VisualizerFrame& frame, const SpectrumRing& ring, float left, float right, float y);

// Four colours spread from four points and blended across the whole frame.
struct ColorPoint {
    SkPoint at;
    SkColor4f color;
};
void drawFourColors(SkCanvas& canvas, const ColorPoint (&points)[4], float width, float height, float alpha,
                    float brightness = 1.f);

SkColor4f hsv(float degrees, float saturation, float value);
// The same colour with its hue turned; a preset's other schemes keep its contrasts this way.
SkColor4f turnHue(SkColor4f color, float degrees);

// The clock particles and drifting elements run on: wall time plus a share of the
// accumulated loudness, so motion speeds up while the music is loud without any
// per-frame state.
double motionClock(int tMs, const VisualizerFrame& frame, float drive);

// Visits `count` recycling particles. Each lives `life` clock seconds (scaled per
// particle by `lifeSpread`), starts at its own phase and is re-seeded every cycle.
struct Particle {
    int index = 0;
    std::uint32_t seed = 0; // differs per particle and per life cycle
    float age = 0;          // 0..1 through the current life
};
template <typename Visit>
void forEachParticle(int count, double clock, float life, float lifeSpread, std::uint32_t salt, Visit&& visit) {
    for (int index = 0; index < count; ++index) {
        const float own = life * (1.f + lifeSpread * (hash01(std::uint32_t(index), salt ^ 0x1f3du) * 2.f - 1.f));
        const double position = clock / double(own) + double(hash01(std::uint32_t(index), salt ^ 0x77a1u));
        const double cycle = std::floor(position);
        Particle particle;
        particle.index = index;
        particle.age = float(position - cycle);
        particle.seed = std::uint32_t(index) * 0x9e3779b1u ^ std::uint32_t(std::int64_t(cycle) * 0x85ebca6bLL) ^ salt;
        visit(particle);
    }
}

struct NeonColors {
    SkColor4f core, glow, fill;
};
// Neon look: an optional additive fill, two blurred additive glow passes and a thin bright core.
void drawNeon(SkCanvas& canvas, const SkPath& outline, const SkPath* fill, const NeonColors& colors, float unit,
              float alpha, float flash, float glowScale = 1.f);

// A camera that breathes with the kick and shakes a little on beats.
SkMatrix cameraMatrix(int tMs, const VisualizerFrame& frame, SkPoint center, float unit, float zoomAmount,
                      float shakeAmount, float swayDegrees);

// A light source: hot core, soft halo, slowly turning star rays and a thin halo ring.
void drawStarFlare(SkCanvas& canvas, SkPoint center, SkColor4f tint, float unit, float strength, int tMs,
                   float size = 1.f);

// An image filling a circle (centre-cropped), with a soft darkening towards the rim.
// The cover stays upright and readable however the spectrum is turned.
void drawCover(SkCanvas& canvas, const AudioVisualizer& visualizer, SkPoint center, float radius, float alpha);

// The linear loudness at any moment, not just this frame's: 1 is the song's loudest, 0 before it starts.
float amplitudeAt(const VisualizerFeatures& features, double audioMs);

// How loud the passage around a moment is, 0 (a quiet verse) to 1 (a chorus).
float energyAt(const VisualizerFeatures& features, double audioMs);

// Where the music stands on its beat grid. Everything is continuous in time and worked out from
// the whole song, so a picture can draw breath before a beat it knows is coming.
struct Rhythm {
    float energy = 0;  // the passage, as energyAt
    float punch = 0;   // 1 on a hard beat, gone within a third of a second; weaker in quiet passages
    float inhale = 0;  // rises over the last moment before a beat, let go on it
    float turns = 0;   // beats so far, each easing in as a step: for things that move notch by notch
};
Rhythm rhythmAt(const VisualizerFeatures& features, double audioMs);

// How many beats the song's bars have.
int beatsPerBar(const VisualizerFeatures& features);

// A step through the bar, for pictures cut into as many parts as the song is counted in: when it
// falls, and where it leads in turns - a whole number on the first beat of a bar.
struct Strike {
    float seconds = 0, target = 0;
    bool bar = false, beat = true; // `beat` is false for the steps in between, in 6/8
};
// `parts` steps to a bar, `division` of them to a beat.
std::vector<Strike> strikes(const VisualizerFeatures& features, int parts, int division, float until);

// Which pitches are sounding, and nothing else: what the "pulse" shapes draw. `count` bands evenly
// spaced in pitch; each is measured mostly against what it reaches over the song, so a melody
// shows beside the bass, and whatever half of the bands do at a moment counts as silence.
class NoteMap {
public:
    NoteMap(const VisualizerFeatures& features, int count, float lowHz, float highHz);
    // One level per band: 0 for most of them, up to 1.1 for the loudest notes. Every band
    // rings on for `hold` steps of 28 ms.
    std::vector<float> at(double audioMs, int hold = 1) const;
    int count() const { return count_; }

private:
    struct Source {
        const LinearSpectrum* spectrum = nullptr;
        std::vector<std::size_t> bin; // five samples per band, each between this bin and the next...
        std::vector<float> share;     // ...this far along
        std::vector<float> gain;      // per band
    };
    Source source(const LinearSpectrum& spectrum) const;
    void read(const Source& source, double audioMs, std::vector<float>& out) const;
    int count_;
    float low_, high_;
    Source notes_, struck_;
};

// Where the user has put the spectrum. Everything belonging to it is drawn through `matrix`;
// grounds, scenery and progress bars keep to the frame.
struct Stage {
    SkMatrix matrix;
    SkRect visible;    // the frame, seen from inside `matrix`: what encloses it if it is turned
    std::array<SkPoint, 4> corners; // of the frame, likewise
    bool moved = false;
    SkPoint map(SkPoint point) const { return matrix.mapPoint(point); }
    // From `center` to the furthest corner still to be seen, never less than `least`.
    float reach(SkPoint center, float least) const;
};
// `anchor` keeps its place while the spectrum is resized: its centre, or the foot of its columns.
Stage stageFor(const AudioVisualizer& visualizer, SkPoint anchor, float width, float height);
// Turns a ground that has an up and a down along with the spectrum, still covering the frame.
SkMatrix groundMatrix(const AudioVisualizer& visualizer, float width, float height);
// The height within that ground of a point of the frame.
float groundHeight(const SkMatrix& ground, SkPoint point);

// Two contrasting lights over a near-black ground, for the "pulse" shapes. The default scheme is
// the preset's own.
struct PulsePalette {
    SkColor4f a, b, bgInner, bgOuter;
};
PulsePalette pulsePalette(const AudioVisualizer& visualizer, const PulsePalette& own);

// Collects many small shapes into few draws, sorted by tone (0..1) and brightness (0..1].
class LightMap {
public:
    LightMap(int tones, int levels) : tones_(tones), levels_(levels), paths_(std::size_t(tones * levels)) {}
    // Where a shape this bright goes; null when it is too dim to see.
    SkPathBuilder* at(float tone, float brightness) {
        const int level = int(std::ceil(std::min(brightness, 1.f) * float(levels_) - .35f));
        if (level <= 0) return nullptr;
        const int column = std::min(std::max(int(tone * float(tones_)), 0), tones_ - 1);
        return &paths_[std::size_t(column * levels_ + level - 1)];
    }
    template <typename Visit>
    void forEach(Visit&& visit) { // visit(tone, brightness, path)
        for (int tone = 0; tone < tones_; ++tone)
            for (int level = 0; level < levels_; ++level) {
                SkPathBuilder& path = paths_[std::size_t(tone * levels_ + level)];
                if (!path.isEmpty())
                    visit((float(tone) + .5f) / float(tones_), float(level + 1) / float(levels_), path.detach());
            }
    }

private:
    int tones_, levels_;
    std::vector<SkPathBuilder> paths_;
};

// Visits the beats of the last `seconds`, oldest first, with their index in the song.
template <typename Visit>
void forEachRecentBeat(const VisualizerFeatures& features, double audioMs, float seconds, Visit&& visit) {
    const float now = float(audioMs / 1000.0);
    for (std::size_t index = 0; index < features.beats.size() && features.beats[index].seconds <= now; ++index)
        if (now - features.beats[index].seconds < seconds) visit(features.beats[index], int(index));
}

// How far playback is through the visualizer window, 0..1.
float progressAt(const AudioVisualizer& visualizer, int tMs);
// A thin track with a glowing filled part and head.
void drawProgressBar(SkCanvas& canvas, float progress, float left, float right, float y, SkColor4f track,
                     SkColor4f fill, float unit, float alpha);
// The same as an arc, clockwise from the top.
void drawProgressArc(SkCanvas& canvas, float progress, SkPoint center, float radius, SkColor4f track, SkColor4f fill,
                     float unit, float alpha);

void drawSongInfo(SkCanvas& canvas, const AudioVisualizer& visualizer, int tMs, float width, float height, float alpha);

// Everything drawn while this is alive goes through the existing subtitle post
// filters (chromatic split and anamorphic flare), restricted to the content bounds
// on Raster canvases.
class LensLayer {
public:
    LensLayer(SkCanvas& canvas, int tMs, SkPoint center, float unit, float chromatic, float flare);
    ~LensLayer();
    LensLayer(const LensLayer&) = delete;
    LensLayer& operator=(const LensLayer&) = delete;
    // Composites the filtered content; without it the content is restored unfiltered.
    void finish();

private:
    struct Impl;
    Impl* impl_ = nullptr;
};

// Bloom like a stack of After Effects glows: everything drawn while this is alive is
// composited with three additive blurred copies (tight, medium and wide), so bright
// strokes get hot halos without blurring each path on its own.
class BloomLayer {
public:
    // `tint` (when its alpha is above zero) colours the halos by brightness, so white-hot
    // cores still glow in the palette colour; its alpha sets how much.
    BloomLayer(SkCanvas& canvas, float unit, float strength, float spread = 1.f, SkColor4f tint = {0, 0, 0, 0});
    // Two or three halos of your own: blur radius in pixels and gain.
    struct Halo {
        float sigma = 0, gain = 0;
    };
    BloomLayer(SkCanvas& canvas, std::initializer_list<Halo> halos);
    ~BloomLayer();
    BloomLayer(const BloomLayer&) = delete;
    BloomLayer& operator=(const BloomLayer&) = delete;
    void finish();

private:
    struct Impl;
    Impl* impl_ = nullptr;
};

// A neon stroke for use inside a BloomLayer: a coloured body and a near-white core,
// both additive, so overlaps and the core burn towards white.
void strokeHot(SkCanvas& canvas, const SkPath& path, SkColor4f color, float width, float alpha, float heat = .8f,
               float blur = 0.f);
// Light-emitting dot: a white core inside a coloured soft disc.
void drawHotDot(SkCanvas& canvas, SkPoint center, float radius, SkColor4f color, float alpha);
// An out-of-focus highlight: a soft disc (or hexagon) with a slightly brighter rim.
void drawBokeh(SkCanvas& canvas, SkPoint center, float radius, SkColor4f color, float alpha, bool hexagon = false);

// A thin glass splinter tumbling in 3D: `turn` spins it in the picture plane, `tilt`
// (radians) turns it about its long axis so it flattens and shows its bright edges.
struct Shard {
    SkPoint center;
    float size = 0, turn = 0, tilt = 0, alpha = 0, blur = 0;
    std::uint32_t seed = 0;
    bool square = false;
    bool triangle = false;  // a compact, roughly equilateral triangle instead of a long sliver
    float face = 1.f;       // scales the face fill: low values give a hollow outline
};
void drawShard(SkCanvas& canvas, const Shard& shard, SkColor4f edge, SkColor4f face);
// A small translucent cube seen at any angle, its nearer edges lit. `flat` draws one face of it only.
void drawCube(SkCanvas& canvas, SkPoint center, float side, float yaw, float pitch, float roll, SkColor4f color,
              float blur, bool flat = false);

// Record sleeves, vinyl, tape and instant prints, with optional custom artwork.
void drawPlayerCover(SkCanvas& canvas, const CoverElement& cover, const AudioVisualizer& visualizer,
                     int tMs, const SkRect& box, float scale);

// The spectrum, progress bar, cover and song name the user has placed on the picture.
void drawElements(SkCanvas& canvas, const AudioVisualizer& visualizer, int tMs, float width, float height, float alpha,
                  const AudioVisualizer::DrawSong& song);

void drawNeonRing(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha);
// Every preset's "pulse" shape: pictures of their own, on the song's beat grid.
void drawNeonPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                   float width, float height, float alpha);
void drawRidgePulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                    float width, float height, float alpha);
void drawTunnelPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                     float width, float height, float alpha);
void drawDustPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                   float width, float height, float alpha);
void drawDotPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha);
void drawRadarPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                    float width, float height, float alpha);
void drawLedEqualizer(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha);
void drawParticleHalo(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha);
void drawAudioTunnel(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                     float width, float height, float alpha);
void drawHudRadar(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha);
void drawTwinWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha);
void drawBarRing(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                 float width, float height, float alpha);
void drawStarClock(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                   float width, float height, float alpha);
void drawBeatCookie(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                    float width, float height, float alpha);
void drawDotWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                 float width, float height, float alpha);

} // namespace subtitle::skia::viz
