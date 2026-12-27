#pragma once

#include "include/core/SkM44.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
// Apply two moving highlights to the sung fill before the existing wipe mask.
// Lighten premultiplied RGB towards white without changing coverage or alpha.
inline sk_sp<SkShader> wipeShinePaint(sk_sp<SkShader> sung, float edge, float center,
                                     float em, float strength, bool vertical, bool reverse) {
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader ink;
            uniform float2 axis;
            uniform float edge;
            uniform float center;
            uniform float em;
            uniform float strength;
            half4 main(float2 p) {
                float y = dot(p, abs(axis.yx)) - center;
                float d = edge - dot(p, axis) - .18717 * y;
                float broad = 1. - smoothstep(-.6, .6, abs(d - .124 * em) - .0644 * em);
                float fine = 1. - smoothstep(-.6, .6, abs(d - .2886 * em) - .0258 * em);
                float amount = min(1., strength * (.6902 * broad + .4392 * fine));
                half4 c = ink.eval(p);
                return half4(mix(c.rgb, c.aaa, half(amount)), c.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    builder.child("ink") = std::move(sung);
    const float sign = reverse ? -1.f : 1.f;
    builder.uniform("axis") = vertical ? SkV2{0.f, sign} : SkV2{sign, 0.f};
    builder.uniform("edge") = sign * edge;
    builder.uniform("center") = center;
    builder.uniform("em") = em;
    builder.uniform("strength") = strength;
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia wipe shine shader unavailable");
    return shader;
}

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
