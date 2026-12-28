#include "singing_fire.h"
#include "resolved_scene.h"
#include "wipe_front.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkImage.h"
#include "include/core/SkM44.h"
#include "include/core/SkSamplingOptions.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;

sk_sp<SkRuntimeEffect> compile(const char* code) {
    auto result = SkRuntimeEffect::MakeForShader(SkString(code));
    if (!result.effect) throw std::runtime_error(result.errorText.c_str());
    return result.effect;
}

sk_sp<SkShader> texture(SkBitmap& pixels, SkTileMode tile, const SkMatrix* pose = nullptr) {
    pixels.setImmutable();
    auto image = SkImages::RasterFromBitmap(pixels);
    if (!image) throw std::runtime_error("Skia 火焰纹理初始化失败");
    return image->makeRawShader(tile, tile, SkSamplingOptions(SkFilterMode::kLinear), pose);
}

// Bound the work by glyph count, independent of the export resolution. R measures
// how far the fire has risen from ink below, G the distance from the nearest
// stroke, B the depth inside it. Keep counters and gaps between strokes cold.
sk_sp<SkShader> strokeField(const SkPath& path, SkRect ink, float em, bool vertical) {
    constexpr float scale = 64.f;
    constexpr int pad = 2;
    const int w = int(std::ceil((vertical ? ink.height() : ink.width()) * scale / em)) + 2 * pad;
    const int h = int(std::ceil((vertical ? ink.width() : ink.height()) * scale / em)) + 2 * pad;
    SkBitmap pixels;
    if (!pixels.tryAllocPixels(SkImageInfo::Make(w, h, kRGBA_8888_SkColorType, kOpaque_SkAlphaType)))
        throw std::runtime_error("Skia 火焰笔画纹理分配失败");
    pixels.eraseColor(SK_ColorWHITE);
    {
        SkCanvas canvas(pixels);
        canvas.translate(pad, pad);
        canvas.scale(scale / em, scale / em);
        // Keep the draft perpendicular to the wipe. Vertical text vents
        // towards the upper left, away from the next glyph and its reading.
        if (vertical) canvas.concat(SkMatrix::MakeAll(0, 1, 0, 1, 0, 0, 0, 0, 1));
        canvas.translate(-ink.left(), -ink.top());
        SkPaint inkPaint;
        inkPaint.setColor(SK_ColorBLUE);
        inkPaint.setAntiAlias(true);
        canvas.drawPath(path, inkPaint);
    }
    const auto pixel = [&](int x, int y) { return reinterpret_cast<uint8_t*>(pixels.getAddr32(x, y)); };
    for (int y = 0; y < h; ++y) {
        for (int x = 0; x < w; ++x) {
            auto* p = pixel(x, y);
            const int empty = p[0];
            p[0] = p[1] = empty > 242 ? 255 : empty * 6 / 255;
            p[2] = empty < 13 ? 255 : (255 - empty) * 26 / 255;
        }
    }
    // Two chamfer passes. Travelling sideways is more expensive than rising.
    const auto relax = [](uint8_t* p, const uint8_t* q, int rise, int halo, int depth) {
        p[0] = std::min<int>(p[0], q[0] + rise);
        p[1] = std::min<int>(p[1], q[1] + halo);
        p[2] = std::min<int>(p[2], q[2] + depth);
    };
    for (int step : {1, -1}) {
        for (int y = step == 1 ? 0 : h-1; y >= 0 && y < h; y += step) {
            for (int x = step == 1 ? 0 : w-1; x >= 0 && x < w; x += step) {
                auto* p = pixel(x, y);
                if (x-step >= 0 && x-step < w) relax(p, pixel(x-step, y), 9, 12, 37);
                if (y-step < 0 || y-step >= h) continue;
                relax(p, pixel(x, y-step), step == 1 ? 13 : 2, 12, 37);
                for (int dx : {-1, 1})
                    if (x+dx >= 0 && x+dx < w)
                        relax(p, pixel(x+dx, y-step), step == 1 ? 16 : 10, 17, 52);
            }
        }
    }
    auto matrix = SkMatrix::Scale(1.f / scale, 1.f / scale);
    matrix.preTranslate(-pad, -pad);
    return texture(pixels, SkTileMode::kClamp, &matrix);
}

