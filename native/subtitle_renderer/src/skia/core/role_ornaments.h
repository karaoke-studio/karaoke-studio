#pragma once

class SkCanvas;

namespace subtitle::skia {
struct CharacterTransformState;
struct RoleEffect;

void drawRoleOrnaments(SkCanvas&, const RoleEffect&, const CharacterTransformState&,
                       int index, int timeMs,
                       int displayStartMs, int displayEndMs);
}
