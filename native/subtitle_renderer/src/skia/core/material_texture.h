#pragma once

#include "include/core/SkRefCnt.h"
#include "include/core/SkShader.h"

namespace subtitle::skia {
// Immutable CPU image shared by Raster/GPU; sampling is data, without color conversion.
sk_sp<SkShader> flowingIceTextureShader();
}
