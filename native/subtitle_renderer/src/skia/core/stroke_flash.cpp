#include "stroke_flash.h"
#include "include/core/SkShader.h"
#include "include/core/SkM44.h"
#include "include/effects/SkRuntimeEffect.h"
#include <stdexcept>

namespace subtitle::skia {
void SungFlashSweep::apply(SkPaint& paint, const krok::subtitle::native::RgbaColor& color, float strength) const {
    if (newest <= 0) return;
    static const auto effect = [] {
        auto result = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader sung;
            layout(color) uniform half4 flash;
            uniform float2 axis, amounts;
            uniform float4 edges;
            uniform float lastEdge, strength;

            float3 hsv(float3 rgb) {
                float v = max(rgb.r, max(rgb.g, rgb.b));
                float d = v - min(rgb.r, min(rgb.g, rgb.b));
                if (d <= 0) return float3(0, 0, v);
                float h = v == rgb.r ? (rgb.g-rgb.b)/d :
                          v == rgb.g ? (rgb.b-rgb.r)/d+2 : (rgb.r-rgb.g)/d+4;
                return float3(fract(h/6), d/v, v);
            }
            float passage(float p, float lo, float hi) {
                return hi > lo ? clamp((p-lo)/(hi-lo), 0, 1) : (p > lo ? 1 : 0);
            }
            half4 main(float2 p) {
                half4 base = sung.eval(p);
                float x = dot(p, axis);
                float fraction = 0.25 * (passage(x,edges.x,edges.y) + passage(x,edges.y,edges.z)
                                       + passage(x,edges.z,edges.w) + passage(x,edges.w,lastEdge));
                float t = mix(amounts.x, amounts.y, fraction);
                t = smoothstep(0, 1, t) * strength * flash.a;
                if (t <= 0 || base.a <= 0) return base;
                float3 a = hsv(base.rgb/base.a), b = hsv(flash.rgb);
                if (a.y == 0) a.x = b.x;
                if (b.y == 0) b.x = a.x;
                // Interpolate from the flash back to the sung hue. Take the
                // same negative half-turn tie as the gradient path editor.
                float h = b.x + (fract(a.x-b.x+0.5)-0.5)*(1-t);
                float3 wheel = clamp(abs(fract(h+float3(0,2.0/3,1.0/3))*6-3)-1,0,1);
                float3 rgb = mix(float3(1),wheel,mix(a.y,b.y,t))*mix(a.z,b.z,t);
                return half4(rgb*base.a,base.a);
            }
        )"));
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    }();
    SkRuntimeShaderBuilder builder(effect);
    const auto rgba = encodedColor(color);
    builder.uniform("flash") = SkColor4f{rgba[0], rgba[1], rgba[2], rgba[3]};
    builder.uniform("strength") = strength;
    builder.uniform("axis") = vertical ? SkV2{0, direction} : SkV2{direction, 0};
    builder.uniform("amounts") = SkV2{oldest, newest};
    builder.uniform("edges") = SkV4{edges[0], edges[1], edges[2], edges[3]};
    builder.uniform("lastEdge") = edges.back();
    builder.child("sung") = paint.getShader() ? paint.refShader() : SkShaders::Color(paint.getColor4f(), nullptr);
    paint.setColor(SK_ColorWHITE);
    paint.setShader(builder.makeShader());
}
}
