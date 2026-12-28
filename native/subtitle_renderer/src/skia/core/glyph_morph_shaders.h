#pragma once

// 顶点着色器传入的纹理坐标保存笔画像素和片内坐标，两个符号位区分部件及花色。
// 所有片元都以当前字幕的预乘色为输入，包括注音、纹理、走字和淡化。
namespace subtitle::skia::morph {
inline constexpr char common[] = R"(
    uniform shader content;
    uniform float p, em;
    float2 localPoint(float2 tex) { return (fract(abs(tex)) - 0.5) * 2.5; }
    float2 origin(float2 tex) { return floor(abs(tex)) + 0.5; }
    float sq(float x) { return x * x; }
    float ellipse(float2 q, float2 center, float2 radii) {
        return length((q - center) / radii);
    }
    float fill(float d) { return 1.0 - smoothstep(0.90, 1.04, d); }
    half4 tint(half4 ink, float3 color, float amount, float a) {
        half3 rgb = mix(ink.rgb, half3(clamp(color, 0.0, 1.0)) * ink.a, half(amount));
        return half4(rgb, ink.a) * half(clamp(a, 0.0, 1.0));
    }
)";

// 正片的变形沿着粒子离开笔画的同一条时间线进行。
inline constexpr char releaseInk[] = R"(
    uniform float2 center, axis;
    uniform float delay, sweep;
    uniform int mode;
    half4 main(float2 pos) {
        float2 q = (pos - center) / em;
        float along = clamp(dot(pos - center, axis), -1.0, 1.0);
        float t = p - delay - sweep * (mode == 1 ? along : abs(along));
        if (t <= 0.0) return content.eval(pos);
        float2 offset;
        float3 color;
        float wave;
        if (mode == 0) {
            float beat = sin(t * 44.0 + q.x * 7.0);
            wave = sin(18.0 * q.x + 7.0 * abs(q.y)) * cos(11.0 * q.y);
            offset = float2(beat * 0.047, -0.13 * (0.5 + 0.5 * wave));
            color = mix(float3(0.48, 0.97, 1.0), float3(0.92, 0.74, 1.0), 0.5 + 0.5 * beat);
        } else if (mode == 1) {
            wave = sin(q.y * 21.0 + q.x * 9.0 + 1.6 * sin(6.0 * q.x));
            offset = float2(0.062 + 0.026 * wave, -0.057 - 0.023 * wave);
            color = float3(1.0, 0.93, 0.68);
        } else if (mode == 2) {
            float2 cell = fract(q * 3.5 + 0.18 * sin(q.yx * 9.0)) - 0.5;
            wave = 1.0 - 2.0 * smoothstep(0.13, 0.49, length(cell));
            offset = 0.27 * cell * (0.7 + 0.3 * wave) - float2(0.0, 0.053);
            color = mix(float3(0.97, 0.71, 1.0), float3(0.53, 0.94, 1.0), 0.5 + 0.5 * wave);
        } else {
            wave = sin(24.0 * q.y - 20.0 * t + sin(7.0 * q.x));
            offset = float2(0.15 * wave, 0.052 * cos(q.x * 10.0 + 16.0 * t));
            color = mix(float3(0.45, 0.94, 0.98), float3(1.0, 0.59, 0.27), 0.5 + 0.5 * wave);
        }
        float lift = smoothstep(0.045, 0.20, t + 0.037 * wave);
        half4 ink = content.eval(pos - em * offset * lift);
        return tint(ink, color, 0.87 * smoothstep(0.0, 0.13, t), 1.0 - lift);
    }
)";