// Filter a shared tile at different frequencies. The draft is a function of
// absolute time, so seeking or exporting a tile never needs a previous frame.
const sk_sp<SkShader>& noiseTile() {
    static const auto noise = [] {
        SkBitmap pixels;
        pixels.allocPixels(SkImageInfo::Make(128, 128, kRGBA_8888_SkColorType, kOpaque_SkAlphaType));
        for (unsigned y = 0; y < 128; ++y) {
            for (unsigned x = 0; x < 128; ++x) {
                auto* p = reinterpret_cast<uint8_t*>(pixels.getAddr32(x, y));
                for (unsigned c = 0; c < 3; ++c) p[c] = uint8_t(255 * fxUnitHash(128*y + x, 23+c));
                p[3] = 255;
            }
        }
        return texture(pixels, SkTileMode::kRepeat);
    }();
    return noise;
}

const sk_sp<SkRuntimeEffect>& fireEffect() {
    static const auto effect = compile(R"(
        uniform shader field, noiseMap;
        uniform float4 ember, flame, gold, core;
        uniform float2 origin, span;
        uniform float vertical, direction;
        uniform float em, intensity, reach, front, clock, seed, ink;

        float3 noise(float2 p) {
            float2 f = fract(p);
            float2 uv = floor(p) + f*f*(3. - 2.*f) + .5;
            return float3(noiseMap.eval(uv).rgb) * 2. - 1.;
        }
        float4 fireColor(float v) {
            float4 lower = mix(ember, flame, smoothstep(.23, .63, v));
            float4 upper = mix(gold, core, smoothstep(.76, .99, v));
            return mix(lower, upper, smoothstep(.55, .81, v));
        }
        half4 main(float2 pos) {
            float2 p = (pos - origin) / em;
            if (vertical > .5) p = p.yx;
            float2 flow = float2(p.x + seed + vertical*.62*clock, p.y + clock);
            float3 air = noise(flow * float2(3.2, 2.1) + float2(clock*.53, seed));
            float2 bend = air.xy * float2(.094, .073);
            float3 curl = noise((flow + bend) * float2(7.4, 3.25) + float2(seed, clock*.72));
            float2 folds = flow + bend + curl.xy * float2(.043, .034);
            float3 fine = noise(folds * float2(19., 7.5) - float2(.7, 1.6)*clock);
            float3 filament = noise((folds + fine.xy*.014)*float2(38., 13.7) + float2(seed, 1.7*clock));
            float wave = air.z*.33 + curl.z*.47 + fine.z*.28 + filament.z*.13;
            float2 uv = clamp(p, float2(0.), span);
            float3 stroke = float3(field.eval(uv).rgb);
            if (ink > .5) {
                float leading = 1. - smoothstep(0., .29, abs(p.x * direction - front));
                // Limit the depth contribution so bold strokes still carry
                // visible currents instead of saturating to a flat white.
                float depth = min(.19, .42 * stroke.b);
                float heat = .77 + .31*wave + depth - .14*p.y + .10*leading + .07*curl.x;
                float4 tint = fireColor(heat);
                return half4(tint * intensity);
            }

            // Displace the rising gases more strongly than their roots. Extend
            // the distance outside the texture instead of stretching its edge.
            float above = max(-p.y, 0.);
            float drift = min(1., (stroke.r*2. + above)*2.6);
            float2 q = p + (bend + curl.xy*.047 + fine.xy*.016) * (.10 + drift);
            q.x += above * (.09 + .72*vertical);
            float2 root = clamp(q, float2(0.), span);
            float2 gap = q - root;
            float rise = field.eval(root).r * 1.992 + abs(gap.x)*4.5 + max(-gap.y, gap.y*6.5);
            float d = stroke.g + length(p - uv)*3.;
            float fuel = 1. - smoothstep(-.06, .16, q.x * direction - front);
            float temperature = .85 - rise/reach + (.69 + .47*drift)*wave;
            float veil = 1. - smoothstep(0., .84, d);
            float body = smoothstep(.06, .37, temperature);
            float mist = smoothstep(-.53, .19, temperature);
            float gas = (.76*body + .24*mist) * (.19 + .81*smoothstep(.09, .69, d));
            float opacity = gas + .38*veil*veil*(1. - gas);
            float4 tint = fireColor(.9 * temperature - .31*veil);
            float4 result = tint * (fuel * intensity * opacity);
            return half4(floor(result * 255. + .5)/255.);
        }
    )");
    return effect;
}

