#include "sing_particles.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkM44.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkRuntimeEffect.h"
#include <array>
#include <cmath>
#include <stdexcept>
#include <utility>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;

float ease(float a, float b, float p) {
    const float t = std::clamp((p - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

sk_sp<SkRuntimeEffect> effect(const char* code) {
    auto result = SkRuntimeEffect::MakeForShader(SkString(code));
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

void paintField(SkCanvas& canvas, SkRuntimeShaderBuilder& builder, SkRect bounds) {
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia singing particle shader unavailable");
    SkPaint paint;
    paint.setShader(std::move(shader));
    canvas.drawRect(bounds, paint);
}

// Quantize the premultiplied light once, before blending. Multiplying a very
// faint gradient by paint alpha separately loses its outer pixels on GPU.
void bloom(SkCanvas& canvas, SkPoint at, float radius, SkColor4f color, float opacity, SkV2 streak = {}) {
    if (opacity < .002f || radius <= 0.f) return;
    static const auto light = effect(R"(
        uniform float2 center, streak;
        uniform float4 tint;
        uniform float radius;
        half4 main(float2 pos) {
            float2 d = (pos - center) / radius;
            float v = max(0., 1. - length(d));
            float shine = v*v*(1. + .6*(1. - v));
            if (streak.y > 0.) {
                d.x += d.y * streak.x;
                d.y *= streak.y;
                float core = 1. - smoothstep(.08, .25, length(d));
                shine = mix(.42 * shine, 1., core);
            }
            return half4(floor(tint * (255. * shine) + .5) / 255.);
        }
    )");
    SkRuntimeShaderBuilder builder(light);
    const float a = color.fA * opacity;
    builder.uniform("tint") = SkV4{color.fR*a, color.fG*a, color.fB*a, a};
    builder.uniform("center") = SkV2{at.x(), at.y()};
    builder.uniform("radius") = radius;
    builder.uniform("streak") = streak;
    paintField(canvas, builder, SkRect::MakeLTRB(at.x()-radius, at.y()-radius, at.x()+radius, at.y()+radius));
}

// Subdivide the same channel at several scales. Only the finer forks quiver
// during a discharge, so a seek to the same instant always restores the path.
template<int N>
std::array<SkPoint, N + 1> channel(SkPoint root, SkVector span, unsigned seed, float age) {
    std::array<SkPoint, N + 1> points;
    points.front() = root;
    points.back() = root + span;
    const SkVector normal{-span.y(), span.x()};
    for (int step = N / 2; step; step /= 2) {
        for (int i = step; i < N; i += 2 * step) {
            const float offset = fxUnitHash(seed, i) - .5f;
            const float twitch = std::sin(age * 13.f + 6.28f * fxUnitHash(seed, i + N));
            points[i] = particle_detail::midpoint(points[i-step], points[i+step])
                + normal * (offset * (.66f * step / N + .045f) + .015f * twitch)
                + span * (.12f * step / N * std::sin(6.28f * fxUnitHash(seed, 2*N + i)));
        }
    }
    return points;
}

// Taper every fork to a point. Keep coordinates in the same em space as
// authored gradients, outlines and image fills.
template<std::size_t N>
void ribbon(SkPathBuilder& path, const std::array<SkPoint, N>& points, float width) {
    const auto span = points.back() - points.front();
    const auto normal = SkVector{-span.y(), span.x()} * (width / span.length());
    const auto edge = [&](int i, float side) {
        return points[i] + normal * (side * (1.f - float(i) / (N - 1)));
    };
    path.moveTo(edge(0, 1));
    for (int i = 1; i < int(N); ++i) path.lineTo(edge(i, 1));
    for (int i = int(N) - 2; i >= 0; --i) path.lineTo(edge(i, -1));
    path.close();
}

void lightning(SkCanvas& canvas, const SingParticleBurst& item, float p, bool vertical, float opacity) {
    const auto& b = item.burst;
    // Three groups along the syllable, with a shorter return stroke in the second colour.
    const int group = b.singEnergyLayer / 2;
    const bool echo = b.singEnergyLayer % 2;
    const float start = group * .306f + (echo ? .095f : 0.f);
    const auto tint = SkColor4f::FromColor(item.argb);
    // Intensify the fringe without dimming a custom colour's brightest channel.
    const float peak = std::max({tint.fR, tint.fG, tint.fB});
    const auto saturate = [peak](float channel) {
        const float x = channel / std::max(peak, .001f);
        return peak * x*x*x*x*x*x;
    };
    const SkColor4f rim{saturate(tint.fR), saturate(tint.fG), saturate(tint.fB), tint.fA};
    for (int i = 0; i < b.count; ++i) {
        const auto seed = b.seed + i * 61u;
        const float delay = start + .18f * i / b.count;
        const float age = (p - delay) / std::min(echo ? .25f : .388f, 1.f - delay);
        if (age <= 0.f || age >= 1.f) continue;
        const float energy = opacity * ease(0.f, .07f, age) * (1.f - ease(.36f, 1.f, age))
            * (.86f + .14f * std::cos(15.f * age)) * (echo ? .70f : 1.f);
        const float offset = (fxUnitHash(seed, 43) - .5f) * .58f;
        const SkPoint root = vertical ? SkPoint{item.originX + .055f*item.boxW, item.originY + offset * item.boxH}
                                      : SkPoint{item.originX + offset * item.boxW, item.originY + .054f*item.boxH};
        if (b.kind == "lightning_glow") {
            bloom(canvas, root, .41f * b.sizePx, rim, .62f * energy);
            continue;
        }
        const float size = b.sizePx * (echo ? .54f : .83f) * (.56f + .44f * ease(0.f, .12f, age));
        const float side = fxUnitHash(seed, 44) < .5f ? -1.f : 1.f;
        const float angle = side * (18.f + 52.f * fxUnitHash(seed, 45));
        auto pose = SkMatrix::Translate(root.x(), root.y());
        pose.preRotate(angle - (vertical ? 90.f : 0.f));
        pose.preScale(size / 1000.f, size / 1000.f);
        pose.preTranslate(0.f, -450.f);
        const auto main = channel<16>({0, 450}, {0, -900}, seed, age);
        std::array<std::array<SkPoint, 9>, 4> branches;
        for (int j = 0; j < 4; ++j) {
            const unsigned fork = seed + 31u * (j + 1);
            const int node = 2 + j * 3 + int(2.f * fxUnitHash(fork, 47));
            const float direction = (j % 2 ? -1.f : 1.f) * side;
            branches[j] = channel<8>(main[node], {direction * (120.f + 180.f * fxUnitHash(fork, 48)),
                -80.f - 215.f * fxUnitHash(fork, 49)}, fork, age);
        }
        // Build the glow around the same centreline. A fixed-width stroke
        // would leave bright round caps on the tips of even the finest forks.
        const float width = std::max(17.f, 1100.f / size);
        const auto bolt = [&](float scale) {
            SkPathBuilder path;
            ribbon(path, main, width * scale);
            for (const auto& branch : branches) ribbon(path, branch, width * .56f * scale);
            return path.detach();
        };
        if (item.authoredPaint) {
            item.authoredPaint->draw(canvas, bolt(1.f), pose, energy);
            continue;
        }
        SkPaint paint;
        paint.setAntiAlias(true);
        const auto draw = [&](float scale, SkColor4f tint, float amount) {
            tint.fA *= energy * amount;
            paint.setColor(tint.toSkColor());
            canvas.drawPath(bolt(scale).makeTransform(pose), paint);
        };
        const float white = .62f * peak;
        const auto hot = [white](float c) { return c + (1.f - c) * white; };
        const SkColor4f core{hot(tint.fR), hot(tint.fG), hot(tint.fB), tint.fA};
        draw(7.5f, rim, .082f);
        draw(4.5f, rim, .18f);
        draw(2.6f, rim, .39f);
        draw(1.65f, rim, .68f);
        draw(1.f, core, 1.f);
        bloom(canvas, root, size * .16f, core, energy);
        for (int k = 0; k < 5; ++k) {
            const float dx = fxUnitHash(seed, 56 + k) - .5f;
            SkVector flight{1.25f * dx, -.12f - .42f * fxUnitHash(seed, 62 + k)};
            if (vertical) flight = SkVector{flight.y(), -flight.x()};
            bloom(canvas, root + flight * (size * std::sqrt(age)), std::max(2.6f, size * .037f),
                  tint, energy, {dx, .53f});
        }
    }
}

// A moving temperature field gives all four colour layers a shared draft.
// Sampling time directly avoids a simulation buffer in preview and tiled export.
const sk_sp<SkRuntimeEffect>& fireEffect() {
    static const auto flame = effect(R"(
            uniform float2 base, extent;
            uniform float4 tint;
            uniform float phase, age, wind;
            half4 main(float2 pos) {
                float2 uv = (pos - base) / extent;
                float h = max(0., -uv.y);
                float t = age * 12. + phase;
                float flow = h * 5.5 - t;
                float x = uv.x + h * wind;
                x += (.06 + .20*h) * sin(flow + .7*sin(t*.62));
                x += (.04 + .10*h) * sin(2.1*flow + t*.56 + uv.x*3.6);
                float waves = sin(7.6*x + flow*1.3 + sin(2.3*flow))
                            + .62*sin(13.*x - flow*1.5 + .5*sin(t))
                            + .30*sin(25.*x + flow*2.7);
                float heat = 1. - h - abs(x)*.82 + (.108 + h*.14)*waves;
                float body = smoothstep(.015, .25, heat);
                float foot = -.35 + .20*x*x - .046*waves;
                float edge = smoothstep(foot, foot + .39, -uv.y) * (1. - smoothstep(.84, 1.14, h))
                           * (1. - smoothstep(1.09, 1.41, abs(uv.x)));
                float alpha = edge * tint.a * (.72*body + .28*smoothstep(-.29, .12, heat));
                return half4(floor(float4(tint.rgb * alpha, alpha) * 255. + .5) / 255.);
            }
        )");
    return flame;
}

// A paint with an image, stroke or decoration needs an actual contour.
// Bend the three tongues independently while keeping the foot on the ink.
SkPath flameOutline(float t) {
    const float curl = 130.f * std::sin(t);
    const float left = 125.f * std::sin(t * 1.6f);
    const float right = 140.f * std::cos(t * 1.3f);
    SkPathBuilder shape;
    shape.moveTo(-410, 245)
        .cubicTo(-490, 90, -290, 30, -395 + .4f*left, -165 + left)
        .quadTo(-225, -40 + left, -224, 71)
        .cubicTo(-95, -143, -220 + curl, -223, curl, -486)
        .cubicTo(-52 + curl, -282, 258, -203, 178, 27)
        .quadTo(350, -83, 322 + .5f*right, -212 + right)
        .cubicTo(375, -85, 514, 115, 389, 300)
        .cubicTo(254, 514, -299, 519, -410, 245).close();
    return shape.detach();
}

void flame(SkCanvas& canvas, const SingParticleBurst& item, SkPoint base, float p, bool vertical, float opacity) {
    const auto& b = item.burst;
    const auto color = SkColor4f::FromColor(item.argb);
    const float phase = 6.2832f * fxUnitHash(unsigned(b.startMs), unsigned(b.charIndex));
    const float rise = ease(0.f, .115f, p);
    const float fade = 1.f - ease(.17f, .83f, p);
    const float heat = opacity * ease(0.f, .066f, p) * fade;
    if (heat <= 0.f) return;
    if (b.kind == "flame_glow") {
        bloom(canvas, base, b.sizePx * .82f, color, .58f * heat);
        return;
    }
    const float radius = b.sizePx * (.60f + .40f * fade);
    const float strength = .89f + .045f * std::min(b.count, 7);
    const float width = radius * strength * 1.10f;
    const float height = (.26f + .74f * rise) * (.42f + .58f * fade)
        * (1.f + .13f * std::sin(31.f*p + phase)) * (.49f * b.travelPx + .95f * b.sizePx);
    if (item.authoredPaint) {
        // Keep the authored outline, shadow, image and gradient in sprite coordinates.
        auto pose = SkMatrix::Translate(base.x(), base.y());
        pose.preRotate((vertical ? -19.f : 0.f) + 11.f * std::sin(18.f * p + phase));
        pose.preScale(2.f * width / 1000.f, height / 1000.f);
        pose.preTranslate(0.f, -330.f);
        item.authoredPaint->draw(canvas, flameOutline(12.f * p + phase), pose, heat);
        return;
    }
    SkRuntimeShaderBuilder builder(fireEffect());
    builder.uniform("base") = SkV2{base.x(), base.y()};
    builder.uniform("extent") = SkV2{width, height};
    builder.uniform("tint") = SkV4{color.fR, color.fG, color.fB, color.fA * heat};
    builder.uniform("phase") = phase;
    builder.uniform("age") = p;
    builder.uniform("wind") = vertical ? .63f : .12f;
    paintField(canvas, builder, SkRect::MakeLTRB(base.x() - 1.42f*width, base.y() - 1.15f*height,
                                                 base.x() + 1.42f*width, base.y() + .45f*height));
}

void embers(SkCanvas& canvas, const SingParticleBurst& item, SkPoint base, float p, bool vertical, float opacity) {
    const auto& b = item.burst;
    auto color = SkColor4f::FromColor(item.argb);
    color.fA *= opacity;
    if (b.kind == "smoke") {
        const float drift = (.21f * std::sin(6.f*p + b.charIndex) - (vertical ? .44f : 0.f)) * b.travelPx;
        bloom(canvas, base + SkVector{drift, -(.46f + p)*b.travelPx},
              b.sizePx * (.67f + .94f*p), color, .105f * std::sin(3.14159f * p));
        return;
    }
    const bool spark = b.kind == "spark";
    for (int i = 0; i < b.count; ++i) {
        const auto seed = b.seed + i * 37u;
        const float delay = .32f * fxUnitHash(seed, 51);
        const float age = (p - delay) / (1.f - delay);
        if (age <= 0.f) continue;
        const float dx = fxUnitHash(seed, 52) - .5f;
        const float sway = std::sin(age * 6.f + 5.f * fxUnitHash(seed, 53));
        const float drift = dx * (.44f + age) + .12f * sway - (vertical ? .38f : 0.f);
        const float lift = age * (1.4f + .70f * fxUnitHash(seed, 54) - (spark ? age : .14f));
        const auto at = base + SkVector{drift, -lift} * b.travelPx;
        const float alpha = ease(0.f, .11f, age) * (1.f - ease(.35f, 1.f, age));
        const float radius = std::max(.65f, b.sizePx * (spark ? .32f : .23f)) * (1.f - .46f*age);
        bloom(canvas, at, radius * 5.6f, color, alpha, {dx, .53f});
    }
}
} // namespace

void drawMoonLight(SkCanvas& canvas, SkPoint center, float size, SkColor tint, float opacity, float phase) {
    // 白色月牙配金晕，自选彩色时沿用月牙的颜色。两颗小光点各自闪动。
    auto light = SkColor4f::FromColor(tint);
    if (light.fR == 1.f && light.fG == 1.f && light.fB == 1.f)
        light = {1.f, .82f, .02f, light.fA};
    bloom(canvas, center + SkVector{-.12f, .05f} * size, size * 1.05f, light, opacity);
    for (int i = 0; i < 2; ++i) {
        const float angle = phase + 2.5f * i;
        const auto at = center + SkVector{.31f + .34f * i + .09f * std::cos(angle),
                                          .08f + .24f * std::sin(angle * .75f)} * size;
        bloom(canvas, at, size * (.24f - .06f * i), light, opacity * (.68f + .32f * std::sin(angle)), {0.f, 1.f});
    }
}

void drawSingingEnergy(SkCanvas& canvas, const SingParticleBurst& item, int tMs, bool vertical, float opacity) {
    const auto& b = item.burst;
    // The planner has already applied particle speed to the interval.
    const float p = float(tMs - b.startMs) / float(b.endMs - b.startMs);
    if (b.kind == "lightning" || b.kind == "lightning_glow") {
        lightning(canvas, item, p, vertical, opacity);
        return;
    }
    // Draw the rising plumes in towards the centre as their bases cool.
    const float spread = .72f - .36f * ease(.04f, .52f, p);
    const SkPoint base{item.originX + spread * b.emitX * item.boxW, item.originY};
    if (b.kind == "flame" || b.kind == "flame_alt" || b.kind == "flame_glow")
        flame(canvas, item, base, p, vertical, opacity);
    else
        embers(canvas, item, base, p, vertical, opacity);
}
} // namespace subtitle::skia
