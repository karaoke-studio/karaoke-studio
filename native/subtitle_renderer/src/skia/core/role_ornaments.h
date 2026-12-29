#pragma once

class SkCanvas;
class SkPath;

namespace subtitle::skia {
struct CharacterTransformState;
struct RoleEffect;

// Pass the unposed glyph and its current transform. The run image and drips
// sit behind the glyph outlines.
void drawRoleOrnaments(SkCanvas&, const RoleEffect&, const SkPath&, const CharacterTransformState&,
                       int index, int timeMs, int cellStartMs, int cellEndMs,
                       int displayStartMs, int displayEndMs);

void drawRoleDrop(SkCanvas&, const RoleEffect&, const SkPath&, const CharacterTransformState&,
                  int index, int timeMs, int cellStartMs, int cellEndMs, float edge, bool vertical);
}