SkV4 premul(SkColor color) {
    const auto c = SkColor4f::FromColor(color);
    return SkV4{c.fR*c.fA, c.fG*c.fA, c.fB*c.fA, c.fA};
}

float ease(float p) {
    p = std::clamp(p, 0.f, 1.f);
    return p*p*(3.f - 2.f*p);
}
} // namespace

std::vector<SingingFire> SingingFire::prepare(const ResolvedLine& source, std::vector<SingParticleBurst>& particles) {
    std::vector<SingingFire> fires;
    const auto fireLayer = [](const auto& b) {
        return b.singEnergyLayer >= 0 && (b.kind == "flame" || b.kind == "flame_alt" || b.kind == "flame_glow");
    };
    for (const auto& item : particles) {
        const auto& b = item.burst;
        if (!fireLayer(b)) continue;
        const auto& cell = source.cells.at(b.charIndex);
        if (cell.path.isEmpty()) continue;
        if (fires.empty()) fires.resize(source.cells.size());
        auto& fire = fires[b.charIndex];
        if (fire.ink.isEmpty()) {
            fire.ink = cell.path.computeTightBounds();
            if (fire.ink.isEmpty()) continue;
            fire.em = std::max({1.f, fire.ink.width(), fire.ink.height(), item.boxH * .62f});
            fire.startMs = wipeStart(cell);
            fire.endMs = wipeEnd(cell);
            fire.speed = 1.f / std::max(.01f, b.timeScale);
            fire.ramp.fill(item.argb);
        }
        // A complete singing group carries a backlight. Rasterize the glyph
        // once, regardless of the number of puffs or colour layers.
        if (b.kind == "flame_glow") {
            if (!fire.distances) {
                fire.distances = strokeField(cell.path, fire.ink, fire.em, source.vertical);
                fire.phase = 100.f * fxUnitHash(b.seed, 17);
            }
            continue;
        }
        if (b.singEnergyLayer == 0) {
            const float reach = (.395f * b.travelPx + .54f * b.sizePx) / fire.em;
            fire.pulses.push_back({b.startMs, b.endMs, reach * (.88f + .045f * std::min(b.count, 8))});
        }
        if (b.singEnergyLayer < 4) fire.ramp[b.singEnergyLayer] = item.argb;
    }
    if (fires.empty()) return fires;
    // Keep isolated emitters and explicit image/outline/decoration passes in
    // their authored space. Smoke, sparks and embers retain their own clocks.
    std::erase_if(particles, [&](const SingParticleBurst& item) {
        if (!fireLayer(item.burst) || item.authoredPaint) return false;
        const auto& fire = fires[item.burst.charIndex];
        return fire.distances && !fire.pulses.empty();
    });
    return fires;
}

