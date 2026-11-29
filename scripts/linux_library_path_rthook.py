"""PyInstaller runtime hook (Linux): restore host LD_LIBRARY_PATH after startup.

PyInstaller's Linux bootloader prepends ``sys._MEIPASS`` (``_internal``) to
``LD_LIBRARY_PATH`` and saves any pre-existing value in ``LD_LIBRARY_PATH_ORIG``.
Because glibc's dynamic linker has already initialized process-wide library
search paths before Python starts, keeping ``_MEIPASS`` in ``LD_LIBRARY_PATH``
is unnecessary for the main process and poisons external host binaries
(``ffprobe``, ``ffmpeg``, ``xdg-open``, browsers, etc.) as well as
``ctypes.util.find_library`` with older bundled shared libraries.

Restoring ``LD_LIBRARY_PATH`` here protects direct ``subprocess`` calls,
third-party libraries such as ``yt_dlp``, the embedded ``strange_uta_game``
submodule, and Qt C++ helpers such as ``QDesktopServices.openUrl``.
"""

import os
import sys

if sys.platform.startswith("linux") and (
    getattr(sys, "frozen", False)
    or getattr(sys, "_MEIPASS", None)
    or "LD_LIBRARY_PATH_ORIG" in os.environ
):
    if "LD_LIBRARY_PATH_ORIG" in os.environ:
        _orig = os.environ.pop("LD_LIBRARY_PATH_ORIG")
        if _orig:
            os.environ["LD_LIBRARY_PATH"] = _orig
        else:
            os.environ.pop("LD_LIBRARY_PATH", None)
    elif "LD_LIBRARY_PATH" in os.environ:
        _blocked = set()
        _meipass = getattr(sys, "_MEIPASS", None)
        if _meipass:
            _blocked.add(os.path.normpath(_meipass))
            _blocked.add(os.path.realpath(_meipass))
        if getattr(sys, "frozen", False):
            _internal = os.path.join(os.path.dirname(os.path.realpath(sys.executable)), "_internal")
            _blocked.add(os.path.normpath(_internal))
            _blocked.add(os.path.realpath(_internal))
        _kept = [
            _entry
            for _entry in os.environ["LD_LIBRARY_PATH"].split(os.pathsep)
            if _entry
            and os.path.normpath(_entry) not in _blocked
            and os.path.realpath(_entry) not in _blocked
        ]
        if _kept:
            os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(_kept)
        else:
            os.environ.pop("LD_LIBRARY_PATH", None)
