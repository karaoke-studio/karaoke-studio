#include "audio_visualizer.h"
#include "visualizer_kit.h"

#include <algorithm>
#include <cmath>

namespace subtitle::skia {
namespace {
constexpr int kFadeMs = 350; // the layer fades in/out at the audio window edges
// A note shows as soon as it sounds rather than when its analysis window is centred on it.
constexpr double kSnapLeadMs = 50.0;

void sampleSpectrum(const LinearSpectrum& source, double audioMs, std::vector<float>& out) {
    const std::size_t bins = source.hz.size();
    out.assign(bins, 0.f);
    if (source.frames <= 0) return;
    const double at = std::clamp(audioMs * double(source.rate) / 1000.0, 0.0, double(source.frames - 1));
    const std::size_t low = std::size_t(at), high = std::min(low + 1, std::size_t(source.frames - 1));
    const float part = float(at - double(low));
    for (std::size_t bin = 0; bin < bins; ++bin) {
        const float a = source.values[low * bins + bin], b = source.values[high * bins + bin];
        out[bin] = a + (b - a) * part;
    }
}
} // namespace

VisualizerFrame sampleVisualizerFrame(const VisualizerFeatures& features, double audioMs) {
    VisualizerFrame frame;
    frame.features = &features;
    frame.bands.assign(std::size_t(std::max(features.bands, 0)), 0.f);
    frame.waveform.assign(std::size_t(std::max(features.points, 0)), 0.f);
    if (features.frames <= 0) return frame;
    const double position = std::clamp(audioMs * double(features.rate) / 1000.0, 0.0, double(features.frames - 1));
    const int first = int(std::floor(position));
    const int second = std::min(first + 1, features.frames - 1);
    const float t = float(position - double(first));
    const auto lerp = [t](float a, float b) { return a + (b - a) * t; };
    for (int band = 0; band < features.bands; ++band)
        frame.bands[std::size_t(band)] = lerp(features.bandValues[std::size_t(first) * features.bands + band],
                                              features.bandValues[std::size_t(second) * features.bands + band]);
    for (int point = 0; point < features.points; ++point)
        frame.waveform[std::size_t(point)] = lerp(features.waveform[std::size_t(first) * features.points + point],
                                                  features.waveform[std::size_t(second) * features.points + point]);
    frame.level = lerp(features.level[first], features.level[second]);
    frame.low = lerp(features.low[first], features.low[second]);
    frame.high = lerp(features.high[first], features.high[second]);
    frame.pulse = lerp(features.pulse[first], features.pulse[second]);
    // A beat is an impulse: interpolating would halve it, so take the nearer frame.
    frame.beat = features.beat[t < .5f ? first : second];
    frame.levelIntegral = features.levelIntegral[first]
        + (features.levelIntegral[second] - features.levelIntegral[first]) * double(t);
    sampleSpectrum(features.spectrum, audioMs, frame.spectrum);
    sampleSpectrum(features.snap, audioMs + kSnapLeadMs, frame.snap);
    return frame;
}

std::vector<float> spectrumAt(const LinearSpectrum& source, double audioMs) {
    std::vector<float> values;
    sampleSpectrum(source, audioMs, values);
    return values;
}

void AudioVisualizer::draw(SkCanvas& canvas, int tMs, float width, float height, const DrawSong& song) const {
    if (!visibleAt(tMs) || width < 1.f || height < 1.f) return;
    if (motion.visibleAt(tMs)) motion.draw(canvas, tMs, width, height);
    if (!features || tMs < startMs || tMs >= endMs) return;
    const float alpha = std::clamp(std::min(float(tMs - startMs), float(endMs - tMs)) / float(kFadeMs), 0.f, 1.f);
    if (preset == VisualizerPreset::Elements) {
        if (elements) viz::drawElements(canvas, *this, tMs, width, height, alpha, song);
        return;
    }
    if (alpha <= 0.f) return;
    const auto frame = sampleVisualizerFrame(*features, double(tMs - startMs));
    switch (preset) {
    case VisualizerPreset::NeonRing:
        viz::drawNeonRing(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::DotWave:
        viz::drawDotWave(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::LedEqualizer:
        viz::drawLedEqualizer(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::ParticleHalo:
        viz::drawParticleHalo(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::AudioTunnel:
        viz::drawAudioTunnel(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::HudRadar:
        viz::drawHudRadar(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::TwinWave:
        viz::drawTwinWave(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::BarRing:
        viz::drawBarRing(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::StarClock:
        viz::drawStarClock(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::BeatCookie:
        viz::drawBeatCookie(canvas, *this, frame, tMs, width, height, alpha);
        break;
    case VisualizerPreset::Elements:
        break;
    }
    if (info) viz::drawSongInfo(canvas, *this, tMs, width, height, alpha);
}
} // namespace subtitle::skia
