#!/usr/bin/env python3
"""minitoo.py — control a Divoom MiniToo (点音 MiniToo) speaker/display straight over Bluetooth,
without the Divoom app, account or cloud. Python 3.10+, bleak (BLE); Classic SPP on Linux only.

  Device:  Divoom MiniToo, Jieli (JL) SoC, firmware 2.4.x, BT 5.3 dual-mode.
           BLE name  "Divoom MiniToo-App"   classic name "Divoom MiniToo-Audio"  (same MAC)
  BLE:     service 49535343-fe7d-4ae5-8fa9-9fafd205e455 (ISSC Transparent UART)
           write   49535343-8841-43f4-a8d4-ecbe34729bb3   notify 49535343-1e4d-4bd9-ba61-23c647249616
           no pairing needed.
  SPP:     RFCOMM channel 1 (JL_SPP), Just Works pairing handled by bluetoothd. Reads work;
           JSON writes did NOT take effect over SPP in testing — prefer BLE.

  Framing  plain frame : 01 LEN_LO LEN_HI CMD ARGS.. CS_LO CS_HI 02
                         LEN(req)=2+1+len(ARGS)  LEN(rsp)=2+1+len(ARGS)+2  CS=Σ(LEN_LO,LEN_HI,CMD,ARGS)&0xFFFF
            BLE envelope: FE EF AA 55 | LEN LE16 | 01 | PKT LE32 | CMD | ARGS.. | CS LE16
                         LEN = 1+4+1+len(ARGS)+2   CS = Σ(all bytes after the 4-byte header)
            every envelope is ACKed: 01 09 00 04 33 55 PKT LE32 CS 02
            replies: 01 LEN 04 <echo_cmd> 55 <payload> CS 02  (JSON replies: echo 0x01, body starts with '{')

CLI
  python minitoo.py discover                      # find the speaker (BLE advertisement name starts with "Divoom")
  python minitoo.py info                          # harmless GETs + JSON GETs
  python minitoo.py listen [sec]                  # dump raw frames incl. unsolicited broadcasts
  python minitoo.py brightness <0-100>            # JSON path, verified by reading 0x31
  python minitoo.py screen on|off
  python minitoo.py notify <icon> <text>          # preset icon + <=128 bytes UTF-8, flashes 1-3 s, FIFO
  python minitoo.py json '{"Command":"WhiteNoise/Get"}'
  python minitoo.py raw <opcode_hex> [arg_hex...]  # e.g. raw 09   /   raw bd 2f 01
  python minitoo.py animate --speed 150 a.png b.png c.png   # 160x128 JPEG frames over opcode 0x8B
  python minitoo.py status | say '已发邮件' | event post_llm_call   # talk to the status daemon (minitoo_status.py)
  options: --mac AA:BB:CC:DD:EE:FF (or env MINITOO_MAC; macOS: the CoreBluetooth UUID from
           `discover` / ~/.hermes/minitoo-status.json)  --spp  -v
"""
from __future__ import annotations

__version__ = "0.1.9"

import argparse
import asyncio
import glob
import io
import json as _json
import os
import socket
import struct
import sys
import time
import urllib.error
import uuid
from dataclasses import dataclass
from pathlib import Path

from bleak import BleakClient, BleakScanner

SVC = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
CHR_WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
CHR_NOTIFY = ["49535343-1e4d-4bd9-ba61-23c647249616", "49535343-aca3-481c-91ec-d85e28a60318"]
NAME_PREFIX = "divoom"  # BLE advertises "<Model>-App"; classic advertises "<Model>-Audio"
SCREEN_W, SCREEN_H = 160, 128  # MiniToo panel is 128x160 portrait, rendered landscape

# preset notification icons — Constant.NOTIFICATION enum in the Divoom Android app
ICONS = {
    "kakao": 0x00, "instagram": 0x01, "snapchat": 0x02, "facebook": 0x03, "twitter": 0x04,
    "whatsapp": 0x07, "skype": 0x09, "line": 0x0A, "wechat": 0x0B, "qq": 0x0C,
    "divoom": 0x0D, "viber": 0x0E, "messenger": 0x0F, "ok": 0x10, "vk": 0x11, "telegram": 0x12,
    "tiktok": 0x13, "discord": 0x14, "groupme": 0x15, "douyin": 0x16, "tamtam": 0x17,
}


