#pragma once

#include <cstdint>
#include <stdexcept>
#include <string>

namespace krok::subtitle::native {

struct BackendCaps {
    std::string backend;
    std::string adapterName;
    std::string driver;
    std::string featureLevel;
    std::uint32_t adapterVendorId = 0;
    std::uint32_t adapterDeviceId = 0;
    std::uint64_t dedicatedVideoMemory = 0;
    bool hardware = false;
    bool warp = false;
    bool supportsTransparentSurface = false;
    bool supportsStagingReadback = false;
    bool supportsGlyphs = false;
    bool supportsNativePreview = false;
    // Optional until the versioned P04 handshake. Do not overload D3D featureLevel or WARP.
    std::string api;
    std::string executionTarget;
};
class BackendError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

}  // namespace krok::subtitle::native
