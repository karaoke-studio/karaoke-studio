#pragma once
#include "visualizer_elements.h"
#include "include/core/SkColor.h"
#include "include/core/SkImage.h"
#include "include/core/SkPath.h"
#include "include/core/SkRefCnt.h"

#include <array>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

class SkCanvas;
namespace subtitle::skia {
struct LinearSpectrum {
    int rate = 40;
    int frames = 0;
    std::vector<float> hz;     // ascending bin frequencies
    std::vector<float> peaks;  // a high percentile of every bin over the whole song
    std::vector<float> values; // frames * bins, row major
};

// One beat of the song's steady grid.
struct VisualizerBeat {
    float seconds = 0, strength = 0; // strength 0..1: how hard the beat is hit
    bool bar = false;                // the first beat of a bar
};

// Audio features analysed ahead of time by Python (LKVZ file), resampled per
// frame here. Every value is 0..1 except the waveform (-1..1) and the
// monotonically increasing level integral (seconds of full-scale loudness).
struct VisualizerFeatures {
    int rate = 120;
    int frames = 0;
    int bands = 0;
    int points = 0;
    int durationMs = 0;
    float lowHz = 20.f, highHz = 20000.f; // what the bands span, evenly spaced in pitch
    std::vector<float> bandValues; // frames * bands, row major
    std::vector<float> level, low, high, beat, pulse;
    std::vector<float> amplitude; // linear loudness of the last moment, 1 at the song's loudest
    std::vector<float> energy;    // loudness of the passage (a few seconds): low in a verse, 1 in a chorus
    std::vector<VisualizerBeat> beats; // in time order; silence has none
    std::vector<double> levelIntegral;
    std::vector<float> waveform; // frames * points
    // Linear magnitudes at their own, lower frame rates: `spectrum` separates neighbouring
    // notes (10 Hz to 2 kHz, windows of a few hundred ms), `snap` follows every note's attack
    // (20 Hz to 7 kHz, 100 ms windows).
    LinearSpectrum spectrum, snap;
};

enum class VisualizerPreset { LedEqualizer, NeonRing, AudioTunnel, ParticleHalo, DotWave, HudRadar, TwinWave, BarRing, StarClock,
                              BeatCookie, Elements };
enum class VisualizerVariant {
    Default, CircularBands, LinearSpikes, LinearBands, DotRing, LedMirror, Vortex, Hexagon, Sweep,
    FineLines, Mountain, ParticleStream, RadialLines, RadialSegments, Swirl, Pulse, OnBeat, Brass
};
enum class VisualizerScheme { Default, Gold, Emerald, Ruby, Violet, Rose, Custom };

// The user's own three colours, for VisualizerScheme::Custom.
struct VisualizerColors {
    SkColor4f main{1, 1, 1, 1}, accent{1, 1, 1, 1}, ground{0, 0, 0, 1};
};

// Cover, artist, title, elapsed time and progress line along the bottom of the frame.
struct SongInfo {
    static constexpr float kEm = 100.f; // the size the outlines below are set in
    struct Text {
        SkPath path; // baseline at y = 0
        float width = 0.f;
    };
    Text title, artist;
    std::array<Text, 11> clock; // the digits 0 to 9 and the colon
    sk_sp<SkImage> cover;
    bool progress = true;       // the line and the time
    float offsetY = 0.f, scale = 1.f;
};

// An optional media layer. Its clock is independent of audio and subtitle timing.
struct BackgroundMotion {
    enum class Kind { Still, Sakura, Snow, Fireflies, Maple, Rain, Meteors, Lanterns, Bokeh, Aurora };
    enum class Scenery {
        Plain, Hanami, Wetland, Autumn, Alpine, Sunset, City, Cosmos, Ink, Synth, Ocean, Washi, Paper
    };
    Kind kind = Kind::Still;
    Scenery scenery = Scenery::Plain;
    int startMs = 0, endMs = 0;
    float density = 1.f, speed = 1.f;
    bool landscape = false;
    bool visibleAt(int tMs) const { return tMs >= startMs && tMs < endMs; }
    void draw(SkCanvas& canvas, int tMs, float width, float height) const;
};

struct AudioVisualizer {
    using DrawSong = std::function<void(float)>; // Prepared title rows keep their roles and fonts.
    BackgroundMotion motion;
    VisualizerPreset preset = VisualizerPreset::NeonRing;
    VisualizerVariant variant = VisualizerVariant::Default;
    VisualizerScheme scheme = VisualizerScheme::Default;
    VisualizerColors custom;
    // Where the spectrum stands: moved by shares of the frame, and resized about its own middle
    // or baseline. The background always fills the frame.
    float offsetX = 0.f, offsetY = 0.f, scale = 1.f;
    // Turned clockwise about that same point, after being mirrored left to right or upside down.
    float rotation = 0.f; // degrees
    bool mirror = false, flip = false;
    // What floats about the spectrum: blocks, splinters, dust, stars. Without it a level spectrum
    // also lies still, so that it can stand on an edge of the picture.
    bool decor = true;
    bool background = true;
    bool progress = true;      // playback progress, drawn in the preset's own style
    sk_sp<SkImage> cover;      // optional centre image, premultiplied
    std::shared_ptr<const SongInfo> info; // takes over the progress, and the cover if it has one
    // For VisualizerPreset::Elements: what to draw instead of a preset's picture. Their words are in `info`.
    std::shared_ptr<const VisualizerElements> elements;
    float intensity = 1.f;
    int beatDivision = 1;      // hand steps within one beat: 3 in 6/8, whose beat is three quavers
    int startMs = 0; // display time of audio sample 0
    int endMs = 0;   // exclusive
    std::shared_ptr<const VisualizerFeatures> features;

    bool visibleAt(int tMs) const {
        return motion.visibleAt(tMs) || (features && tMs >= startMs && tMs < endMs);
    }
    // Draws over the whole frame in physical pixels; the subtitle viewport does not apply.
    void draw(SkCanvas& canvas, int tMs, float width, float height, const DrawSong& song = {}) const;
};

// One frame of features, linearly interpolated between analysis frames.
struct VisualizerFrame {
    std::vector<float> bands;
    float level = 0, low = 0, high = 0, beat = 0, pulse = 0;
    double levelIntegral = 0;
    std::vector<float> waveform;
    std::vector<float> spectrum, snap; // one value per bin of the spectra in `features`
    const VisualizerFeatures* features = nullptr;
};
VisualizerFrame sampleVisualizerFrame(const VisualizerFeatures& features, double audioMs);
// A spectrum at any moment, one value per bin.
std::vector<float> spectrumAt(const LinearSpectrum& source, double audioMs);
}
