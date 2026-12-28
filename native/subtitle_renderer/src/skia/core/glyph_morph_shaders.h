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
    uniform float delay, sweep, flash;
    uniform int mode, along;
    half4 pulse(half4 ink) {
        ink.rgb = mix(ink.rgb, half3(ink.a), half(flash * 0.88));
        return ink;
    }
    half4 main(float2 pos) {
        float2 q = (pos - center) / em;
        float loc = clamp(dot(pos - center, axis), -1.0, 1.0);
        float t = p - delay - sweep * (along != 0 ? loc : abs(loc));
        if (t <= 0.0) return pulse(content.eval(pos));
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
        } else if (mode == 3) {
            wave = sin(dot(q, float2(27.0, 31.0)) + 3.0 * sin(13.0 * q.x)) * cos(24.0 * q.y - t * 18.0);
            offset = float2(0.047 * wave, -0.11 - 0.069 * wave);
            color = mix(float3(0.56, 1.0, 0.58), float3(1.0, 0.94, 0.27), 0.5 + 0.5 * wave);
        } else if (mode == 4) {
            float2 fold = fract(float2(q.x + q.y, q.y - q.x) * 2.2) - 0.5;
            wave = 1.0 - 4.0 * max(abs(fold.x), abs(fold.y));
            offset = float2(fold.x - fold.y, fold.x + fold.y) * 0.13 - float2(0.0, 0.06);
            color = mix(float3(1.0, 0.50, 0.44), float3(1.0, 0.96, 0.84), smoothstep(-0.7, 0.25, wave));
        } else if (mode == 5) {
            float2 facet = floor((q + 0.021 * sin(q.yx * 54.0)) * 8.0);
            wave = sin(dot(facet, float2(21.3, 7.9)) + 19.0 * t);
            offset = float2(wave * 0.13, -0.037 + 0.127 * cos(facet.x * 10.7 + facet.y));
            float shine = exp(-sq((t - 0.062) * 35.0 + wave));
            color = mix(float3(0.98, 0.62 + 0.18 * wave, 0.12), float3(1.0, 1.0, 0.82), shine);
        } else if (mode == 6) {
            bool portrait = axis.y != 0.0;
            float2 w = portrait ? q.yx : q;
            float curl = sin(2.1 * w.x + 3.9 * w.y - 8.0 * t);
            wave = sin(57.0 * w.y + 3.6 * curl + w.x);
            offset = float2(0.145 + 0.073 * wave, -0.047 + 0.071 * curl);
            if (portrait) offset = offset.yx;
            color = mix(float3(0.55, 0.96, 1.0), float3(0.90, 0.63, 1.0), 0.5 + 0.5 * wave);
        } else {
            float2 lens = fract(2.45 * q + 0.12 * sin(q.yx * 8.0)) - 0.5;
            wave = cos(12.0 * length(lens) + 13.0 * t);
            offset = lens * (0.18 + wave * 0.12) + float2(0.0, -0.09);
            color = mix(float3(0.23, 0.64, 0.94), float3(0.88, 1.0, 1.0), 0.5 + 0.5 * wave);
        }
        float lift = smoothstep(0.045, 0.20, t + 0.037 * wave);
        half4 ink = pulse(content.eval(pos - em * offset * lift));
        return tint(ink, color, 0.87 * smoothstep(0.0, mode == 5 ? 0.05 : 0.13, t), 1.0 - lift);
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

// 黄绿色腹灯的白芯、近晕、远晕。近景有半透明的两翼，暗部仍透出后面的光点。
inline constexpr char firefly[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        float r = dot(q, q);
        float3 light = tex.y < 0.0 ? float3(0.51, 1.0, 0.39) : float3(0.99, 0.92, 0.19);
        float a = (0.31 * exp(-4.8 * r) + 0.51 * exp(-28.0 * r)) * (1.0 - smoothstep(0.60, 0.98, r));
        if (tex.x < 0.0) {
            float2 s = float2(q.x, abs(q.y));
            float spread = 0.17 + 0.07 * sin(61.0 * p + origin(tex).x);
            float wing = fill(ellipse(float2(s.x + 0.97 * s.y, s.y), float2(0.26, spread), float2(0.06, 0.128)));
            float head = fill(ellipse(q, float2(0.167, 0.0), float2(0.083, 0.058)));
            a += wing * 0.4 + head * 0.4;
            light = mix(light, float3(0.93, 1.0, 0.86), 0.58 * wing);
            light = mix(light, float3(0.15, 0.34, 0.14), 0.8 * head);
        }
        float hot = exp(-91.0 * r);
        float core = 1.0 - smoothstep(0.004, 0.020, r);
        return tint(ink, mix(light, float3(1.0, 1.0, 0.84), max(core, hot)), 0.96, a + 0.56 * hot + core);
    }
)";

