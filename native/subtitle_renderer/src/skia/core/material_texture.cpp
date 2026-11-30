#include "material_texture.h"

#include "include/codec/SkCodec.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkData.h"
#include "include/core/SkImage.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkSamplingOptions.h"
#include "include/core/SkTileMode.h"
#include <stdexcept>

namespace subtitle::skia {
namespace {
#include "flowing_ice_png.inc"

const sk_sp<SkImage>& iceImage() {
    static const auto image = [] {
        auto codec = SkCodec::MakeFromData(SkData::MakeWithoutCopy(kFlowingIcePng, sizeof(kFlowingIcePng) - 1));
        if (!codec) throw std::runtime_error("冰透流光纹理无法解码");
        SkBitmap pixels;
        const auto info = SkImageInfo::Make(codec->dimensions(), kRGBA_8888_SkColorType, kPremul_SkAlphaType);
        if (!pixels.tryAllocPixels(info) || codec->getPixels(info, pixels.getPixels(), pixels.rowBytes()) != SkCodec::kSuccess)
            throw std::runtime_error("冰透流光纹理读取失败");
        pixels.setImmutable();
        auto result = SkImages::RasterFromBitmap(pixels);
        if (!result) throw std::runtime_error("冰透流光纹理初始化失败");
        return result;
    }();
    return image;
}
}

sk_sp<SkShader> flowingIceTextureShader() {
    const auto& image = iceImage();
    const auto matrix = SkMatrix::Scale(1.f / image->width(), 1.f / image->height());
    return image->makeRawShader(SkTileMode::kRepeat, SkTileMode::kRepeat,
                               SkSamplingOptions(SkFilterMode::kLinear), &matrix);
}
}
