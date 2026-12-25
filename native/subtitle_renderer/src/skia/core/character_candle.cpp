#include "character_motion.h"
#include "resolved_scene.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// Each wick brightens, holds, then goes out on the same staggered clock.
constexpr float candleSweep = .875f, candleRise = .275f, snuffDelay = .40f;

// Age is measured on the candle animation clock, distances in em.
// The shader and the CPU bounds below use the same smoke envelope.
constexpr float flameHeight = .24f, flickerAmplitude = .114f;
constexpr float smokeLifetime = .955f, smokeHeight = 1.19f;
constexpr float tailSpeed = .29f, tipSpeed = 1.04f, tipVariation = .096f;
constexpr float tipStart = .10f, smokeFeather = .14f;
constexpr float haloRadius = .47f, gustShift = .08f;

// Choose a wick on an actual upper stroke, including on open glyphs.
// A successful ray bounds the remaining search in both dimensions.
SkPoint wickOnStroke(const SkPath& path, const SkRect& ink, float em) {
    constexpr float sidePenalty = 1.15f;
    float best = 1e6f;
    SkPoint wick{ink.centerX(), ink.top() + .09f * em};
    for (int column = 0; column <= 13 && column * sidePenalty < best; ++column) {
        for (int side : {-1, 1}) {
            const float x = ink.centerX() + side * column * em / 48.f;
            for (int row = 0; row < 23 && row + column * sidePenalty < best; ++row) {
                const float y = ink.top() + row * em / 64.f;
                if (!path.contains(x, y)) continue;
                best = row + column * sidePenalty;
                wick = {x, y + .064f * em};
                break;
            }
        }
    }
    return wick;
}

const sk_sp<SkRuntimeEffect>& flameAndSmoke() {
    static const auto effect = [] {
        // Embed fixed limits once so the shader and draw bounds use the same values.
        SkString code;
        const auto constant = [&](const char* name, float value) {
            code.append("const float ");
            code.append(name);
            code.append(" = ");
            code.appendScalar(value);
            code.append(";\n");
        };
        constant("flameHeight", flameHeight);
        constant("flickerAmplitude", flickerAmplitude);
        constant("smokeLifetime", smokeLifetime);
        constant("smokeHeight", smokeHeight);
        constant("tailSpeed", tailSpeed);
        constant("tipSpeed", tipSpeed);
        constant("tipVariation", tipVariation);
        constant("tipStart", tipStart);
        constant("smokeFeather", smokeFeather);
        constant("haloRadius", haloRadius);
        constant("gustShift", gustShift);
        code.append(R"(
            uniform float2 wick;
            uniform float em, age, heat, seed;

            const float flickerRate = 13.;
            const float flameWidth = .074, gustNarrowing = .027, gustShortening = .48;
            const float3 outerColor = float3(1., .41, .024);
            const float3 coreColor = float3(1., .87, .38);
            const float3 hotColor = float3(1., 1., .92);
            const float3 haloColor = float3(1., .58, .13);

            const float smokeSway = .095, smokeCurl = .041;
            const float initialWidth = .011, spreadByAge = .036, spreadByHeight = .040;
            const float3 emberColor = float3(1., .78, .51);
            const float3 ashColor = float3(.78, .84, .94);

            float hash(float v) {
                v = mod(v, 289.);
                return mod((v * 34. + 1.) * v, 289.) / 289.;
            }

            float noise(float v) {
                float i = floor(v), f = fract(v);
                return mix(hash(i), hash(i + 1.), f * f * (3. - 2. * f));
            }

            // Coverage of the flame and its bright inner core.
            float2 flameShape(float x, float y, float gust, float flicker) {
                float height = flameHeight + flickerAmplitude * flicker;
                float f = (y + .128) / (height * (1. - gust * gustShortening));
                float center = (.005 + .031 * f * f) * sin(age * 19. + seed * 38. - f * 3.)
                             + gust * (.11 + .24 * f * f);
                float width = (flameWidth - gustNarrowing * gust) * (.33 + .7 * smoothstep(-.05, .25, f))
                            * (1. - smoothstep(.20, 1.06, f));
                float dx = abs(x - center);
                float burn = heat * smoothstep(.05, .23, f) * (1. - smoothstep(.82, 1., f));
                float outer = burn * (1. - smoothstep(width * .63, width + .011, dx));
                float core = burn * (1. - smoothstep(width * .25, width * .82 + .004, dx))
                           * (1. - smoothstep(.32, .89, f));
                return float2(outer, core);
            }

            float3 flameColor(float core) {
                float3 fire = mix(outerColor, coreColor, core);
                return mix(fire, hotColor, smoothstep(.25, .76, core));
            }

            float halo(float x, float y, float gust, float flicker) {
                float r = length(float2(x - gustShift * gust, y - .007));
                return heat * exp(-r * 7.4) * (.62 + .3 * flicker) * (1. - smoothstep(.30, haloRadius, r));
            }

            float4 smoke(float x, float y) {
                float t = max(0., age), v = max(0., y);
                float phase = seed * 6.28318;
                float air = v * .23 + .052 * t;
                float wave = sin(7.4 * v - 4.2 * t + phase);
                float sway = smokeSway * (.7 + seed * .6) * wave + smokeCurl * cos(3.6 * v + phase - .74 * t);
                float lane = .102 + air + v * v * .07 + sway * smoothstep(0., .42, v);
                float width = initialWidth + spreadByAge * t + spreadByHeight * v;
                float a = (x - lane) / width;
                float b = (x - lane + .032 * wave * v) / width;
                float veil = .54 * exp(-a * a * .82) + .23 * exp(-b * b * .19);

                // The tip rises faster than the tail, stretching the plume as it cools.
                float lo = tailSpeed * t + .029;
                float hi = t * (tipSpeed + tipVariation * seed) + tipStart;
                float fader = smoothstep(lo - smokeFeather, lo + .12, y)
                            * (1. - smoothstep(hi - .20, hi + smokeFeather, y));
                float opacity = veil * fader * smoothstep(0., .105, t) * (1. - smoothstep(.24, smokeLifetime, t));
                opacity *= 1. - smoothstep(.35, smokeHeight, y);
                opacity *= .70 + .13 * sin(6.2 * y - 4. * t + phase);
                return float4(mix(emberColor, ashColor, smoothstep(.08, .28, t)), opacity);
            }

            half4 main(float2 p) {
                float2 xy = (p - wick) / em;
                float x = xy.x, y = -xy.y;
                float gust = smoothstep(-.092, .11, age);
                float flicker = noise(age * flickerRate + seed * 31.);
                float2 flame = flameShape(x, y, gust, flicker);
                float shine = halo(x, y, gust, flicker);
                float alpha = flame.x + shine * (1. - flame.x);
                float3 rgb = flameColor(flame.y) * flame.x + (1. - flame.x) * haloColor * shine;
                float4 plume = smoke(x, y);
                return half4(rgb + (1. - alpha) * plume.rgb * plume.a, alpha + (1. - alpha) * plume.a);
            }
        )");
        auto fx = SkRuntimeEffect::MakeForShader(code);
        if (!fx.effect) throw std::runtime_error(fx.errorText.c_str());
        return fx.effect;
    }();
    return effect;
}

