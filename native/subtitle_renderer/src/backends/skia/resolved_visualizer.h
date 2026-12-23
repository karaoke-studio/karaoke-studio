#pragma once

#include "../../skia/core/audio_visualizer.h"

#include "../../scene/skia_text_projection.h"

#include <QtCore/QJsonValue>
#include <memory>

namespace krok::subtitle::native {
// Reads the scene's optional "audio_visualizer" object and its LKVZ feature file.
// Returns null when the scene has no visualizer.
std::shared_ptr<const ::subtitle::skia::AudioVisualizer> resolveAudioVisualizer(const QJsonValue& value,
                                                                                  scene::SkiaFontFileSnapshot& fontFiles);
}