// 三角形内的折线和和纸纤维随纸面运动。折背朱红，纸边点缀少量金色。
inline constexpr char paper[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 uv = localPoint(tex);
        float edge = min(min(uv.x, uv.y), 1.0 - uv.x - uv.y);
        float pulp = sin(uv.x * 137.0 + sin(uv.y * 52.0)) * cos(uv.y * 178.0);
        float3 base = tex.x < 0.0 ? float3(0.99, 0.255, 0.19) : float3(1.0, 0.969, 0.903);
        float3 gold = float3(1.0, 0.74, 0.29);
        float fleck = smoothstep(0.91, 0.99, pulp) * smoothstep(0.38, 0.74, uv.y);
        base = mix(base, gold, tex.y < 0.0 ? 0.93 : fleck);
        base += 0.026 * pulp + 0.065 * uv.y;
        base = mix(base, float3(1.0, 0.90, 0.61), 0.51 * (1.0 - smoothstep(0.0, 0.028, edge)));
        return tint(ink, base, 0.96, 1.0);
    }
)";

// 不规则切口和细皱褶打散镜面高光，大箔片翻到反光角度时才出现十字闪光。
inline constexpr char foil[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        if (tex.x < 0.0) {
            float2 d = abs(q);
            float star = (1.0 - smoothstep(0.002, 0.028, d.x * d.y)) * (1.0 - smoothstep(0.0, 1.0, length(q)));
            return tint(ink, float3(1.0, 1.0, 0.87), 0.99, star);
        }
        float grain = sin(q.x * 12.7 + 1.7 * sin(q.y * 8.5)) * cos(10.0 * q.y + q.x);
        if (tex.y < 0.0) q.x = -q.x;
        float cut = max(max(abs(q.x + 0.17 * q.y), abs(q.y - 0.06 * q.x)), dot(q, float2(0.74, -0.71)));
        cut = max(cut, -dot(q, float2(0.95, 0.47))) + 0.026 * grain;
        float phase = 0.07 * origin(tex).x + 0.16 * origin(tex).y + 13.0 * p;
        float band = 0.50 + 0.50 * sin(3.3 * q.x + 2.52 * abs(q.y) + phase + 0.38 * grain);
        float3 base = mix(float3(0.94, 0.52, 0.048), float3(1.0, 0.87, 0.41), band);
        base = mix(base, float3(1.0, 1.0, 0.85), smoothstep(0.86, 1.0, band));
        base += 0.042 * grain + 0.15 * smoothstep(0.65, 0.84, cut);
        return tint(ink, base, 0.97, 1.0 - smoothstep(0.78, 0.94, cut));
    }
)";

// 主丝带里有细的伴丝。亮点沿丝滑动，丝尾逐渐变细，直接在透明字幕层上合成。
inline constexpr char thread[] = R"(
    half4 main(float2 tex) {
        half4 ink = content.eval(origin(tex));
        float2 q = localPoint(tex);
        float s = q.x * 0.5 + 0.5;
        float v = q.y;
        float wave = sin(8.7 * s - 12.0 * p + 0.14 * origin(tex).x);
        float fade = smoothstep(0.0, 0.19, s) * (1.0 - smoothstep(0.86, 1.0, s));
        float3 silk = tex.y < 0.0 ? float3(0.82, 0.55, 1.0) : float3(0.39, 0.90, 1.0);
        float core = exp(-52.0 * sq(v - 0.12 * wave));
        float halo = 0.39 * exp(-4.8 * sq(v));
        float fine = exp(-100.0 * sq(v + 0.36 * wave + 0.19));
        fine += 0.75 * exp(-123.0 * sq(v - 0.33 - 0.23 * wave));
        float gleam = exp(-sq(7.0 * (s - p * 1.62 + 0.32)));
        float3 color = mix(silk, float3(1.0, 0.97, 1.0), 0.42 * core + 0.50 * gleam);
        float a = halo + 0.67 * core + fine * (tex.x < 0.0 ? 0.54 : 0.12) + 0.39 * gleam * halo;
        return tint(ink, color, 0.92, a * fade);
    }
)";

