#pragma once
#include "../../scene/skia_resource_cache.h"
#include "core/prepared_scene.h"
#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <deque>

namespace krok::subtitle::native::scene {
// Serialized preparation-owner state. Bases retain immutable CPU input only;
// never retain PreparedScene's mutable, render-thread glow/GPU caches here.
class SkiaSceneState {
public:
    struct Candidate {
        std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input;
        std::shared_ptr<const ::subtitle::skia::PreparedScene> prepared;
        QString id;
        QJsonArray fonts;
        QJsonValue metrics;
        bool incremental = false;
    };
    Candidate prepare(const QJsonObject&, SkiaResourceCache*);
    void accept(const Candidate&);
private:
    struct Base {
        std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input;
        QString id;
        QJsonArray fonts;
        QJsonValue metrics;
    };
    std::deque<Base> bases_;
};
}