// 翅面以胸部为铰点。上翅较长，下翅带小尾突，暗色翅脉向外辐射。
inline constexpr char butterfly[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        if (tex.x < 0.0) {
            float body = fill(ellipse(q, float2(0.0, 0.13), float2(0.22, 0.58)));
            float head = fill(ellipse(q, float2(0.0, -0.36), float2(0.32, 0.13)));
            float s = clamp(-q.y - 0.37, 0.0, 0.50);
            float antenna = (1.0 - smoothstep(0.01, 0.095, abs(abs(q.x) - s * (0.8 + 1.55 * s))))
                          * smoothstep(-0.90, -0.84, q.y) * smoothstep(0.0, 0.12, s);
            return tint(ink, float3(0.12, 0.13, 0.36) + 0.36 * exp(-20.0 * abs(q.x + 0.07)),
                        0.93, max(max(head, body), antenna));
        }
        float x = 0.5 + 0.5 * q.x;
        float y = q.y;
        float upper = -0.06 - 0.52 * x + 0.071 * sin(4.1 * x);
        float lower = 0.07 + 0.48 * x;
        float upperWidth = (0.055 + 0.405 * sqrt(x)) * sqrt(max(0.0, 1.0 - sq(sq(x * 2.04 - 1.0))));
        float lowerWidth = (0.16 + 0.40 * x) * sqrt(max(0.0, 1.0 - sq(x * 2.57 - 1.0)));
        float a = abs(y - upper) / max(0.001, upperWidth);
        float b = abs(y - lower) / max(0.001, lowerWidth);
        float r = min(a, b) + 0.034 * sin(35.0 * x);
        float edge = max(r, a < b ? x * 1.02 : x * 1.30);
        float tail = fill(ellipse(float2(x - 0.28 * (y - 0.76), y), float2(0.55, 0.76), float2(0.035, 0.20)));
        float silhouette = max(1.0 - smoothstep(0.93, 1.05, edge), tail);
        float ray = y / (x + 0.17) + 0.10 * x;
        float vein = smoothstep(0.88, 1.0, abs(sin(11.5 * ray)));
        float sheen = 0.5 + 0.5 * cos(6.0 * x - 3.3 * y - 12.0 * p);
        float3 blue = mix(float3(0.14, 0.35, 1.0), float3(0.22, 1.0, 0.99), sheen);
        float3 lilac = mix(float3(0.38, 0.20, 0.90), float3(1.0, 0.68, 0.97), sheen);
        float3 enamel = tex.y < 0.0 ? lilac : blue;
        enamel += 0.17 * (1.0 - x) - 0.18 * vein;
        float3 border = float3(0.085, 0.066, 0.25);
        float3 color = mix(enamel, border, smoothstep(0.67, 0.84, edge));
        float spot = (1.0 - smoothstep(0.025, 0.11, abs(edge - 0.855))) * smoothstep(0.58, 0.99, cos(23.0 * ray));
        float eye = ellipse(q, float2(0.07, 0.42), float2(0.154, 0.105));
        color = mix(color, float3(1.0, 0.82, 0.49), fill(eye));
        color = mix(color, border, fill(eye * 1.55));
        color += 0.83 * spot + 0.38 * smoothstep(0.90, 1.0, edge);
        return tint(ink, color, 0.90, silhouette);
    }
)";

// 绒伞的丝线从同一束口散开，细柄受风弯曲，底部是独立的种子。
inline constexpr char dandelion[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        float2 d = float2(q.x, (-q.y - 0.074) * 1.30);
        float r = length(d);
        float angle = atan(d.x, max(0.0001, d.y));
        // 细丝在束口处会挤入同一个像素，按投影间距平滑过渡到平均覆盖率。
        float radius = max(3.0, em * (tex.x < 0.0 ? 0.21 : (tex.y < 0.0 ? 0.38 : 0.57)));
        float lines = clamp(radius * 0.28, 4.0, 29.0);
        float detail = smoothstep(0.29, 1.48, radius * r / lines);
        float strand = angle * lines + 0.47 * sin(13.0 * angle) * detail
                     + 1.13 * r * sin(4.0 * angle + p * 6.0);
        float rim = 0.73 + 0.046 * cos(17.0 * angle) + 0.051 * sin(23.0 * angle);
        float width = clamp(1.31 / radius, 0.023, 0.14);
        float crown = smoothstep(0.0, 0.14, d.y) * (1.0 - smoothstep(rim - width, rim + width, r));
        float fiber = mix(0.32, smoothstep(0.80 - width * 2.8, 1.0, abs(cos(strand))), detail);
        float wisps = mix(0.27, smoothstep(0.75, 1.0, abs(sin(strand * 0.69 + 2.8 * r))), detail);
        float hairs = (0.02 + 0.66 * fiber + 0.23 * wisps) * crown;
        float dew = (1.0 - smoothstep(0.0, width * 2.7, abs(r - rim))) * (0.11 + 0.81 * fiber)
                  * smoothstep(0.02, 0.19, d.y);
        float tuft = 0.17 * exp(-19.0 * sq(r - 0.57)) * smoothstep(-0.02, 0.18, d.y)
                   * (1.0 - smoothstep(0.71, 0.93, r));
        float top = fill(r * 24.0);
        float stemX = q.x + 0.075 * sin(clamp((q.y + 0.074) * 4.20, 0.0, 3.14159));
        float stem = (1.0 - smoothstep(0.0, width * 1.12, abs(stemX))) * step(-0.074, q.y) * step(q.y, 0.69);
        float seed = fill(ellipse(q, float2(0.0, 0.744), float2(0.030 + 0.33 * width, 0.152)));
        float3 silk = mix(float3(1.0, 0.89, 0.63), float3(0.99, 1.0, 1.0), smoothstep(0.04, 0.54, r));
        float3 grain = float3(0.85, 0.49, 0.16) + 0.41 * exp(-33.0 * abs(q.x + 0.014));
        float alpha = max(max(top, stem), max(seed, hairs + dew + tuft));
        return tint(ink, mix(silk, grain, seed), 0.83, alpha);
    }
)";

