"""Read a GIF timeline without expanding the images to full-size pixels."""
from pathlib import Path
import mmap


def _skip_gif_sub_blocks(data: mmap.mmap, offset: int) -> int:
    length = len(data)
    while offset < length:
        size = data[offset]
        offset += 1
        if size == 0:
            return offset
        offset += size
    return offset


def gif_frame_delays_ms(path: str) -> list[int]:
    """Raw GIF89a delays from the control extension before each image descriptor."""
    # Long wallpaper GIFs can exceed the frame cache many times over. Skip
    # compressed blocks in place rather than loading a copy per preview.
    try:
        with Path(path).open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _delays(data)
    except (OSError, ValueError):
        return []


def _delays(data: mmap.mmap) -> list[int]:
    delays: list[int] = []
    if len(data) < 13 or data[:3] != b"GIF":
        return delays
    flags = data[10]
    offset = 13
    if flags & 0x80:
        offset += 3 << ((flags & 0x07) + 1)
    pending_delay: int | None = None
    length = len(data)
    while offset < length:
        block = data[offset]
        if block == 0x3B:  # trailer
            break
        if block == 0x21:  # extension introducer
            if offset + 2 > length:
                break
            label = data[offset + 1]
            offset += 2
            if (
                label == 0xF9
                and offset < length
                and data[offset] >= 4
                and offset + 5 <= length
            ):
                pending_delay = ((data[offset + 3] << 8) | data[offset + 2]) * 10
            offset = _skip_gif_sub_blocks(data, offset)
            continue
        if block == 0x2C:  # image descriptor
            delays.append(pending_delay or 0)
            pending_delay = None
            if offset + 10 > length:
                break
            local_flags = data[offset + 9]
            offset += 10
            if local_flags & 0x80:
                offset += 3 << ((local_flags & 0x07) + 1)
            if offset < length:
                offset += 1  # LZW minimum code size
                offset = _skip_gif_sub_blocks(data, offset)
            continue
        break
    return delays