def hx(b: bytes) -> str:
    return " ".join(f"{c:02x}" for c in b)


# ───────────────────────── frames ─────────────────────────
@dataclass
class Frame:
    opcode: int
    args: bytes
    raw: bytes
    t: float

    @property
    def echo(self) -> int | None:
        return self.args[0] if self.opcode == 0x04 and self.args else None

    @property
    def payload(self) -> bytes:
        return self.args[2:] if self.opcode == 0x04 and len(self.args) >= 2 and self.args[1] == 0x55 else b""

    @property
    def json(self) -> dict | None:
        p = self.payload
        if self.echo == 0x01 and p[:1] == b"{":
            try:
                return _json.loads(p.decode("utf-8", "replace"))
            except ValueError:
                return None
        return None

    @property
    def is_ack(self) -> bool:
        return self.echo == 0x33

    @property
    def is_keepalive(self) -> bool:
        return self.opcode == 0x04 and self.echo == 0xF7

    def describe(self) -> str:
        if self.is_ack:
            pkt = struct.unpack("<I", self.payload[:4])[0] if len(self.payload) >= 4 else "?"
            return f"ACK pkt={pkt}"
        j = self.json
        if j is not None:
            return "JSON " + _json.dumps(j, ensure_ascii=False, separators=(",", ":"))
        if self.opcode == 0x04:
            return f"reply {self.echo:#04x} payload={hx(self.payload)}"
        return f"opcode={self.opcode:#04x} args={hx(self.args)}"