SingingFire::Frame SingingFire::at(int time, float edge, bool vertical, bool reverse, bool whole) const {
    if (!distances || pulses.empty() || time <= startMs) return {};
    // The planner caps the number of puffs. Keep the strokes alight between
    // them, even on long notes or when particle life is very short.
    const float sustain = .82f * ease(float(time - startMs) / 85.f)
        * (1.f - ease(float(time - endMs) * speed / 260.f));
    float intensity = sustain, reach = pulses.front().reach * sustain;
    for (const auto& pulse : pulses) {
        if (time < pulse.start || time >= pulse.end) continue;
        const float age = float(time - pulse.start) / float(pulse.end - pulse.start);
        const float power = ease(age/.089f) * (1.f - ease((age-.19f)/.47f));
        intensity = std::max(intensity, power);
        reach = std::max(reach, pulse.reach * power);
    }
    if (intensity < .002f) return {};
    const float direction = reverse ? -1.f : 1.f;
    const float front = direction * (edge - (vertical ? ink.top() : ink.left())) / em;
    SkRuntimeShaderBuilder builder(fireEffect());
    builder.child("field") = distances;
    builder.child("noiseMap") = noiseTile();
    builder.uniform("origin") = SkV2{ink.left(), ink.top()};
    builder.uniform("span") = vertical ? SkV2{ink.height()/em, ink.width()/em} : SkV2{ink.width()/em, ink.height()/em};
    builder.uniform("vertical") = vertical ? 1.f : 0.f;
    builder.uniform("direction") = direction;
    builder.uniform("front") = whole ? 10.f : front;
    builder.uniform("em") = em;
    builder.uniform("reach") = std::max(.04f, reach);
    builder.uniform("intensity") = intensity;
    builder.uniform("clock") = float(time - pulses.front().start) * .00142f * speed;
    builder.uniform("seed") = phase;
    auto edgeColor = SkColor4f::FromColor(ramp[0]);
    const float peak = std::max({edgeColor.fR, edgeColor.fG, edgeColor.fB, .001f});
    edgeColor.fR *= edgeColor.fR / peak;
    edgeColor.fG *= edgeColor.fG / peak;
    edgeColor.fB *= edgeColor.fB / peak;
    builder.uniform("ember") = premul(edgeColor.toSkColor());
    // A custom two-colour palette alternates the same pair across four
    // layers. Interpolate it once from the fringe to the hottest ink.
    const bool pair = ramp[0] == ramp[2] && ramp[1] == ramp[3];
    auto outer = premul(ramp[0]);
    const auto inner = premul(ramp[3]);
    // A single inherited colour still needs luminance variation in the ink.
    if (pair && ramp[0] == ramp[3]) outer = SkV4{outer.x*.28f, outer.y*.28f, outer.z*.28f, outer.w};
    builder.uniform("flame") = pair ? outer*.62f + inner*.38f : premul(ramp[1]);
    builder.uniform("gold") = pair ? outer*.31f + inner*.69f : premul(ramp[2]);
    builder.uniform("core") = inner;
    Frame frame;
    builder.uniform("ink") = 0.f;
    frame.plume = builder.makeShader();
    builder.uniform("ink") = 1.f;
    frame.heat = builder.makeShader();
    if (!frame.plume || !frame.heat) throw std::runtime_error("Skia 唱字火焰着色器创建失败");
    const float margin = em * (.42f + reach * .70f);
    const float plume = em * (.22f + 1.9f*reach);
    frame.bounds = SkRect::MakeLTRB(ink.left() - (vertical ? plume : margin),
                                    ink.top() - (vertical ? margin + .81f * plume : plume),
                                    ink.right() + margin, ink.bottom() + margin);
    return frame;
}

sk_sp<SkShader> SingingFire::Frame::tint(sk_sp<SkShader> paint, SkColor solid, bool outline, const SkMatrix* pose) const {
    static const auto effect = compile(R"(
        uniform shader base, heat;
        uniform float outline;
        half4 main(float2 p) {
            float4 source = base.eval(p);
            float4 fire = heat.eval(p);
            float3 hot = fire.rgb;
            if (outline > .5) hot = hot*hot*hot * .58;
            float3 rgb = source.rgb * (1. - fire.a*.92) + hot * source.a * .92;
            return half4(rgb, source.a);
        }
    )");
    SkRuntimeShaderBuilder builder(effect);
    builder.child("base") = paint ? std::move(paint) : SkShaders::Color(solid);
    builder.child("heat") = pose ? heat->makeWithLocalMatrix(*pose) : heat;
    builder.uniform("outline") = outline ? 1.f : 0.f;
    auto shader = builder.makeShader();
    if (!shader) throw std::runtime_error("Skia 笔画火光着色器创建失败");
    return shader;
}
} // namespace subtitle::skia
