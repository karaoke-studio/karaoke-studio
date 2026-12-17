#include "visual_exit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// 5×7 点阵十六进制字符。只构造一次，绘制时不依赖系统字体或随机数状态。
const SkPath& codeGlyph(unsigned index) {
    static const auto glyphs = [] {
        constexpr unsigned char rows[][7] = {
            {14,17,19,21,25,17,14}, {4,12,4,4,4,4,14}, {14,17,1,2,4,8,31}, {30,1,1,14,1,1,30},
            {2,6,10,18,31,2,2}, {31,16,16,30,1,1,30}, {14,16,16,30,17,17,14}, {31,1,2,4,8,8,8},
            {14,17,17,14,17,17,14}, {14,17,17,15,1,1,14}, {14,17,17,31,17,17,17}, {30,17,17,30,17,17,30},
            {15,16,16,16,16,16,15}, {30,17,17,17,17,17,30}, {31,16,16,30,16,16,31}, {31,16,16,30,16,16,16},
        };
        std::array<SkPath, std::size(rows)> paths;
        for (unsigned i = 0; i < paths.size(); ++i) {
            SkPathBuilder builder;
            for (int y = 0; y < 7; ++y)
                for (int x = 0; x < 5; ++x)
                    if (rows[i][y] & (16 >> x))
                        builder.addRect(SkRect::MakeXYWH(x - 2.5f, y - 3.5f, .96f, .96f));
            paths[i] = builder.detach();
        }
        return paths;
    }();
    return glyphs[index % glyphs.size()];
}

void drawDecode(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
                bool vertical, bool reverse, std::span<const SkRect> cells) {
    if (p >= .96f) return;
    // 先让全行乱码跳动，再沿实际字位逐个锁定。已锁定部分直接取回原行及注音。
    const float phase = std::clamp((.78f - p) / .74f, 0.f, 1.f);
    const auto fixed = std::min(cells.size(), std::size_t(phase * cells.size() + .5f));
    if (fixed == cells.size()) {
        canvas.drawImage(&source, 0.f, 0.f);
        return;
    }
    if (fixed > 0) {
        const auto& last = cells[fixed - 1];
        const auto& next = cells[fixed];
        auto clip = SkRect::MakeWH(source.width(), source.height());
        if (vertical) clip.fBottom = ink.top() + .5f * (last.bottom() + next.top());
        else if (reverse) clip.fLeft = ink.left() + .5f * (last.left() + next.right());
        else clip.fRight = ink.left() + .5f * (last.right() + next.left());
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.clipRect(clip);
        canvas.drawImage(&source, 0.f, 0.f);
    }
    const unsigned tick = unsigned(p * 25.f);
    SkPaint paint;
    paint.setAntiAlias(true);
    for (auto i = fixed; i < cells.size(); ++i) {
        const auto box = cells[i].makeOffset(ink.left(), ink.top());
        if (canvas.quickReject(box)) continue;
        const float scale = std::min({box.width() / 5.f, box.height() / 7.f, em * .108f});
        const unsigned seed = unsigned(i) * 37u + tick * (5u + 2u * (unsigned(i) % 5u));
        const auto& glyph = codeGlyph(seed ^ (seed >> 4));
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.translate(box.centerX(), box.centerY());
        canvas.scale(scale, scale);
        paint.setColor(0xCF063844);
        paint.setStyle(SkPaint::kStrokeAndFill_Style);
        paint.setStrokeWidth(.36f);
        canvas.drawPath(glyph, paint);
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor(i == fixed ? 0xFFFFFFFF : (seed % 3u ? 0xFF54FFBC : 0xFF51DDFF));
        canvas.drawPath(glyph, paint);
    }
}

