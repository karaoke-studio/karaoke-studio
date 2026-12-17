#include "visual_exit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPathUtils.h"
#include "include/core/SkShader.h"
#include "include/effects/SkRuntimeEffect.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
// 5×7 点阵十六进制字符及其深色底衬。只构造一次，绘制时不依赖系统字体或随机数状态。
struct CodeGlyph {
    SkPath fill;
    SkPath halo; // 字面坐标下预先描边，缩放后与逐字描边同宽，可并入同一条路径
};

const CodeGlyph& codeGlyph(unsigned index) {
    static const auto glyphs = [] {
        constexpr unsigned char rows[][7] = {
            {14,17,19,21,25,17,14}, {4,12,4,4,4,4,14}, {14,17,1,2,4,8,31}, {30,1,1,14,1,1,30},
            {2,6,10,18,31,2,2}, {31,16,16,30,1,1,30}, {14,16,16,30,17,17,14}, {31,1,2,4,8,8,8},
            {14,17,17,14,17,17,14}, {14,17,17,15,1,1,14}, {14,17,17,31,17,17,17}, {30,17,17,30,17,17,30},
            {15,16,16,16,16,16,15}, {30,17,17,17,17,17,30}, {31,16,16,30,16,16,31}, {31,16,16,30,16,16,16},
        };
        SkPaint outline;
        outline.setStyle(SkPaint::kStrokeAndFill_Style);
        outline.setStrokeWidth(.36f);
        std::array<CodeGlyph, std::size(rows)> result;
        for (unsigned i = 0; i < result.size(); ++i) {
            SkPathBuilder builder;
            for (int y = 0; y < 7; ++y)
                for (int x = 0; x < 5; ++x)
                    if (rows[i][y] & (16 >> x))
                        builder.addRect(SkRect::MakeXYWH(x - 2.5f, y - 3.5f, .96f, .96f));
            result[i].fill = builder.detach();
            result[i].halo = skpathutils::FillPathWithPaint(result[i].fill, outline);
        }
        return result;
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
    // 乱码按颜色并成整行路径：底衬一次、当前锁定位白字一次、两种荧光色各一次，
    // 绘制调用数不随字数增长。
    const unsigned tick = unsigned(p * 25.f);
    SkPathBuilder halo, cursor, green, cyan;
    for (auto i = fixed; i < cells.size(); ++i) {
        const auto box = cells[i].makeOffset(ink.left(), ink.top());
        if (canvas.quickReject(box)) continue;
        const float scale = std::min({box.width() / 5.f, box.height() / 7.f, em * .108f});
        const unsigned seed = unsigned(i) * 37u + tick * (5u + 2u * (unsigned(i) % 5u));
        const auto& glyph = codeGlyph(seed ^ (seed >> 4));
        const auto place = SkMatrix::Translate(box.centerX(), box.centerY()).preScale(scale, scale);
        halo.addPath(glyph.halo, place);
        (i == fixed ? cursor : seed % 3u ? green : cyan).addPath(glyph.fill, place);
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    const std::pair<SkPathBuilder*, SkColor> layers[] = {
        {&halo, 0xCF063844}, {&cursor, 0xFFFFFFFF}, {&green, 0xFF54FFBC}, {&cyan, 0xFF51DDFF}};
    for (const auto& [path, color] : layers) {
        if (path->isEmpty()) continue;
        paint.setColor(color);
        canvas.drawPath(path->detach(), paint);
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
} // namespace

void VisualExit::drawReconstruction(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                                    float p, float em, bool vertical, bool reverse,
                                    std::span<const SkRect> cells) const {
    if (kind == VisualExitKind::Decode) {
        drawDecode(canvas, source, ink, p, em, vertical, reverse, cells);
        return;
    }
    const float limit = std::max(4.f, std::min(em * .84f, std::max(ink.width(), ink.height())));
    const float levels = std::ceil(std::log2(limit));
    const float tile = std::min(limit, std::exp2(std::floor(std::min(1.f, p / .83f) * levels + .5f)));
    if (tile <= 1.f) {
        canvas.drawImage(&source, 0.f, 0.f);
        return;
    }
    SkRuntimeShaderBuilder shader(pixelProgram());
    shader.child("content") = source.makeShader(SkTileMode::kDecal, SkTileMode::kDecal,
                                                SkSamplingOptions(SkFilterMode::kLinear));
    shader.uniform("center") = SkV2{ink.centerX(), ink.centerY()};
    shader.uniform("tile") = tile;
    SkPaint paint;
    paint.setShader(shader.makeShader());
    paint.setAlphaf(std::clamp((1.f - p) / .15f, 0.f, 1.f));
    canvas.drawRect(SkRect::MakeWH(source.width(), source.height()).makeOutset(tile, tile), paint);
}
} // namespace subtitle::skia
