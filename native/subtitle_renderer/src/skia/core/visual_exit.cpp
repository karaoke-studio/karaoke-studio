#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/core/SkVertices.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>

namespace subtitle::skia {
namespace {
float unit(float value) { return std::clamp(value, 0.f, 1.f); }

// 关机时四角先内收，中央随后压成亮线，最后只剩荧光余晖。开机倒放同一相位。
void drawCrt(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em) {
    const auto ramp = [p](float start, float end) {
        const float t = unit((p - start) / (end - start));
        return t * t * (3.f - 2.f * t);
    };
    const float bend = ramp(0.f, .21f);
    const float collapse = ramp(.04f, .43f);
    const float beam = ramp(.26f, .42f);
    const float retract = ramp(.47f, .82f);
    const float afterglow = 1.f - ramp(.82f, 1.f);
    const float widthScale = 1.f - .065f * bend;
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.translate(ink.centerX(), ink.centerY());
    if (beam < 1.f) {
        // 按整行墨迹宽高归一化，避免长句与短句的弯曲程度不同。
        // 依次反解纵、横两个方向的收缩，边缘处限制形变，避免角落翻折。
        static const auto warp = SkRuntimeEffect::MakeForShader(SkString(R"(
            uniform shader content;
            uniform float2 center;
            uniform float2 halfSize;
            uniform float bend;
            half4 main(float2 pos) {
                float x = clamp(pos.x / halfSize.x, -1.0, 1.0);
                pos.y /= 1.0 - 0.62 * bend * x * x;
                float y = clamp(pos.y / halfSize.y, -1.0, 1.0);
                pos.x /= 1.0 - 0.10 * bend * y * y;
                return content.eval(center + pos);
            }
        )"));
        if (!warp.effect) throw std::runtime_error(warp.errorText.c_str());
        SkRuntimeShaderBuilder shader(warp.effect);
        shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                    SkSamplingOptions(SkFilterMode::kLinear));
        shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
        shader.uniform("halfSize") = SkV2{.5f * ink.width(), .5f * ink.height()};
        shader.uniform("bend") = bend;
        SkAutoCanvasRestore squash(&canvas, true);
        canvas.scale(widthScale, 1.f - collapse);
        SkPaint paint;
        paint.setShader(shader.makeShader());
        paint.setAlphaf(1.f - beam);
        // SrcATop 只提亮已有笔画，保留字间空隙和透明导出的 alpha。
        const auto flash = SkColorSetARGB(unsigned(235.f * collapse * collapse), 230, 252, 255);
        paint.setColorFilter(SkColorFilters::Blend(flash, SkBlendMode::kSrcATop));
        canvas.drawRect(SkRect::MakeXYWH(-ink.centerX(), -ink.centerY(), source.width(), source.height()), paint);
    }
    if (beam <= 0.f || afterglow <= 0.f) return;

    // 用到水平线段的距离画白芯和蓝色柔光。线段缩到零时自然变成圆点。
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform float extent;
        uniform float radius;
        half4 main(float2 pos) {
            float d = length(float2(max(abs(pos.x) - extent, 0.0), pos.y)) / radius;
            float core = 1.0 - smoothstep(0.45, 1.35, d);
            float glow = 0.62 * exp(-0.32 * d) + 0.38 * exp(-0.085 * d * d);
            float alpha = mix(glow, 1.0, core);
            float3 rgb = mix(float3(0.20, 0.64, 1.0), float3(1.0), max(core, glow * glow));
            return half4(rgb * alpha, alpha);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    const float extent = .5f * ink.width() * widthScale * (1.f - retract);
    const float radius = std::max(1.f, em * .022f) *
        (1.f + .65f * retract + .7f * (1.f - ramp(.39f, .53f))) * afterglow;
    SkRuntimeShaderBuilder shader(program.effect);
    shader.uniform("extent") = extent;
    shader.uniform("radius") = radius;
    SkPaint light;
    light.setShader(shader.makeShader());
    light.setAlphaf(beam * afterglow);
    const float pad = radius * 18.f;
    canvas.drawRect(SkRect::MakeLTRB(-extent - pad, -pad, extent + pad, pad), light);
}

// 直接在当前行的预乘图层上反向采样。用屏幕像素计算半径，长句和竖排也有圆形的中心。
void drawBlackHole(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em) {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        uniform float2 center;
        uniform float radius;
        uniform float spin;
        uniform float scale;
        uniform float horizon;
        uniform float light;
        half4 main(float2 pos) {
            float2 d = pos - center;
            float r2 = dot(d, d);
            float r = sqrt(r2);
            float field = 1.0 / (1.0 + r2 / (radius * radius));
            float angle = spin * field * field;
            float c = cos(angle), s = sin(angle);
            float2 ray = float2(c * d.x + s * d.y, c * d.y - s * d.x);
            // r_src² = (r² + b²) / scale²。越接近视界，径向采样间距越小，笔画拉得越长。
            float lens = sqrt(1.0 + 2.56 * horizon * horizon / max(0.25, r2));
            float2 q = ray * (lens / scale);
            float2 smear = float2(-q.y, q.x) * (0.014 * angle);
            half4 text = content.eval(center + q) * 0.60
                       + content.eval(center + q + smear) * 0.25
                       + content.eval(center + q - smear) * 0.15;
            float edge = r - horizon;
            float width = max(0.8, horizon * 0.10);
            float rim = abs(edge) / width;
            float arc = 0.72 + 0.28 * ray.x / max(r, 0.5);
            float hot = 1.0 - smoothstep(0.0, 1.8, rim);
            float halo = exp(-0.32 * rim);
            float3 tint = mix(float3(0.55, 0.21, 1.0), float3(1.0, 0.52, 0.18), arc);
            float a = light * arc * max(hot, 0.82 * halo);
            half4 ring = half4(mix(tint, float3(1.0, 0.94, 0.81), hot) * a, a);
            float shadow = light * (1.0 - smoothstep(-width, width, edge));
            half4 core = half4(0.02, 0.01, 0.06, 1.0) * half(shadow);
            return ring + (1.0 - ring.a) * (core + (1.0 - core.a) * text);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    const auto ramp = [p](float start, float end) {
        const float t = unit((p - start) / (end - start));
        return t * t * (3.f - 2.f * t);
    };
    const float scale = std::max(.005f, 1.f - ramp(.06f, .97f));
    const float spin = 10.f * p * p * (2.f - p);
    const float size = std::min(em, .85f * std::max(ink.width(), ink.height()));
    const float radius = size * (.38f + scale);
    const float light = ramp(0.f, .24f);
    const float horizon = .15f * size * light * (1.f - ramp(.56f, 1.f));
    SkRuntimeShaderBuilder shader(program.effect);
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("radius") = radius;
    shader.uniform("spin") = spin;
    shader.uniform("scale") = scale;
    shader.uniform("horizon") = horizon;
    shader.uniform("light") = light;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    paint.setAlphaf(1.f - ramp(.89f, 1.f));
    // 切向位移不超过 radius * spin * max(x/(1+x²)²)，为旋出的字面留足空间。
    const float pad = .33f * radius * spin + 2.f;
    const auto cx = ink.centerX(), cy = ink.centerY();
    const auto bounds = SkRect::MakeLTRB(cx * (1.f - scale), cy * (1.f - scale),
        cx + (source.width() - cx) * scale, cy + (source.height() - cy) * scale);
    canvas.drawRect(bounds.makeOutset(pad, pad), paint);
}

// 只由格子位置决定阈值、方向和转速。回拖、跳帧和多线程导出共享同一外观。
float randomCell(int x, int y, unsigned salt) {
    const auto key = std::uint32_t(x) * 0x9e3779b1U ^ std::uint32_t(y) * 0x85ebca6bU;
    return krok::subtitle::native::effects::fxUnitHash(key, salt);
}

struct Mesh {
    std::vector<SkPoint> position, texture;
    std::vector<SkColor> colors;

    // 一次提交所有碎片，避免逐粒生成离屏层或发起绘制调用。
    void vertex(SkPoint src, SkPoint dst, SkColor color) {
        texture.push_back(src);
        position.push_back(dst);
        colors.push_back(color);
    }
    void draw(SkCanvas& canvas, const SkImage& image) const {
        if (position.empty()) return;
        auto triangles = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode, int(position.size()),
                                              position.data(), texture.data(), colors.data());
        SkPaint paint;
        paint.setShader(image.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                          SkSamplingOptions(SkFilterMode::kLinear)));
        canvas.drawVertices(triangles, SkBlendMode::kModulate, paint);
    }
};

// 每对折面共用一条凸起的折脊。按书写顺序打开，倒过来从行尾逐折合拢。
void drawSpaceFold(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p,
                   float em, bool vertical, bool reverse) {
    const float length = vertical ? ink.height() : ink.width();
    const float height = vertical ? ink.width() : ink.height();
    const float start = vertical ? ink.top() : ink.left();
    const float center = start + .5f * length;
    const float axis = vertical ? ink.centerX() : ink.centerY();
    const float end = vertical ? source.height() : source.width();
    const float across = vertical ? source.width() : source.height();
    const auto point = [vertical](float u, float v) {
        return vertical ? SkPoint{v, u} : SkPoint{u, v};
    };
    constexpr int maxPairs = 9;
    const int pairs = std::clamp(int(std::round(length / (1.3f * em))), 2, maxPairs);
    const float face = length / (2 * pairs);
    const float edge = std::max(1.4f, .032f * em);
    std::array<float, maxPairs> widths{}, depths{};
    float span = 0.f;
    for (int i = 0; i < pairs; ++i) {
        const float delay = .32f * (reverse ? i : pairs - 1 - i) / (pairs - 1);
        const float t = unit((p - delay) / .58f);
        const float angle = 1.5707963f * t * t * (3.f - 2.f * t);
        widths[i] = std::max(edge / (2 * pairs), face * std::cos(angle));
        depths[i] = std::sin(angle);
        span += 2.f * widths[i];
    }

    // 只在笔画压到几个像素时交接给侧边，避免亚像素采样使折扇末端闪烁。
    const float side = unit((4.f * edge - span) / (3.f * edge));
    if (side < 1.f) {
        Mesh mesh;
        float x = center - .5f * span;
        for (int i = 0; i < pairs; ++i) {
            const float depth = depths[i];
            const float left = -.5f * (depth + depths[std::max(0, i - 1)]);
            const float right = -.5f * (depth + depths[std::min(pairs - 1, i + 1)]);
            for (int half = 0; half < 2; ++half) {
                const int index = i * 2 + half;
                const float u = start + face * index;
                // 组合特效可能截取整张画布。按字面细分梯形，避免透明余量放大三角形插值误差。
                // 四周另接一圈网格，保留描边和滤镜伸出字面的部分。
                const auto vertex = [&](float t, float v) {
                    const float z = half ? std::lerp(depth, right, unit(t)) : std::lerp(left, depth, unit(t));
                    const float y = v + z * (.15f * (v - axis) - .09f * height);
                    const float shade = half ? .40f + .30f * unit(t) : .23f * (1.f - unit(t));
                    const auto c = unsigned(std::lround(255.f * (1.f - depth * shade)));
                    mesh.vertex(point(u + t * face, v), point(x + t * widths[i], y),
                                SkColorSetARGB(unsigned(255.f * (1.f - side)), c, c, c));
                };
                constexpr int slices = 6;
                for (int k = index == 0 ? -1 : 0; k < slices + (index == 2 * pairs - 1); ++k) {
                    const float lo = k < 0 ? -start / face : float(k) / slices;
                    const float hi = k == slices ? (end - u) / face : float(k + 1) / slices;
                    if (hi <= lo) continue;
                    for (int j = -1; j <= slices; ++j) {
                        const float top = j < 0 ? 0.f : axis + height * (float(j) / slices - .5f);
                        const float bottom = j == slices ? across : axis + height * (float(j + 1) / slices - .5f);
                        if (bottom <= top) continue;
                        vertex(lo, top); vertex(hi, top); vertex(hi, bottom);
                        vertex(lo, top); vertex(hi, bottom); vertex(lo, bottom);
                    }
                }
                x += widths[i];
            }
        }
        mesh.draw(canvas, source);
    }
    if (side > 0.f) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setStrokeWidth(edge);
        paint.setColor(SkColorSetARGB(unsigned(255.f * side * unit((1.f - p) / .08f)), 224, 237, 255));
        canvas.drawLine(point(center, axis - .65f * height), point(center, axis + .52f * height), paint);
    }
}

// 大画布和很小的字号也保持有界网格；正常歌词仍按字高决定碎屑大小。
float tileSize(float budgetArea, float requested) {
    return std::max({2.f, requested, std::sqrt(budgetArea / 20000.f)});
}

// 把字框投影到扫描轴。墨迹在行局部坐标中，视口旋转后屏幕水平方向可能同时跨越 x、y。
struct SweepAxis {
    SkVector along, across;
    bool reverse;