SkRect candleBounds(SkPoint wick, float em, float age, float heat, bool bounded) {
    // The GPU draws the full envelope. On CPU, skip the empty space above and below the plume.
    constexpr float haloReach = haloRadius + .01f;
    constexpr float flameReach = std::max(haloReach, flameHeight + flickerAmplitude);
    constexpr float top = std::max({1.37f, smokeHeight, flameReach});
    constexpr float left = std::max(.51f, haloReach);
    constexpr float right = std::max(.91f, haloReach + gustShift);
    auto bounds = SkRect::MakeLTRB(wick.x() - left * em, wick.y() - top * em,
                                   wick.x() + right * em, wick.y() + std::max(.91f, haloReach) * em);
    if (bounded) {
        const float tip = (tipSpeed + tipVariation) * age + tipStart + smokeFeather;
        bounds.fTop = wick.y() - std::max(flameReach, std::min(tip, smokeHeight)) * em;
        bounds.fBottom = wick.y() + (heat > 0.f ? haloReach : smokeFeather - tailSpeed * age) * em;
        if (age <= 0.f) bounds.fRight = wick.x() + (haloReach + gustShift) * em;
    }
    return bounds;
}
}

void CharacterMotion::prepareCandles(const ResolvedLine& line) {
    for (std::size_t i = 0; i < glyphs_.size(); ++i) {
        auto& glyph = glyphs_[i];
        const auto& path = line.cells[i].path;
        if (!path.isEmpty()) glyph.wick = wickOnStroke(path, glyph.ink, em_);
        glyph.cue = candleSweep * float(i) / std::max(1.f, float(glyphs_.size() - 1));
    }
}

float CharacterMotion::Glyph::snuffAge(Frame frame) const { return frame.exit - (cue + snuffDelay); }

float CharacterMotion::Glyph::heat(Frame frame) const {
    return ease(0.f, candleRise, frame.exit - cue) * (1.f - ease(-.012f, .115f, snuffAge(frame)));
}

CharacterTransformState CharacterMotion::candlePose(Frame frame, const Glyph& glyph) const {
    const float age = glyph.snuffAge(frame);
    const float blow = ease(-.062f, .17f, age);
    const float opacity = 1.f - ease(-.03f, .148f, age);
    return glyph.transform(opacity, em_ * .095f * blow, -em_ * .047f * blow, 4.f * blow);
}

const char CharacterMotion::candleLight[] = R"(
    float3 amber = float3(0.96, 0.50, 0.065) * pow(level, 1.35) * 1.31;
    lit = saturate(mix(amber, float3(1.0, 0.965, 0.78), smoothstep(0.73, 1.0, level)));
)";

SkV3 CharacterMotion::candleTintClock(Frame frame) {
    return {frame.exit, candleRise, 0.f};
}

void CharacterMotion::drawCandleGlow(SkCanvas& canvas, Frame frame, const Glyph& cell) const {
    if (!cell.wick) return;
    glow(canvas, {cell.ink.centerX(), cell.ink.centerY() - .11f * em_},
         .94f * em_, .70f * cell.heat(frame), 0xfff89828);
}

void CharacterMotion::drawCandles(SkCanvas& canvas, Frame frame) const {
    SkPaint paint;
    SkRuntimeShaderBuilder builder(flameAndSmoke());
    builder.uniform("em") = em_;
    const bool bounded = PostFilterLayer::supportsBounds(canvas);
    for (std::size_t i = 0; i < glyphs_.size(); ++i) {
        const auto& glyph = glyphs_[i];
        if (!glyph.wick) continue;
        const float age = glyph.snuffAge(frame), heat = glyph.heat(frame);
        if (age > smokeLifetime || (age <= 0.f && heat <= 0.f)) continue;
        const auto& wick = *glyph.wick;
        builder.uniform("wick") = SkV2{wick.x(), wick.y()};
        builder.uniform("age") = age;
        builder.uniform("heat") = heat;
        builder.uniform("seed") = variation(int(i) + 10);
        auto shader = builder.makeShader();
        if (!shader) throw std::runtime_error("Skia candle shader unavailable");
        paint.setShader(std::move(shader));
        canvas.drawRect(candleBounds(wick, em_, age, heat, bounded), paint);
    }
}
} // namespace subtitle::skia