class FrameParser:
    """Reassemble plain frames (01 LEN .. 02) from arbitrary notification chunks."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self.buf += data
        out: list[Frame] = []
        while True:
            i = self.buf.find(0x01)
            if i < 0:
                self.buf.clear()
                break
            if i:
                del self.buf[:i]
            if len(self.buf) < 4:
                break
            ln = self.buf[1] | (self.buf[2] << 8)
            total = 1 + 2 + ln + 1
            if len(self.buf) < total:
                break
            body = bytes(self.buf[3:3 + ln])
            if self.buf[total - 1] != 0x02:
                del self.buf[0]  # desync: rescan
                continue
            del self.buf[:total]
            if len(body) >= 3:
                cs = ((ln & 0xFF) + (ln >> 8) + sum(body[:-2])) & 0xFFFF
                ok = struct.pack("<H", cs) == body[-2:]
            else:
                ok = False
            args = body[:-2] if ok else body
            raw = bytes([0x01, ln & 0xFF, ln >> 8]) + body + b"\x02"
            out.append(Frame(body[0], args[1:], raw, time.time()))
        return out


def plain_frame(cmd: int, args: bytes = b"") -> bytes:
    ln = 2 + 1 + len(args)
    cs = (ln & 0xFF) + (ln >> 8) + cmd + sum(args)
    return bytes([0x01, ln & 0xFF, ln >> 8, cmd]) + args + struct.pack("<H", cs & 0xFFFF) + b"\x02"


# ───────────────────────── transports ─────────────────────────
class MiniToo:
    """BLE GATT transport. Same public API as MiniTooSPP."""

    def __init__(self, mac: str, verbose: bool = False) -> None:
        self.mac = mac.upper()
        self.client = BleakClient(self.mac, timeout=25.0)
        self.parser = FrameParser()
        self.rx: list[Frame] = []
        self.pkt = 1
        self.verbose = verbose
        self.mtu = 23

    def _on_notify(self, _: object, data: bytearray) -> None:
        for f in self.parser.feed(bytes(data)):
            self.rx.append(f)

    async def __aenter__(self) -> "MiniToo":
        t0 = time.time()
        await self.client.connect()
        try:  # bleak ≥0.22 BlueZ backend: real ATT MTU via AcquireWrite
            await self.client._backend._acquire_mtu()
        except Exception:  # noqa: BLE001
            pass
        self.mtu = max(23, int(self.client.mtu_size))
        for c in CHR_NOTIFY:
            try:
                await self.client.start_notify(c, self._on_notify)
            except Exception as e:  # noqa: BLE001
                print(f"warn: notify {c[:8]} failed: {e}", file=sys.stderr)
        if self.verbose:
            print(f"connected {self.mac} (BLE, mtu {self.mtu}) in {time.time()-t0:.1f}s", file=sys.stderr)
        return self

    async def __aexit__(self, *exc: object) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    async def _write(self, cmd: int, args: bytes, pkt: int) -> None:
        ln = 1 + 4 + 1 + len(args) + 2
        body = struct.pack("<H", ln) + b"\x01" + struct.pack("<I", pkt) + bytes([cmd]) + args
        wire = b"\xfe\xef\xaa\x55" + body + struct.pack("<H", sum(body) & 0xFFFF)
        if self.verbose:
            print(f"  -> {hx(wire[:40])}{' …' if len(wire) > 40 else ''}", file=sys.stderr)
        step = max(20, self.mtu - 3)
        for i in range(0, len(wire), step):
            await self.client.write_gatt_char(CHR_WRITE, wire[i:i + step], response=False)
            if i + step < len(wire):
                await asyncio.sleep(0.01)  # pace multi-piece envelopes

    async def send(self, opcode: int, args: bytes = b"", *, wait: float = 1.2) -> list[Frame]:
        """Send one command; wait for its ACK, then until 0.4 s of silence. Returns new frames."""
        n0 = len(self.rx)
        await self._write(opcode, args, self.pkt)
        self.pkt = (self.pkt + 1) & 0xFFFFFFFF
        deadline = time.time() + wait
        while time.time() < deadline and not any(f.is_ack for f in self.rx[n0:]):
            await asyncio.sleep(0.05)
        last = time.time()
        while time.time() - last < 0.4:
            await asyncio.sleep(0.1)
            if self.rx and self.rx[-1].t > last:
                last = self.rx[-1].t
        return self.rx[n0:]

    async def send_fast(self, opcode: int, args: bytes, *, timeout: float = 1.0) -> bool:
        """Fire one envelope and only wait for its ACK (used for chunked uploads)."""
        n0 = len(self.rx)
        await self._write(opcode, args, self.pkt)
        self.pkt = (self.pkt + 1) & 0xFFFFFFFF
        deadline = time.time() + timeout
        while time.time() < deadline:
            if any(f.is_ack for f in self.rx[n0:]):
                return True
            await asyncio.sleep(0.02)
        return False

    async def drain(self, seconds: float) -> list[Frame]:
        n0 = len(self.rx)
        await asyncio.sleep(seconds)
        return self.rx[n0:]

    # ---- helpers ----
    async def json(self, obj: dict | str, **kw) -> list[Frame]:
        body = obj if isinstance(obj, str) else _json.dumps(obj, separators=(",", ":"))
        return await self.send(0x01, body.encode("utf-8"), **kw)

    async def get(self, opcode: int, args: bytes = b"", **kw) -> list[Frame]:
        return await self.send(opcode, args, **kw)

    async def brightness(self, level: int) -> int | None:
        """Exact 0-100 via JSON (silently applied). Legacy opcode 0x32 is NOT an absolute level."""
        await self.json({"Command": "Channel/SetBrightness", "Brightness": max(0, min(100, level))})
        got = [f.payload[0] for f in await self.get(0x31) if f.echo == 0x31 and f.payload]
        return got[0] if got else None

    async def screen(self, on: bool) -> list[Frame]:
        return await self.send(0xBD, b"\x2f" + (b"\x01" if on else b"\x00"))

    async def notify(self, icon: int, text: str) -> list[Frame]:
        t = text.encode("utf-8")[:128]
        return await self.send(0x50, bytes([icon, len(t)]) + t)

    async def scoreboard(self, red: int, blue: int, on: bool = True) -> list[Frame]:
        """Tool view — needs a hardware button press to leave."""
        return await self.send(0x72, b"\x01" + bytes([1 if on else 0]) + struct.pack("<HH", red, blue))

    async def animate(self, jpegs: list[bytes], speed_ms: int = 150, chunk: int = 256) -> tuple[bool, int]:
        """Live animation over opcode 0x8B (device-side JPEG decoder, 160x128 landscape).
        blob = 23 <frames> <speed BE16> 08 0a | per frame: 01 <jpeg_len BE32> <jpeg>
        announce: 8b 00 <total LE32>   chunks: 8b 01 <total LE32> <idx LE16> <payload ≤256>"""
        blob = bytes([0x23, len(jpegs)]) + struct.pack(">H", speed_ms) + bytes([0x08, 0x0A])
        for j in jpegs:
            blob += b"\x01" + struct.pack(">I", len(j)) + j
        ok = await self.send_fast(0x8B, b"\x00" + struct.pack("<I", len(blob)), timeout=2.0)
        if not ok:
            return False, 0
        n = 0
        for idx, off in enumerate(range(0, len(blob), chunk)):
            part = blob[off:off + chunk]
            ok = await self.send_fast(0x8B, b"\x01" + struct.pack("<I", len(blob)) + struct.pack("<H", idx) + part)
            n += 1
            if not ok:
                return False, n
            await asyncio.sleep(0.02)
        return True, n


class MiniTooSPP(MiniToo):
    """Classic Bluetooth SPP (JL_SPP, RFCOMM channel 1). Linux only (AF_BLUETOOTH)."""

    def __init__(self, mac: str, channel: int = 1, verbose: bool = False) -> None:
        super().__init__(mac, verbose)
        self.channel = channel
        self.sock: socket.socket | None = None

    async def __aenter__(self) -> "MiniTooSPP":
        loop = asyncio.get_running_loop()
        t0 = time.time()

        def _connect():
            sk = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            sk.settimeout(15)
            sk.connect((self.mac, self.channel))
            sk.settimeout(None)
            return sk

        self.sock = await loop.run_in_executor(None, _connect)

        def _reader():
            while True:
                try:
                    data = self.sock.recv(1024)
                except OSError:
                    break
                if not data:
                    break
                loop.call_soon_threadsafe(self._on_notify, None, bytearray(data))

        loop.run_in_executor(None, _reader)
        if self.verbose:
            print(f"connected {self.mac} (SPP ch{self.channel}) in {time.time()-t0:.1f}s", file=sys.stderr)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()
            self.sock = None

    async def _write(self, cmd: int, args: bytes, pkt: int) -> None:
        wire = plain_frame(cmd, args)
        if self.verbose:
            print(f"  -> {hx(wire[:40])}", file=sys.stderr)
        await asyncio.get_running_loop().run_in_executor(None, self.sock.sendall, wire)


async def discover(timeout: float = 10.0) -> tuple[str, str] | None:
    """Find a Divoom speaker by BLE advertisement name (prefix 'Divoom', strongest RSSI wins)."""
    seen: dict[str, tuple[str, int]] = {}

    def cb(d, ad):
        name = d.name or ad.local_name or ""
        if name.lower().startswith(NAME_PREFIX):
            seen[d.address] = (name, ad.rssi)

    async with BleakScanner(cb, scanning_mode="active"):
        await asyncio.sleep(timeout)
    if not seen:
        return None
    mac = max(seen, key=lambda m: seen[m][1])
    return mac, seen[mac][0]


def open_device(mac: str | None, spp: bool, verbose: bool):
    if spp:
        if os.name != "posix" or not hasattr(socket, "AF_BLUETOOTH"):
            sys.exit("--spp needs Linux (AF_BLUETOOTH). Use BLE (default) on macOS/Windows.")
        return MiniTooSPP(mac or "", verbose=verbose)
    return MiniToo(mac or "", verbose=verbose)


# ───────────────────────── image helpers (0x8B animation) ─────────────────────────
def images_to_jpegs(paths: list[str], quality: int = 90) -> list[bytes]:
    """Fit each image onto a 160x128 black canvas (aspect preserved, LANCZOS), encode baseline JPEG."""
    try:
        from PIL import Image
    except ImportError:
        sys.exit("animate needs Pillow:  pip install pillow")
    out = []
    for p in paths:
        im = Image.open(p).convert("RGBA")
        im.thumbnail((SCREEN_W, SCREEN_H), Image.LANCZOS)
        canvas = Image.new("RGB", (SCREEN_W, SCREEN_H), (0, 0, 0))
        x, y = (SCREEN_W - im.width) // 2, (SCREEN_H - im.height) // 2
        canvas.paste(im, (x, y), im)
        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=quality)
        out.append(buf.getvalue())
    return out


# ───────────────────────── status daemon client ─────────────────────────
STATUS_CONFIG = Path.home() / ".hermes" / "minitoo-status.json"


def status_config_uuid() -> str | None:
    """macOS: CoreBluetooth hides the MAC, so the daemon config records the device UUID."""
    try:
        return _json.loads(STATUS_CONFIG.read_text("utf-8")).get("speaker", {}).get("ble_uuid") or None
    except (OSError, ValueError, AttributeError):
        return None


def _daemon(method: str, path: str, body: dict | None = None) -> str:
    import urllib.request
    port = 8765
    try:
        port = int(_json.loads(STATUS_CONFIG.read_text("utf-8")).get("listen", {}).get("port", port))
    except (OSError, ValueError, AttributeError):
        pass
    base = os.environ.get("MINITOO_STATUS_URL") or f"http://127.0.0.1:{port}"
    data = _json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, method=method, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read().decode("utf-8")


def daemon_cmd(a: argparse.Namespace) -> None:
    try:
        if a.cmd == "status":
            st = _json.loads(_daemon("GET", "/state"))
            print(f"BLE {'connected' if st['ble_connected'] else 'DOWN'} · shown={st['shown']} · quiet={st['quiet']}")
            if st.get("holds"):
                print(f"  music hold: {', '.join(st['holds'])}"
                      + (f" · player {st.get('player_process', 'mpv')} running" if st.get("player_running") else ""))
            for s in st["sessions"]:
                print(f"  {s['state']:<16} {s['sid']:<28} kind={s['kind'] or '-':<8} age={s['age_s']}s"
                      + ("  (child, ignored)" if s["child"] else ""))
            return
        if a.cmd == "music":
            print(_daemon("POST", "/music/hold", {"on": a.state == "on"}))
            return
        if a.cmd == "services":
            if a.start or a.stop or a.restart:
                name = a.start or a.stop or a.restart
                action = "start" if a.start else ("stop" if a.stop else "restart")
                print(_daemon("POST", f"/services/{name}/{action}", {}))
                return
            st = _json.loads(_daemon("GET", "/services"))["services"]
            if not st:
                print("（服务注册表为空 —— install.sh 里 POST /services/register 注册）")
            for s in st:
                mark = "●" if s["running"] else "○"
                line = f"{mark} {s['name']:<14} autostart={'on ' if s['autostart'] else 'off'}"
                if s.get("pid"):
                    line += f" pid={s['pid']}"
                if s.get("url"):
                    line += f"  {s['url']}"
                if s.get("note"):
                    line += f"  # {s['note']}"
                print(line)
            return
        if a.cmd == "say":
            print(_daemon("POST", "/say", {"text": a.text, "linger_s": a.linger}))
            return
        if a.cmd == "event":
            body = {"hook_event_name": a.name, "session_id": a.session, "extra": _json.loads(a.extra),
                    "delivery_id": uuid.uuid4().hex}
            print(_daemon("POST", "/hermes-events", body))
            return
    except urllib.error.HTTPError as e:
        sys.exit(f"daemon answered {e.code}: {e.read().decode('utf-8', 'replace')}")
    except OSError as e:
        sys.exit(f"status daemon not reachable ({e}) — is minitoo_status.py running (see install.sh)?")


# ───────────────────────── CLI ─────────────────────────
async def cmd_info(d: MiniToo) -> None:
    gets = [("volume (0-15)", 0x09), ("working mode", 0x13), ("play status", 0x0B), ("tool info", 0x71),
            ("sd card status", 0x15), ("device name", 0x76), ("brightness", 0x31), ("sleep scene", 0xA2),
            ("sd music info", 0xB4), ("power-on channel (bd 18)", 0xBD, b"\x18"),
            ("ancs support (bd 27)", 0xBD, b"\x27"), ("gif type cap (bd 13)", 0xBD, b"\x13")]
    for g in gets:
        op, args = g[1], (g[2] if len(g) > 2 else b"")
        rep = [f for f in await d.send(op, args) if f.opcode == 0x04 and not f.is_ack and not f.is_keepalive]
        print(f"{g[0]:<26}: " + ("; ".join(hx(f.payload) for f in rep) if rep else "(no reply)"))
    print("--- JSON GETs ---")
    for j in ('{"Command":"Device/GetStorageStatus"}', '{"Command":"WhiteNoise/Get"}'):
        for f in await d.json(j):
            if f.json:
                print(f"{f.json.get('Command','?'):<26}: {_json.dumps(f.json, ensure_ascii=False)}")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mac", default=os.environ.get("MINITOO_MAC"),
                    help="speaker MAC (Linux) or CoreBluetooth UUID (macOS); default: discover by name, "
                         "or speaker.ble_uuid from ~/.hermes/minitoo-status.json")
    ap.add_argument("--spp", action="store_true", help="Classic SPP (RFCOMM ch1, Linux) instead of BLE")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover")
    sub.add_parser("info")
    # --- talking to the status daemon (minitoo_status.py) instead of the speaker -------------
    sub.add_parser("status", help="what the status daemon is showing right now")
    p = sub.add_parser("say", help="push a short status text card through the daemon (no task details!)")
    p.add_argument("text"); p.add_argument("--linger", type=float, default=30)
    p = sub.add_parser("event", help="feed a synthetic Hermes event to the daemon (testing)")
    p.add_argument("name"); p.add_argument("--session", default="sess_manual"); p.add_argument("--extra", default="{}")
    p = sub.add_parser("music", help="hold/release the BLE link for external playback (ncm-cli/mpv)")
    p.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("services", help="service hub: list registered services, or --start/--stop/--restart one")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--start", help="start a registered service")
    g.add_argument("--stop", help="stop a registered service")
    g.add_argument("--restart", help="restart a registered service")
    p = sub.add_parser("listen"); p.add_argument("sec", nargs="?", type=float, default=10.0)
    p = sub.add_parser("brightness"); p.add_argument("level", type=int)
    p = sub.add_parser("screen"); p.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("notify"); p.add_argument("icon"); p.add_argument("text")
    p = sub.add_parser("json"); p.add_argument("body")
    p = sub.add_parser("raw"); p.add_argument("opcode"); p.add_argument("args", nargs="*")
    p = sub.add_parser("animate"); p.add_argument("images", nargs="+"); p.add_argument("--speed", type=int, default=150)
    a = ap.parse_args()

    if a.cmd in ("status", "say", "event", "music", "services"):
        return daemon_cmd(a)
    if a.cmd == "discover":
        found = await discover()
        print("no Divoom device found — is it powered on and not connected to the phone app?" if not found
              else f"{found[0]}  {found[1]}")
        return

    mac = a.mac or status_config_uuid()
    if not mac:
        found = await discover()
        if not found:
            sys.exit("no Divoom device found; pass --mac or set MINITOO_MAC")
        mac = found[0]
        if a.verbose:
            print(f"discovered {found[1]} at {mac}", file=sys.stderr)

    async with open_device(mac, a.spp, a.verbose) as d:
        if a.cmd == "info":
            await cmd_info(d)
        elif a.cmd == "listen":
            print(f"listening {a.sec:.0f}s ...")
            for f in await d.drain(a.sec):
                print(f"  <- {f.describe():<100}  {hx(f.raw)}")
        elif a.cmd == "brightness":
            got = await d.brightness(a.level)
            print(f"brightness -> {a.level} (device reports {got})")
        elif a.cmd == "screen":
            await d.screen(a.state == "on")
            print(f"screen -> {a.state}")
        elif a.cmd == "notify":
            icon = ICONS.get(a.icon.lower())
            if icon is None:
                icon = int(a.icon, 0)
            await d.notify(icon, a.text)
            print(f"notification: icon={icon:#04x} text={a.text!r}")
        elif a.cmd == "json":
            for f in await d.json(a.body):
                if not f.is_ack and not f.is_keepalive:
                    print(f"  <- {f.describe()}")
        elif a.cmd == "raw":
            op = int(a.opcode, 16)
            for f in await d.send(op, bytes(int(x, 16) for x in a.args)):
                print(f"  <- {f.describe():<100}  {hx(f.raw)}")
        elif a.cmd == "animate":
            paths = [p for g in a.images for p in sorted(glob.glob(g)) or [g]]
            jpegs = images_to_jpegs(paths)
            total = sum(len(j) for j in jpegs)
            print(f"{len(jpegs)} frame(s), {total} bytes of JPEG, speed {a.speed} ms — uploading ...")
            t0 = time.time()
            ok, n = await d.animate(jpegs, speed_ms=a.speed)
            print(f"{'OK' if ok else 'FAILED'} after {n} chunks in {time.time()-t0:.1f}s"
                  + ("" if ok else "  (no ACK — frame header/format may differ on this firmware)"))


if __name__ == "__main__":
    asyncio.run(main())