    std::array<float, 2> range(const SkRect& ink) const {
        const float x0 = along.x() * ink.left(), x1 = along.x() * ink.right();
        const float y0 = along.y() * ink.top(), y1 = along.y() * ink.bottom();
        return {std::min(x0, x1) + std::min(y0, y1), std::max(x0, x1) + std::max(y0, y1)};
    }
};

SweepAxis sweepAxis(const SkCanvas& canvas, const VisualExit& effect, bool lineVertical, bool lineReverse) {
    const auto dir = effect.direction;
    const bool writing = dir == VisualSweepDirection::Writing;
    const bool vertical = writing ? lineVertical : dir == VisualSweepDirection::Up || dir == VisualSweepDirection::Down;
    // 燃烧退场沿书写方向时遵从原有反向行；入场倒放消散比例，需要翻转内部扫描轴。
    const bool negative = writing ? (!effect.entering && effect.kind == VisualExitKind::Burn && lineReverse)
                                  : dir == VisualSweepDirection::Left || dir == VisualSweepDirection::Up;
    const bool reverse = negative != effect.entering;
    SweepAxis axis = vertical ? SweepAxis{{0.f, 1.f}, {1.f, 0.f}, reverse}
                              : SweepAxis{{1.f, 0.f}, {0.f, 1.f}, reverse};
    // 风化退场的四个旧档位在行局部坐标中生效，保留已有工程旋转视口后的运动。
    if (writing || (!effect.entering && effect.kind == VisualExitKind::Wind)) return axis;
    // 明确指定的入场方向和燃烧退场方向使用画面坐标，将扫描轴投回歌词图层。
    const auto matrix = canvas.getTotalMatrix();
    const float x = vertical ? matrix.getSkewY() : matrix.getScaleX();
    const float y = vertical ? matrix.getScaleY() : matrix.getSkewX();
    const float scale = std::hypot(x, y);
    if (scale > 0.f) {
        axis.along = {x / scale, y / scale};
        axis.across = vertical ? SkVector{y / scale, -x / scale} : SkVector{-y / scale, x / scale};
    }
    return axis;
}

void drawBlocks(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
                bool wind, const SweepAxis& axis, float budgetArea) {
    Mesh mesh;
    const float tile = tileSize(budgetArea, std::round(em * (wind ? .055f : .10f)));
    const float direction = axis.reverse ? -1.f : 1.f;
    const auto [start, end] = axis.range(ink);
    // 格点固定在本行字面，即使相机只看到行尾也必须采样与整行同一批碎屑。
    const float ox = std::floor(ink.left()), oy = std::floor(ink.top());
    const int x0 = int(std::floor(-ox / tile)), x1 = int(std::ceil((source.width() - ox) / tile));
    const int y0 = int(std::floor(-oy / tile)), y1 = int(std::ceil((source.height() - oy) / tile));
    constexpr int order[] = {0, 1, 2, 0, 2, 3};
    for (int y = y0; y < y1; ++y) for (int x = x0; x < x1; ++x) {
        const float left = ox + x * tile, top = oy + y * tile;
        const float right = left + tile, bottom = top + tile;
        const SkPoint center{(left + right) * .5f, (top + bottom) * .5f};
        const float seed = randomCell(x, y, 37);
        float dx = 0.f, dy = 0.f, scale = 1.f, opacity = 1.f;
        if (wind) {
            // 风从一侧逐步剥落笔画，已经离开的碎屑顺风漂移、缩小并变透明。
            const float projected = center.x() * axis.along.x() + center.y() * axis.along.y();
            float along = (projected - start) / std::max(end - start, 1.f);
            if (axis.reverse) along = 1.f - along;
            const float age = unit((p - .66f * unit(along) - .11f * seed) / .23f);
            if (age >= 1.f) continue;
            const float travel = direction * em * (.55f + .65f * seed) * age * age;
            const float drift = em * (.44f * randomCell(x, y, 83) - .30f) * age;
            dx = axis.along.x() * travel + axis.across.x() * drift;
            dy = axis.along.y() * travel + axis.across.y() * drift;
            opacity = 1.f - age * age;
            scale = 1.f - .62f * age;
        } else if (p >= seed) {
            // 数字解体原地灭格；没有位移、附加粒子或像素间逐帧重掷阈值。
            continue;
        }
        const SkPoint corners[] = {{left, top}, {right, top}, {right, bottom}, {left, bottom}};
        const auto color = SkColorSetARGB(unsigned(std::lround(255.f * opacity)), 255, 255, 255);
        for (const int i : order) {
            const SkPoint q = corners[i];
            mesh.vertex(q, {center.x() + (q.x() - center.x()) * scale + dx,
                            center.y() + (q.y() - center.y()) * scale + dy}, color);
        }
    }
    mesh.draw(canvas, source);
}

// 邻接晶片共用抖动后的顶点，先出现裂缝，随后整片旋转、分离并下坠。
void drawCrystal(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em, float budgetArea) {
    Mesh mesh;
    const float tile = tileSize(budgetArea, em * .38f);
    const float ox = ink.left(), oy = ink.top();
    const int x0 = int(std::floor(-ox / tile)) - 1, x1 = int(std::ceil((source.width() - ox) / tile)) + 1;
    const int y0 = int(std::floor(-oy / tile)) - 1, y1 = int(std::ceil((source.height() - oy) / tile)) + 1;
    const auto corner = [&](int x, int y) -> SkPoint {
        const float jitterX = .58f * (randomCell(x, y, 19) - .5f);
        const float jitterY = .58f * (randomCell(x, y, 23) - .5f);
        return {ox + (x + jitterX) * tile, oy + (y + jitterY) * tile};
    };
    for (int y = y0; y < y1; ++y) for (int x = x0; x < x1; ++x) {
        const std::array<SkPoint, 4> corners{corner(x, y), corner(x+1, y), corner(x+1, y+1), corner(x, y+1)};
        const int diagonal = randomCell(x, y, 29) < .5f ? 0 : 1;
        for (int part = 0; part < 2; ++part) {
            const auto a = corners[diagonal], b = corners[(diagonal + part + 1) % 4],
                       c = corners[(diagonal + part + 2) % 4];
            const SkPoint center{(a.x()+b.x()+c.x())/3.f, (a.y()+b.y()+c.y())/3.f};
            const float seed = randomCell(2*x + part, y, 43);
            const float move = unit((p - .12f - .13f * seed) / .75f);
            const float fade = unit((p - .57f - .10f * seed) / (.43f - .10f * seed));
            const float scale = 1.f - .10f * unit(p/.18f) - .21f * move;
            const float angle = (seed - .5f) * 1.8f * move;
            const float cs = scale * std::cos(angle), sn = scale * std::sin(angle);
            const float radialX = std::clamp((center.x() - ink.centerX()) / std::max(ink.width()*.5f, 1.f), -1.f, 1.f);
            const float radialY = std::clamp((center.y() - ink.centerY()) / std::max(ink.height()*.5f, 1.f), -1.f, 1.f);
            const float dx = em * move * (.72f * radialX + .54f * (randomCell(2*x+part,y,47) - .5f));
            const float dy = em * move * (.47f * radialY + .40f * (seed - .5f) + .72f * move);
            const auto color = SkColorSetARGB(unsigned(std::lround(255.f * (1.f-fade))), 255, 255, 255);
            for (const auto q : {a, b, c}) {
                const float qx = q.x() - center.x(), qy = q.y() - center.y();
                mesh.vertex(q, {center.x() + dx + cs*qx - sn*qy,
                                center.y() + dy + sn*qx + cs*qy}, color);
            }
        }
    }
    mesh.draw(canvas, source);
}

// 采样实际字面覆盖率，发光只在正在炭化的笔画边缘出现，不染背景透明像素。
void drawBurn(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float progress,
              float em, const SweepAxis& axis) {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        uniform float2 axis;
        uniform float2 anchor;
        uniform float front;
        uniform float em;
        float hash(float2 p) {
            float2 c = mod(p, 256.0);
            float n = mod(dot(c, float2(37,17)), 256.0);
            n = mod(n*n*17.0 + c.x*29.0 + c.y*43.0, 256.0);
            return mod(n*47.0 + floor(n/8.0)*31.0, 256.0) / 255.0;
        }
        float noise(float2 p) {
            float2 i = floor(p), f = fract(p);
            float2 w = f*f*(3.0-2.0*f);
            return mix(mix(hash(i),hash(i+float2(1,0)),w.x),
                       mix(hash(i+float2(0,1)),hash(i+1.0),w.x),w.y);
        }
        half4 main(float2 pos) {
            half4 c = content.eval(pos);
            float2 local = pos - anchor;
            float irregular = .28*(noise(local/(.40*em))-.5) + .075*(noise(local/(.105*em))-.5);
            float d = dot(pos,axis) - front + em * irregular;
            float cover = smoothstep(-.65,.65,d);
            float rim = 1.0 - smoothstep(.012*em, max(1.1,.052*em), d);
            float charred = 1.0 - smoothstep(.043*em, max(1.5,.112*em), d);
            float3 hot = mix(float3(1,.29,.035), float3(1,.90,.43), rim*rim);
            float3 rgb = mix(float3(c.rgb), float3(.18,.055,.025)*c.a, charred);
            return half4(mix(rgb,hot*c.a,rim),c.a)*half(cover);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    SkRuntimeShaderBuilder b(program.effect);
    b.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                          SkSamplingOptions(SkFilterMode::kNearest));
    const float direction = axis.reverse ? -1.f : 1.f;
    b.uniform("axis") = SkV2{axis.along.x() * direction, axis.along.y() * direction};
    b.uniform("anchor") = SkV2{ink.left(),ink.top()};
    const auto [start, end] = axis.range(ink);
    const float lo = axis.reverse ? -end : start, hi = axis.reverse ? -start : end;
    // 半个字号的余量覆盖墨边、描边与火线本身，窗口首尾均没有闪跳。
    b.uniform("front") = std::lerp(lo - .5f*em, hi + .5f*em, progress);
    b.uniform("em") = em;
    SkPaint paint;
    paint.setShader(b.makeShader());
    canvas.drawRect(SkRect::MakeWH(float(source.width()),float(source.height())),paint);
}
}