// 同一组四边形分别绘制碎片、纸签与半透明玻璃罩。罩口、釉花与高光随罩体一起转动。
inline constexpr char glass[] = R"(
    half4 main(float2 tex) {
        float2 q = localPoint(tex);
        half4 ink = content.eval(origin(tex));
        float3 ice = float3(.29,.82,1.0);
        float3 pearl = float3(.94,1.0,1.0);
        if (tex.x < 0.0) {
            if (tex.y < 0.0) {
                float d = abs(q.x + .32*q.y) + 1.19*abs(q.y);
                float shine = smoothstep(.21,.87,d) + .2*sin(17.0*p + q.x*8.0);
                float3 hue = mix(ice, float3(1.0,.63,.84), smoothstep(.1,.58,q.x));
                return tint(ink, mix(hue,pearl,shine), .87, fill(d)*(.28+.67*shine));
            }
            float thread = 1.0-smoothstep(.038,.11,abs(q.x));
            float bead = fill(ellipse(q,float2(0.0,-.74),float2(.47,.13)));
            float paper = fill(max(abs(q.x),abs(q.y-.385)*1.65));
            float stripe = smoothstep(.44,.55,cos(q.y*17.0+q.x*1.7));
            float3 dye = mix(float3(.11,.54,.82),float3(.57,.97,1.0),stripe);
            float3 color = mix(float3(1.0,.76,.34),dye,paper);
            return tint(ink,color,.91,max(max(thread,bead),paper*.86));
        }
        float2 u = float2(q.x/.92,(q.y-.04)/.95);
        float radius = length(u);
        float rim = ellipse(q,float2(0.0,.54),float2(.78,.146));
        float bell = fill(radius) * (1.0-smoothstep(.51,.57,q.y));
        float band = exp(-sq((rim-1.0)*6.7));
        float shine = exp(-sq((radius-.924)*21.0));
        float gleam = fill(ellipse(float2(q.x-.45*q.y,q.y),float2(-.41,-.39),float2(.10,.26)));
        float2 petal = q-float2(.29,.053);
        float flower = fill(length(petal) / (.212 + .052*cos(5.0*atan(petal.y,petal.x))));
        float3 paint = tex.y < 0.0 ? float3(1.0,.30,.27) : float3(.32,.46,1.0);
        paint = mix(float3(1.0,.85,.38),paint,smoothstep(.043,.067,length(petal)));
        half4 refraction = content.eval(origin(tex)+q*em*(.21+.25*radius));
        float3 color = mix(ice,pearl,.47*radius+.31*float(refraction.a));
        color = mix(color,paint,flower);
        color = mix(color,pearl,clamp(shine + gleam + .89*band,0.0,1.0));
        float hook = fill(ellipse(q,float2(0.0,-.888),float2(.096,.115)));
        float opacity = bell*(.23+.46*radius*radius+.64*shine+.95*gleam+.79*flower);
        return tint(ink,color,.96,max(max(opacity,hook),.88*band+.23*fill(rim)));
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
            float arc = 0.55 + 0.45 * sin(6.0 * q.x + 8.0 * q.y + p * 6.0);
            return tint(ink, float3(0.52, 0.96, 1.0), 0.82, ring * arc);
        }
        float a = (1.0 - smoothstep(0.0, 0.98, r)) * (0.24 + 0.76 * exp(-5.0 * r * r));
        float3 light = tex.y < 0.0 ? float3(1.0, 0.90, 0.54) : float3(0.61, 0.95, 1.0);
        return tint(ink, light + 0.25 * a, 0.83, a);
    }
)";
} // namespace subtitle::skia::morph
