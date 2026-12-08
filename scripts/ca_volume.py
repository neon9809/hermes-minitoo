#!/usr/bin/env python3
"""ca_volume.py — read/set the per-device output volume of a CoreAudio device with plain ctypes
(no pyobjc, no dependencies). Used by minitoo_status.py so the speaker's own volume stays at the
configured level: macOS remembers a volume per output device and pushes it to the speaker over
AVRCP absolute volume whenever the A2DP stream opens, which silently overrides the Divoom
protocol's `BD 34` volume write.

  python ca_volume.py                      # list output devices + volume
  python ca_volume.py Divoom 0.2           # set volume (0..1) on every output device whose name contains "Divoom"
"""
from __future__ import annotations

import ctypes
import sys

_ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
_cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

_SEL_DEVICES = "dev#"
_SEL_NAME = "lnam"
_SEL_VOLUME = "volm"
_SCOPE_GLOBAL = "glob"
_SCOPE_OUTPUT = "outp"
_UTF8 = 0x08000100


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


class _Addr(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _check(status: int, what: str) -> None:
    if status != 0:
        raise OSError(f"CoreAudio {what} failed: OSStatus {status}")


def _size(obj: int, addr: _Addr) -> int:
    size = ctypes.c_uint32(0)
    _check(_ca.AudioObjectGetPropertyDataSize(ctypes.c_uint32(obj), ctypes.byref(addr), 0, None, ctypes.byref(size)), "size")
    return size.value


def output_devices() -> list[tuple[int, str]]:
    """All CoreAudio devices that expose an output volume (i.e. are playable)."""
    addr = _Addr(_fourcc(_SEL_DEVICES), _fourcc(_SCOPE_GLOBAL), 0)
    n = _size(1, addr) // 4  # kAudioObjectSystemObject = 1
    ids = (ctypes.c_uint32 * n)()
    size = ctypes.c_uint32(4 * n)
    _check(_ca.AudioObjectGetPropertyData(ctypes.c_uint32(1), ctypes.byref(addr), 0, None, ctypes.byref(size), ids), "device list")
    out: list[tuple[int, str]] = []
    for did in ids:
        ref = ctypes.c_void_p()
        size = ctypes.c_uint32(ctypes.sizeof(ref))
        naddr = _Addr(_fourcc(_SEL_NAME), _fourcc(_SCOPE_GLOBAL), 0)
        _check(_ca.AudioObjectGetPropertyData(ctypes.c_uint32(did), ctypes.byref(naddr), 0, None, ctypes.byref(size), ctypes.byref(ref)), "name")
        buf = ctypes.create_string_buffer(512)
        _cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        _cf.CFStringGetCString(ref, buf, 512, _UTF8)
        name = buf.value.decode("utf-8", "replace")
        if _supports_volume(did):
            out.append((int(did), name))
    return out


def _supports_volume(dev: int) -> bool:
    for elem in (0, 1, 2):
        addr = _Addr(_fourcc(_SEL_VOLUME), _fourcc(_SCOPE_OUTPUT), elem)
        if _ca.AudioObjectHasProperty(ctypes.c_uint32(dev), ctypes.byref(addr)) == 1:
            return True
    return False


def get_volume(dev: int) -> float | None:
    """Master (or first channel) output volume, 0..1; None when unsupported."""
    for elem in (0, 1, 2):
        addr = _Addr(_fourcc(_SEL_VOLUME), _fourcc(_SCOPE_OUTPUT), elem)
        if _ca.AudioObjectHasProperty(ctypes.c_uint32(dev), ctypes.byref(addr)) != 1:
            continue
        val = ctypes.c_float(0.0)
        size = ctypes.c_uint32(4)
        if _ca.AudioObjectGetPropertyData(ctypes.c_uint32(dev), ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(val)) == 0:
            return val.value
    return None


def set_volume(dev: int, level: float) -> bool:
    """Set master + both stereo channels to `level` (0..1). Returns True if any write landed."""
    level = max(0.0, min(1.0, float(level)))
    ok = False
    for elem in (0, 1, 2):
        addr = _Addr(_fourcc(_SEL_VOLUME), _fourcc(_SCOPE_OUTPUT), elem)
        if _ca.AudioObjectHasProperty(ctypes.c_uint32(dev), ctypes.byref(addr)) != 1:
            continue
        val = ctypes.c_float(level)
        size = ctypes.c_uint32(4)
        if _ca.AudioObjectSetPropertyData(ctypes.c_uint32(dev), ctypes.byref(addr), 0, None, size, ctypes.byref(val)) == 0:
            ok = True
    return ok


def set_volume_by_name(substr: str, level: float) -> list[str]:
    done = []
    for dev, name in output_devices():
        if substr.lower() in name.lower() and set_volume(dev, level):
            done.append(name)
    return done


def main() -> None:
    if len(sys.argv) >= 3:
        names = set_volume_by_name(sys.argv[1], float(sys.argv[2]))
        print(f"volume -> {float(sys.argv[2]):.2f} on {names or 'NO MATCHING DEVICE'}")
    for dev, name in output_devices():
        v = get_volume(dev)
        print(f"{dev:>4}  {name!r:<40} volume={v if v is None else round(v, 3)}")


if __name__ == "__main__":
    main()