VisualExitKind VisualExit::fromId(std::string_view id) {
    if (id == "wind_dissolve") return VisualExitKind::Wind;
    if (id == "burn_erosion") return VisualExitKind::Burn;
    if (id == "digital_dissolve") return VisualExitKind::Digital;
    if (id == "crystal_shatter") return VisualExitKind::Crystal;
    if (id == "crt") return VisualExitKind::Crt;
    if (id == "signal_glitch") return VisualExitKind::Glitch;
    if (id == "vhs_rewind") return VisualExitKind::Vhs;
    if (id == "hologram") return VisualExitKind::Hologram;
    if (id == "data_decode") return VisualExitKind::Decode;
    if (id == "text_scramble") return VisualExitKind::Scramble;
    if (id == "pixel_rebuild") return VisualExitKind::Pixelate;
    if (id == "dimension_slash") return VisualExitKind::DimensionSlash;
    if (id == "iai_slash") return VisualExitKind::IaiSlash;
    if (id == "swallow_return") return VisualExitKind::SwallowReturn;
    if (id == "twin_blades") return VisualExitKind::TwinBlades;
    if (id == "crescent_slash") return VisualExitKind::CrescentSlash;
    if (id == "sword_rain") return VisualExitKind::SwordRain;
    if (id == "rift_slash") return VisualExitKind::RiftSlash;
    if (id == "ink_slash") return VisualExitKind::InkSlash;
    if (id == "lightning_cut") return VisualExitKind::LightningCut;
    if (id == "piercing_arrow") return VisualExitKind::PiercingArrow;
    if (id == "blade_storm") return VisualExitKind::BladeStorm;
    if (id == "snow_moon_flower") return VisualExitKind::SnowMoonFlower;
    if (id == "black_hole") return VisualExitKind::BlackHole;
    if (id == "space_fold") return VisualExitKind::SpaceFold;
    if (id == "water_refraction") return VisualExitKind::WaterRefraction;
    if (id == "mirror_flip") return VisualExitKind::MirrorFlip;
    if (id == "lens_focus") return VisualExitKind::LensFocus;
    if (id == "long_exposure") return VisualExitKind::LongExposure;
    if (id == "backlight") return VisualExitKind::Backlight;
    if (id == "prism_dispersion") return VisualExitKind::PrismDispersion;
    if (id == "film_burn") return VisualExitKind::FilmBurn;
    if (id == "eclipse") return VisualExitKind::Eclipse;
    if (id == "ink_bleed") return VisualExitKind::InkBleed;
    if (id == "paper_tear") return VisualExitKind::PaperTear;
    if (id == "neon_tube") return VisualExitKind::NeonTube;
    if (id == "water_mist") return VisualExitKind::WaterMist;
    if (id == "stardust") return VisualExitKind::Stardust;
    if (id == "bell_echo") return VisualExitKind::BellEcho;
    if (id == "feather_burst") return VisualExitKind::FeatherBurst;
    if (id == "petal_burst") return VisualExitKind::PetalBurst;
    if (id == "butterfly_flight") return VisualExitKind::ButterflyFlight;
    if (id == "dandelion_drift") return VisualExitKind::DandelionDrift;
    if (id == "bubble_pop") return VisualExitKind::BubblePop;
    if (id == "firefly_dance") return VisualExitKind::FireflyDance;
    if (id == "paper_crane") return VisualExitKind::PaperCrane;
    if (id == "gold_leaf") return VisualExitKind::GoldLeaf;
    if (id == "light_threads") return VisualExitKind::LightThreads;
    if (id == "komorebi") return VisualExitKind::Komorebi;
    if (id == "train_windows") return VisualExitKind::TrainWindows;
    if (id == "moonbeam") return VisualExitKind::Moonbeam;
    if (id == "senko_hanabi") return VisualExitKind::SenkoHanabi;
    if (id == "sumi_flow") return VisualExitKind::SumiFlow;
    if (id == "glass_chime") return VisualExitKind::GlassChime;
    if (id == "chime_sway") return VisualExitKind::ChimeSway;
    if (id == "tidal_wave") return VisualExitKind::TidalWave;
    if (id == "string_pluck") return VisualExitKind::StringPluck;
    if (id == "split_flap") return VisualExitKind::SplitFlap;
    if (id == "tape_warp") return VisualExitKind::TapeWarp;
    if (id == "iridescent_dust") return VisualExitKind::IridescentDust;
    return VisualExitKind::None;
}

