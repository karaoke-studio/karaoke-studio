#pragma once

#include "sing_particles.h"
#include <array>

namespace subtitle::skia {
struct ResolvedLine;

// One temperature field per singing glyph, shared by the plume and the ink.
struct SingingFire {
    struct Pulse {
        int start, end;
        float reach;
    };
    struct Frame {
        sk_sp<SkShader> plume, heat;
        SkRect bounds = SkRect::MakeEmpty();
        sk_sp<SkShader> tint(sk_sp<SkShader> paint, SkColor solid, bool outline, const SkMatrix* pose) const;
    };
    sk_sp<SkShader> distances;
    SkRect ink = SkRect::MakeEmpty();
    int startMs = 0, endMs = 0;
    float em = 1.f, speed = 1.f, phase = 0.f;
    std::array<SkColor, 4> ramp{};
    std::vector<Pulse> pulses;

    Frame at(int time, float edge, bool vertical, bool reverse, bool whole) const;
    static std::vector<SingingFire> prepare(const ResolvedLine& source, std::vector<SingParticleBurst>& particles);
};
}
