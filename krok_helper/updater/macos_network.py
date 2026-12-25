"""System network state on macOS, read without inspecting addresses or routes.

A TUN or VPN adapter keeps the same local address across a Wi-Fi switch, so the
outbound address cannot reveal one. The system announces every change instead.
"""

from __future__ import annotations

import ctypes
import sys

# kNotifySCNetworkChange in <notify_keys.h>.
_CHANGE_NOTIFICATION = b"com.apple.system.config.network_change"
_PRIMARY_NETWORK_KEY = b"State:/Network/Global/IPv4"
_CF_STRING_ENCODING_UTF8 = 0x08000100
_FRAMEWORKS = "/System/Library/Frameworks"


class NetworkMonitor:
    def __init__(self) -> None:
        self._notify = ctypes.CDLL(None)
        self._cf = ctypes.CDLL(f"{_FRAMEWORKS}/CoreFoundation.framework/CoreFoundation")
        self._sc = ctypes.CDLL(f"{_FRAMEWORKS}/SystemConfiguration.framework/SystemConfiguration")
        self._notify.notify_register_check.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        self._notify.notify_check.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        self._notify.notify_cancel.argtypes = [ctypes.c_int]
        self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]
        self._sc.SCDynamicStoreCopyValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._sc.SCDynamicStoreCopyValue.restype = ctypes.c_void_p

        self._token = ctypes.c_int()
        status = self._notify.notify_register_check(_CHANGE_NOTIFICATION, ctypes.byref(self._token))
        if status:
            raise OSError(f"notify_register_check failed: {status}")
        self.changed()  # The first check always reports a change.

    def changed(self) -> bool:
        """Whether the system announced a network change since the last call."""
        flag = ctypes.c_int()
        return self._notify.notify_check(self._token, ctypes.byref(flag)) == 0 and bool(flag.value)

    def online(self) -> bool:
        """Whether a physical network is up. TUN adapters do not count."""
        key = self._cf.CFStringCreateWithCString(None, _PRIMARY_NETWORK_KEY, _CF_STRING_ENCODING_UTF8)
        value = self._sc.SCDynamicStoreCopyValue(None, key)
        self._cf.CFRelease(key)
        if value:
            self._cf.CFRelease(value)
        return bool(value)

    def close(self) -> None:
        self._notify.notify_cancel(self._token)


def open_network_monitor() -> NetworkMonitor | None:
    """Return ``None`` where the system cannot report network changes."""
    if sys.platform != "darwin":
        return None
    try:
        return NetworkMonitor()
    except (OSError, AttributeError):
        return None