// 气泡折射原始字面。用球面法线弯曲采样坐标，泡膜内侧透出字色，边缘呈虹彩。
inline constexpr char bubble[] = R"(
    half4 main(float2 tex) {
        float2 anchor = origin(tex);
        half4 ink = content.eval(anchor);
        float2 q = localPoint(tex) * 1.065;
        float r = length(q);
        float z = sqrt(max(0.0, 1.0 - r * r));
        float radius = tex.x < 0.0 ? 0.14 : 0.36;
        half4 refracted = content.eval(anchor + em * radius * q * (0.95 - 0.76 * z));
        float f = 2.1 * q.x + 3.3 * q.y + 6.8 * z + 5.4 * p + (tex.y < 0.0 ? 2.7 : 0.0);
        float3 spectral = 0.69 + 0.31 * cos(float3(f, f + 2.094, f + 4.189));
        float fresnel = sq(1.0 - z);
        float rim = smoothstep(tex.x < 0.0 ? 0.67 : 0.81, 0.97, r);
        float glint = fill(ellipse(float2(0.81 * q.x - 0.586 * q.y, r), float2(0.0, 0.75), float2(0.257, 0.080)));
        glint *= 1.0 - smoothstep(-0.65, -0.24, q.y);
        glint = max(glint, fill(ellipse(q, float2(-0.735, -0.29), float2(0.065, 0.075))));
        float arc = (1.0 - smoothstep(0.0, 0.063, abs(r - 0.855)))
                  * smoothstep(0.52, 0.84, abs(0.51 * q.x + 0.81 * q.y));
        float alpha = 0.05 + 0.22 * float(refracted.a) + 0.56 * rim + 0.42 * fresnel + 0.63 * arc;
        alpha = max(glint, alpha) * (1.0 - smoothstep(tex.x < 0.0 ? 0.84 : 0.94, 1.045, r));
        float3 color = mix(spectral, float3(refracted.rgb), 0.39 * float(refracted.a) * (1.0 - rim));
        color = mix(color, float3(1.0), min(1.0, glint + arc * 0.72));
        return tint(ink, color, 0.92, alpha);
    }
)";

