#include <stdint.h>

typedef int VAStatus;
typedef void *VADisplay;
typedef uint32_t VABufferID;

extern VAStatus vaMapBuffer(VADisplay display, VABufferID buffer, void **data);

/* Qt 6.11 FFmpeg uses the newer vaMapBuffer2 API while its bundled VA stub
 * only exposes vaMapBuffer. The old API has the same default read/write
 * behavior; the flags argument is intentionally ignored for compatibility. */
VAStatus vaMapBuffer2(VADisplay display, VABufferID buffer, void **data,
                      uint32_t flags)
{
    (void)flags;
    return vaMapBuffer(display, buffer, data);
}
