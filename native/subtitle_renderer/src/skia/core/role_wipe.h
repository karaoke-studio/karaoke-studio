#pragma once

#include "include/core/SkM44.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
// Mix the two original paints in one pass. A pair of antialiased clip paths
// would apply coverage twice along the moving boundary and leave a seam.
inline sk_sp<SkShader> roleWavePaint(sk_sp<SkShader> before, sk_sp<SkShader> after,
                                     float edge, float center, float em, float strength, int timeMs,
                                     bool vertical, bool reverse, float featherHalf) {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader unsung;
            uniform shader sung;
            uniform float2 axis;
            uniform float2 phase;
            uniform float edge;
            uniform float center;
            uniform float em;
            uniform float wave;
            uniform float feather;
            half4 main(float2 p) {
                float v = (dot(p, abs(axis.yx)) - center) / em;
                float crest = .071 * sin(5.7 * v + phase.x) + .038 * cos(11.5 * v - phase.y)
                            - .15 * clamp(v, -1., 1.);
                float dist = edge - dot(p, axis) + wave * crest;
                float coverage = smoothstep(-feather, feather, dist);
                return half4(mix(float4(unsung.eval(p)), float4(sung.eval(p)), coverage));
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    const float sign = reverse ? -1.f : 1.f;
    const auto phase = [timeMs](double speed) { return float(std::fmod(timeMs * speed, 6.283185307179586)); };
    SkRuntimeShaderBuilder builder(effect);
    builder.child("unsung") = std::move(before);
    builder.child("sung") = std::move(after);
    builder.uniform("axis") = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    builder.uniform("phase") = SkV2{phase(.013), phase(.007)};
    builder.uniform("edge") = sign * edge;
    builder.uniform("center") = center;
    builder.uniform("em") = std::max(em, 1.f);
    builder.uniform("wave") = em * strength;
    builder.uniform("feather") = std::max(featherHalf, .6f);
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia role wave shader unavailable");
    return shader;
}
}