// 俯视锦鲤。横坐标沿脊柱从鼻尖到尾鳍，鳞片和斑纹固定在鱼身上。
inline constexpr char koi[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        float x = 0.5 + 0.5 * q.x;
        float y = q.y;
        float ay = abs(y);
        float head = sqrt(max(0.0, 1.0 - sq(max(0.0, 0.165 - x) / 0.15)));
        float waist = 1.0 - smoothstep(0.21, 0.72, x);
        float width = head * (0.106 + 0.35 * waist) * (0.91 + 0.09 * smoothstep(0.10, 0.29, x));
        float hull = (1.0 - smoothstep(width - 0.032, width + 0.029, ay))
                   * smoothstep(0.013, 0.029, x) * (1.0 - smoothstep(0.695, 0.757, x));
        float side = y < 0.0 ? -1.0 : 1.0;
        float reach = 0.47 + 0.056 * sin(18.0 * p + side);
        float fin = fill(ellipse(float2(x - 0.20 * ay, ay), float2(0.216, reach), float2(0.094, 0.343)));
        fin = max(fin, 0.91 * fill(ellipse(float2(x - 0.31 * ay, ay), float2(0.42, 0.26), float2(0.048, 0.24))));
        float f = clamp((x - 0.662) / 0.314, 0.0, 1.0);
        float lobe = 0.08 + 0.52 * smoothstep(0.03, 0.93, f);
        float cut = 0.828 + 0.213 * ay + 0.018 * sin(5.6 * ay);
        float tail = (1.0 - smoothstep(lobe - 0.04, lobe + 0.04, ay)) * (1.0 - smoothstep(cut - 0.025, cut, x))
                   * smoothstep(0.651, 0.695, x);
        float rays = 0.5 + 0.5 * cos(x > 0.66 ? 55.0 * ay / (f + 0.135) : 138.0 * (x - 0.16 * ay));
        float fins = max(fin, tail) * (0.53 + 0.28 * rays);
        float3 finColor = mix(float3(1.0, 0.54, 0.16), float3(1.0, 0.99, 0.91), 0.42 + 0.30 * rays + 0.26 * ay);
        float phase = tex.y < 0.0 ? 2.4 : 0.0;
        float pigment = sin(x * 33.0 + y * 5.4 + phase) + 0.83 * cos(x * 45.0 - y * 9.0)
                    + 0.37 * sin(y * 19.0 + x * 61.0) + 0.18 * sin(x * 90.0 + y * 23.0 + phase);
        float cap = fill(ellipse(q, float2(-0.723, -0.034), float2(0.143, 0.224)));
        float mask = max(smoothstep(0.03, 0.25, pigment) * smoothstep(0.14, 0.26, x), cap);
        float3 flame = tex.x < 0.0 ? float3(1.0, 0.55, 0.045) : float3(1.0, 0.145, 0.052);
        float3 scales = mix(float3(1.0, 0.98, 0.88), flame, mask);
        float black = smoothstep(0.80, 1.13, sin(41.0 * x + y * 7.1) + 0.32 * cos(19.0 * y));
        if (tex.y < 0.0) scales = mix(scales, float3(0.11, 0.10, 0.18), black * smoothstep(0.17, 0.26, x));
        float eye = fill(ellipse(float2(x, ay), float2(0.113, 0.32), float2(0.017, 0.055)));
        float shine = exp(-56.0 * sq(y + 0.13)) * (1.0 - smoothstep(0.34, 0.68, x));
        scales *= 1.0 - 0.22 * smoothstep(0.0, max(width, 0.04), ay);
        scales += 0.25 * shine + 0.047 * sin(207.0 * x + 1.6 * cos(31.0 * y)) * smoothstep(0.18, 0.28, x);
        scales = mix(scales, float3(0.096, 0.064, 0.066), eye);
        scales += 0.86 * fill(ellipse(float2(x, ay), float2(0.108, 0.302), float2(0.005, 0.021)));
        return tint(ink, mix(finColor, scales, hull), 0.96, max(hull, fins));
    }
)";

// 细粒、破泡的水珠及波纹作为同一层，先于主体绘制。
inline constexpr char accent[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        float r = length(q);
        if (tex.x < 0.0) {
            float ring = 1.0 - smoothstep(0.0, 0.049, abs(r - 0.87));
            if (tex.y > 0.0) ring += 0.50 * (1.0 - smoothstep(0.0, 0.055, abs(r - 0.57)));
            float arc = 0.55 + 0.45 * sin(6.0 * q.x + 8.0 * q.y + p * 6.0);
            return tint(ink, float3(0.52, 0.96, 1.0), 0.82, ring * arc);
        }
        float a = (1.0 - smoothstep(0.0, 0.98, r)) * (0.24 + 0.76 * exp(-5.0 * r * r));
        float3 light = tex.y < 0.0 ? float3(1.0, 0.90, 0.54) : float3(0.61, 0.95, 1.0);
        return tint(ink, light + 0.25 * a, 0.83, a);
    }
)";
} // namespace subtitle::skia::morph
