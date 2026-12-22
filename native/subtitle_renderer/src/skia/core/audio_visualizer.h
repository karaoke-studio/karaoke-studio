#pragma once
#include "include/core/SkImage.h"
#include "include/core/SkRefCnt.h"

#include <cstdint>
#include <memory>
#include <vector>

class SkCanvas;
namespace subtitle::skia {
// Audio features analysed ahead of time by Python (LKVZ file), resampled per
// frame here. Every value is 0..1 except the waveform (-1..1) and the
// monotonically increasing level integral (seconds of full-scale loudness).
struct VisualizerFeatures {
    int rate = 120;
    int frames = 0;
    int bands = 0;
    int points = 0;
    int durationMs = 0;
    std::vector<float> bandValues; // frames * bands, row major
    std::vector<float> level, low, high, beat, pulse;
    std::vector<double> levelIntegral;
    std::vector<float> waveform; // frames * points
    // Linear magnitude spectrum of the lows (10 Hz to 2 kHz) at its own, lower frame rate.
    int spectrumRate = 40;
    int spectrumFrames = 0;
    std::vector<float> spectrumHz;    // ascending bin frequencies
    std::vector<float> spectrumPeaks; // a high percentile of every bin over the whole song
    std::vector<float> spectrum;      // spectrumFrames * bins, row major
};

enum class VisualizerPreset { LedEqualizer, NeonRing, AudioTunnel, ParticleHalo, DotWave, HudRadar, TwinWave };
enum class VisualizerVariant {
    Default, CircularBands, LinearSpikes, LinearBands, DotRing, LedMirror, Vortex, Hexagon, Sweep,
    FineLines, Mountain, ParticleStream, RadialLines, RadialSegments
};
enum class VisualizerScheme { Default, Gold, Emerald, Ruby, Violet, Rose };

struct AudioVisualizer {
    VisualizerPreset preset = VisualizerPreset::NeonRing;
    VisualizerVariant variant = VisualizerVariant::Default;
    VisualizerScheme scheme = VisualizerScheme::Default;
    bool background = true;
    bool progress = true;      // playback progress, drawn in the preset's own style
    sk_sp<SkImage> cover;      // optional centre image, premultiplied
    float intensity = 1.f;
    int startMs = 0; // display time of audio sample 0
    int endMs = 0;   // exclusive
    std::shared_ptr<const VisualizerFeatures> features;

    bool visibleAt(int tMs) const { return features && tMs >= startMs && tMs < endMs; }
    // Draws over the whole frame in physical pixels; the subtitle viewport does not apply.
    void draw(SkCanvas& canvas, int tMs, float width, float height) const;
};

// One frame of features, linearly interpolated between analysis frames.
struct VisualizerFrame {
    std::vector<float> bands;
    float level = 0, low = 0, high = 0, beat = 0, pulse = 0;
    double levelIntegral = 0;
    std::vector<float> waveform;
    std::vector<float> spectrum; // one value per features->spectrumHz
    const VisualizerFeatures* features = nullptr;
};
VisualizerFrame sampleVisualizerFrame(const VisualizerFeatures& features, double audioMs);
}