// 两端都计算“已经消散的比例”。入场按相反方向经过同一组采样位置，首字开唱即完整。
float VisualExit::entryProgress(int timeMs, int displayStartMs) const {
    if (kind == VisualExitKind::None || durationMs <= 0) return 0.f;
    const auto end = std::min<std::int64_t>(singingBoundaryMs, std::int64_t(displayStartMs) + durationMs);
    if (end <= displayStartMs || timeMs >= end) return 0.f;
    if (timeMs <= displayStartMs) return 1.f;
    return float(end - timeMs) / float(end - displayStartMs);
}

float VisualExit::exitProgress(int timeMs, int displayEndMs) const {
    if (kind == VisualExitKind::None || durationMs <= 0) return 0.f;
    const int start = std::max(singingBoundaryMs, displayEndMs - durationMs);
    if (timeMs <= start) return 0.f;
    return unit(float(timeMs - start) / float(std::max(1, displayEndMs - start)));
}

void VisualExit::composite(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                           float progress, bool vertical, bool reverse, float gridBudgetArea,
                           std::span<const SkRect> cells, std::span<const BurstSeed> seeds) const {
    const float em = std::max(4.f, fontPx);
    switch (kind) {
    case VisualExitKind::IaiSlash:
    case VisualExitKind::SwallowReturn:
    case VisualExitKind::TwinBlades:
    case VisualExitKind::CrescentSlash:
    case VisualExitKind::SwordRain:
    case VisualExitKind::RiftSlash:
    case VisualExitKind::InkSlash:
    case VisualExitKind::LightningCut:
    case VisualExitKind::PiercingArrow:
    case VisualExitKind::BladeStorm:
    case VisualExitKind::SnowMoonFlower:
        drawSwordMotion(canvas, source, ink, progress, em, vertical, reverse, cells);
        break;
    case VisualExitKind::ButterflyFlight:
    case VisualExitKind::DandelionDrift:
    case VisualExitKind::BubblePop:
    case VisualExitKind::FireflyDance:
    case VisualExitKind::PaperCrane:
    case VisualExitKind::GoldLeaf:
    case VisualExitKind::LightThreads:
    case VisualExitKind::GlassChime:
        drawGlyphMorph(canvas, source, ink, progress, em, vertical, seeds);
        break;
    case VisualExitKind::FeatherBurst:
    case VisualExitKind::PetalBurst:
        drawGlyphBurst(canvas, source, ink, progress, em, vertical, seeds);
        break;
    case VisualExitKind::SenkoHanabi:
        drawSparklers(canvas, source, ink, progress, em, seeds);
        break;
    case VisualExitKind::ChimeSway:
    case VisualExitKind::TidalWave:
    case VisualExitKind::StringPluck:
    case VisualExitKind::SplitFlap:
        drawKineticCells(canvas, source, ink, progress, em, reverse, cells);
        break;
    case VisualExitKind::BellEcho: drawBellEcho(canvas, source, ink, progress, em, vertical); break;
    case VisualExitKind::WaterMist:
    case VisualExitKind::Stardust:
    case VisualExitKind::IridescentDust:
        drawMistTransition(canvas, source, ink, progress, em, vertical, reverse);
        break;
    case VisualExitKind::Wind:
    case VisualExitKind::Digital:
        drawBlocks(canvas, source, ink, progress, em, kind == VisualExitKind::Wind,
                   sweepAxis(canvas, *this, vertical, reverse), gridBudgetArea);
        break;
    case VisualExitKind::Crystal: drawCrystal(canvas, source, ink, progress, em, gridBudgetArea); break;
    case VisualExitKind::Crt: drawCrt(canvas, source, ink, progress, em); break;
    case VisualExitKind::DimensionSlash: drawSlashes(canvas, source, ink, progress, em, vertical); break;
    case VisualExitKind::BlackHole: drawBlackHole(canvas, source, ink, progress, em); break;
    case VisualExitKind::SpaceFold: drawSpaceFold(canvas, source, ink, progress, em, vertical, reverse); break;
    case VisualExitKind::WaterRefraction:
    case VisualExitKind::MirrorFlip:
        drawOptical(canvas, source, ink, progress, em, vertical, reverse);
        break;
    case VisualExitKind::LensFocus:
    case VisualExitKind::LongExposure:
    case VisualExitKind::Backlight:
    case VisualExitKind::PrismDispersion:
    case VisualExitKind::FilmBurn:
    case VisualExitKind::Eclipse:
    case VisualExitKind::Komorebi:
    case VisualExitKind::TrainWindows:
    case VisualExitKind::Moonbeam:
    case VisualExitKind::SumiFlow:
    case VisualExitKind::TapeWarp:
        drawLight(canvas, source, ink, progress, em, vertical, reverse);
        break;
    case VisualExitKind::InkBleed:
    case VisualExitKind::PaperTear:
        drawPaper(canvas, source, ink, progress, em, vertical, reverse);
        break;
    case VisualExitKind::NeonTube:
        drawNeon(canvas, source, ink, progress, em, vertical, reverse, cells);
        break;
    case VisualExitKind::Decode:
    case VisualExitKind::Pixelate:
        drawReconstruction(canvas, source, ink, progress, em, vertical, reverse, cells);
        break;
    case VisualExitKind::Glitch:
    case VisualExitKind::Vhs:
    case VisualExitKind::Hologram:
        drawSignal(canvas, source, ink, progress, em);
        break;
    case VisualExitKind::Burn: drawBurn(canvas, source, ink, progress, em, sweepAxis(canvas, *this, vertical, reverse)); break;
    case VisualExitKind::Scramble: // 替换字形后走正文绘制，不对整行截图做处理。
    case VisualExitKind::None: break;
    }
}
} // namespace subtitle::skia
