// Placeholder for the retired Direct2D sidecar (krok_subtitle_renderer.exe).
//
// Updaters installed before the retirement reject a full package that lacks
// this file, so Windows packages keep shipping a file under the old name. No
// current code starts it; it exits at once with a nonzero code.
#include <cstdio>

int main() {
    std::fputs("krok_subtitle_renderer.exe is a placeholder: the Direct2D renderer was retired, "
               "subtitles are rendered by krok_skia_subtitle_renderer.exe.\n",
               stderr);
    return 1;
}