// 以整行中心为网格原点，逐档加倍像素尺寸。多点采样避免细笔画恰好落在采样间隙。
const sk_sp<SkRuntimeEffect>& pixelProgram() {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        uniform float2 center;
        uniform float tile;
        half4 main(float2 pos) {
            float2 q = center + floor((pos - center) / tile + 0.5) * tile;
            half4 color = half4(0);
            for (int y = -1; y <= 1; ++y)
                for (int x = -1; x <= 1; ++x)
                    color += content.eval(q + float2(x, y) * (tile / 3.0));
            color /= 9.0;
            return color / max(0.42, color.a);
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}

// 每一列先将原笔画纵向压入对应的柱高，再填满柱身。柱高仅依赖列号和动画相位。
const sk_sp<SkRuntimeEffect>& spectrumProgram() {
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader content;
        uniform float2 origin;
        uniform float2 size;
        uniform float pitch;
        uniform float progress;
        uniform float vertical;
        half4 main(float2 pos) {
            float2 local = pos - origin;
            if (vertical > 0.5) local = float2(local.y, size.y - local.x);
            float col = floor(local.x / pitch);
            float offset = local.x - (col + 0.5) * pitch;
            float wave = 0.50 + 0.24 * sin(2.47 * col + 32.0 * progress)
                              + 0.16 * sin(0.54 * col - 23.0 * progress)
                              + 0.10 * cos(1.25 * col + 53.0 * progress);
            float morph = smoothstep(0.0, 0.58, progress * (1.0 + 0.17 * sin(1.71 * col)));
            float level = (0.17 + 0.79 * wave) * (1.0 - smoothstep(0.78, 1.0, progress));
            float height = size.y * mix(1.0, level, morph);
            float up = size.y - local.y;
            float2 q = float2(local.x - offset * morph, size.y - up * size.y / max(height, 0.5));
            if (vertical > 0.5) q = float2(size.y - q.y, q.x);
            half4 src = content.eval(origin + q);
            float gap = smoothstep(-0.5, 0.5, 0.39 * pitch - abs(offset));
            float edge = min(min(local.x, size.x - local.x), min(up, height - up));
            float cover = smoothstep(-0.5, 0.5, edge);
            float levelY = clamp(up / size.y, 0.0, 1.0);
            half3 tint = mix(half3(0.22, 0.40, 1.0), half3(0.12, 1.0, 0.82), half(min(1.0, levelY * 1.8)));
            tint = mix(tint, half3(0.94, 1.0, 0.46), half(smoothstep(0.56, 0.95, levelY)));
            float tip = 1.0 - smoothstep(0.0, max(1.5, 0.38 * pitch), height - up);
            half4 bar = half4(mix(tint, half3(1.0), half(tip)), 1.0) * half(cover);
            return mix(src, bar, half(smoothstep(0.10, 0.99, morph))) * half(mix(1.0, gap, morph));
        }
    )"));
    if (!program.effect) throw std::runtime_error(program.errorText.c_str());
    return program.effect;
}
} // namespace

void VisualExit::drawReconstruction(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                                    float p, float em, bool vertical, bool reverse,
                                    std::span<const SkRect> cells) const {
    if (kind == VisualExitKind::Decode) {
        drawDecode(canvas, source, ink, p, em, vertical, reverse, cells);
        return;
    }
    const bool pixels = kind == VisualExitKind::Pixelate;
    float tile = 1.f;
    if (pixels) {
        const float limit = std::max(4.f, std::min(em * .84f, std::max(ink.width(), ink.height())));
        const float levels = std::ceil(std::log2(limit));
        tile = std::min(limit, std::exp2(std::floor(std::min(1.f, p / .83f) * levels + .5f)));
        if (tile <= 1.f) {
            canvas.drawImage(&source, 0.f, 0.f);
            return;
        }
    }
    SkRuntimeShaderBuilder shader(pixels ? pixelProgram() : spectrumProgram());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    if (pixels) {
        shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
        shader.uniform("tile") = tile;
    } else {
        const float length = vertical ? ink.height() : ink.width();
        const float columns = std::clamp(std::round(length / std::max(3.f, em * .105f)), 3.f, 256.f);
        shader.uniform("origin") = SkV2{ink.left(), ink.top()};
        shader.uniform("size") = SkV2{length, vertical ? ink.width() : ink.height()};
        shader.uniform("pitch") = length / columns;
        shader.uniform("progress") = p;
        shader.uniform("vertical") = vertical ? 1.f : 0.f;
    }
    SkPaint paint;
    paint.setShader(shader.makeShader());
    if (pixels) paint.setAlphaf(std::clamp((1.f - p) / .15f, 0.f, 1.f));
    canvas.drawRect(SkRect::MakeWH(source.width(), source.height()).makeOutset(tile, tile), paint);
}
} // namespace subtitle::skia
