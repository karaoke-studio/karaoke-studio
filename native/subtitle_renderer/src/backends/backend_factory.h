#pragma once
#include "backend_selection.h"
#include "render_backend.h"
#include <memory>
namespace krok::subtitle::native {
std::unique_ptr<RenderBackend> makeBackend(const SkiaOptions& options);
}
