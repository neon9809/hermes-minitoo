#!/usr/bin/env python3
"""minitoo_status.py — Hermes status window on a Divoom MiniToo (点音) speaker, macOS edition.

A small LaunchAgent daemon that turns the speaker into a glanceable + audible status display
for Hermes:

  screen   idle clock · Hermes pixel animation while working · 「需要你」·「已完成」·「已中断/出错」
  sound    macOS system sounds (/System/Library/Sounds) played over A2DP *on the speaker only*
           (the Mac's default output device is never touched); silent during quiet hours
  input    Hermes lifecycle events via `hooks.outbound` → POST http://127.0.0.1:8765/hermes-events
           plus a manual `POST /say {"text": "已发邮件"}` (see `minitoo.py say`)
  link     persistent BLE (bleak/CoreBluetooth) with auto-reconnect; A2DP re-connected on demand

Config: ~/.hermes/minitoo-status.json (overrides DEFAULT_CONFIG below).
Logs:   ~/.hermes/logs/minitoo-status.log

Run:  .venv/bin/python scripts/minitoo_status.py [--config path]
      (install.sh sets it up as a LaunchAgent; logs in ~/.hermes/logs/minitoo-status.log)
"""
from __future__ import annotations

__version__ = "0.1.10"

import argparse
import asyncio
import hashlib
import json
import logging
import logging.handlers
import os
import re
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cards  # noqa: E402
import ca_volume  # noqa: E402
from minitoo import MiniToo, discover, images_to_jpegs  # noqa: E402

HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
ASSETS = HERE.parent / "assets" / "hermes"
LOG_FILE = HERMES_HOME / "logs" / "minitoo-status.log"
CACHE_DIR = HERMES_HOME / "cache" / "minitoo"
SYSTEM_SOUNDS = Path("/System/Library/Sounds")
BLUEUTIL = "/opt/homebrew/bin/blueutil"

DEFAULT_CONFIG = {
    "speaker": {
        # macOS: CoreBluetooth UUID (minitoo.py discover prints it). "" = discover by name prefix.
        "ble_uuid": "",
        "mac": "",                             # classic address for blueutil; "" = use audio_name
        "name_prefix": "Divoom",
        "audio_name": "Divoom MiniToo-Audio",  # CoreAudio output device name (A2DP sink)
    },
    "listen": {"host": "127.0.0.1", "port": 8765, "path": "/hermes-events"},
    "volume": {"device": 3, "software_gain": 1.0},   # device volume 0-15 (AVRCP absolute volume)
    "brightness": {"day": 60, "night": 0},
    "quiet_hours": {"start": "23:00", "end": "08:00"},
    "done_linger_s": 60,
    "attention_repeat_s": [10],       # extra chime offsets after the first one
    "long_task_minutes": 10,          # 「仍在工作」 card every N minutes while working
    "long_card_s": 8,
    "sounds": {"done": "Glass", "attention": "Ping", "error": "Basso"},
    "audio": {"ble_offline": True},          # release BLE while A2DP streams (firmware quirk)
    "flash_s": 10,                           # how long a 已完成/出错 card may interrupt another session's screen
    "rotation_s": 5,                         # when several states are active, cycle them at this interval
    "chime_coalesce_s": 2.0,                 # sessions finishing within this window share one chime
    "session_idle_prune_h": 6.0,             # a working session with no events for this long is dropped
    "animation": {"working_after_s": 60, "speed_ms": 300, "thinking_quality": 70},
    "clock_refresh_s": 60,
    # External A2DP playback (ncm-cli → mpv) sharing the speaker with our chimes.
    "music": {
        "auto_hold": True,          # hold the BLE link down while the player process is running
        "player_process": "mpv",    # pgrep -x name
        "release_grace_s": 15.0,    # keep BLE down this long after playback ends (firmware quirk)
        "chime_gain": 2.5,          # chime sample gain while music owns the device volume
    },
    # Service hub: other skills register long-running services here (POST /services/register);
    # the daemon starts them on boot, revives them when they die (with a per-hour budget) and
    # exposes start/stop. See references/service-hub.md.
    "services": {
        "registry": "",             # default: ~/.hermes/minitoo-services.json
        "supervise": True,          # False = keep the registry, but never start/revive anything
        "check_s": 10.0,            # supervision interval
        "max_restarts_h": 6,        # per-service auto-restart budget per hour, then suppressed
        "allow_remote": False,      # allow start/stop over a non-loopback listener (dangerous)
    },
}

log = logging.getLogger("minitoo-status")


def setup_logging() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3)
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)


def load_config(path: Path | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = path or (HERMES_HOME / "minitoo-status.json")
    if p and p.exists():
        user = json.loads(p.read_text("utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def player_running(name: str) -> bool:
    """True while an external player process (e.g. mpv started by ncm-cli) is alive."""
    try:
        r = subprocess.run(["/usr/bin/pgrep", "-x", name], capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except Exception as e:  # noqa: BLE001
        log.warning("pgrep %s failed: %s", name, e)
        return False


# ───────────────────────── service hub ─────────────────────────
class ServiceError(Exception):
    pass


class Services:
    """Registry + supervisor for long-running services owned by other skills.

    Another skill's install script POSTs /services/register once; from then on this daemon
    starts the service on boot, revives it when it dies (within a per-hour budget) and offers
    start/stop/restart on 127.0.0.1. Registry file: ~/.hermes/minitoo-services.json.

    Spawned processes are detached (start_new_session=True) so they survive a daemon restart.
    Liveness is judged by the service's `health` URL when it has one — that way an instance
    started manually or by another supervisor is recognised instead of double-started.
    Start/stop mutations are refused over a non-loopback listener unless configured otherwise:
    this endpoint launches arbitrary processes, and the registry lives next to the speaker's
    own daemon on purpose — it is not a general RCE service for the LAN.
    """

    def __init__(self, cfg: dict, listen_host: str = "127.0.0.1") -> None:
        s = cfg.get("services", {})
        self.registry = Path(s.get("registry") or (HERMES_HOME / "minitoo-services.json"))
        self.check_s = float(s.get("check_s", 10.0))
        self.max_restarts_h = int(s.get("max_restarts_h", 6))
        self.supervise = bool(s.get("supervise", True))
        self.allow_remote = bool(s.get("allow_remote", False))
        self.remote_listener = listen_host not in ("", "127.0.0.1", "localhost")
        self.lock = threading.RLock()
        self.entries: dict[str, dict] = {}
        self.pids: dict[str, int] = {}               # name → pid this daemon spawned
        self.alive_cache: dict[str, bool] = {}       # name → last known liveness (watchdog-refreshed)
        self.restarts: dict[str, list[float]] = {}   # name → auto-start times within the last hour
        self._budget_logged: set[str] = set()
        self.log_dir = LOG_FILE.parent / "services"
        self.load()

    # ── registry ──
    def load(self) -> None:
        try:
            data = json.loads(self.registry.read_text("utf-8"))
            self.entries = {str(k): v for k, v in (data.get("services") or {}).items()
                            if isinstance(v, dict) and isinstance(v.get("cmd"), list)}
        except (OSError, ValueError):
            self.entries = {}

    def save(self) -> None:
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.registry.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"version": 1, "services": self.entries}, ensure_ascii=False, indent=2) + "\n", "utf-8")
        os.replace(tmp, self.registry)

    @staticmethod
    def _validate(name: str, e: dict) -> dict:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", str(name)):
            raise ServiceError("name 只能是小写字母/数字/-/_，≤40 字符")
        cmd = e.get("cmd")
        if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) and x.strip() for x in cmd)):
            raise ServiceError("cmd 必须是非空字符串数组，例如 ['/usr/bin/python3', '/path/to/server.py']")
        out: dict = {"cmd": cmd, "autostart": bool(e.get("autostart", True))}
        for k in ("health", "cwd", "note", "url"):
            if e.get(k):
                out[k] = str(e[k])
        if e.get("port"):
            out["port"] = int(e["port"])
        return out

    def register(self, name: str, entry: dict) -> dict:
        """Upsert one entry; unknown keys are dropped, existing keys survive when omitted."""
        with self.lock:
            merged = {**self.entries.get(name, {}), **self._validate(name, entry)}
            self.entries[name] = merged
            self.save()
            log.info("service registered: %s (autostart=%s)", name, merged["autostart"])
            return dict(merged)

    def remove(self, name: str) -> dict:
        with self.lock:
            if name not in self.entries:
                raise ServiceError(f"没有注册过 {name}")
            if self.alive(name):
                raise ServiceError(f"{name} 还在运行，先 /services/{name}/stop 再删除")
            del self.entries[name]
            self.pids.pop(name, None)
            self.save()
            log.info("service removed: %s", name)
            return {"ok": True, "message": f"{name} 已从注册表删除"}

    # ── liveness ──
    def _ps_line(self, pid: int) -> str:
        try:
            r = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                               capture_output=True, text=True, timeout=5)
            return (r.stdout or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _our_pid(self, name: str) -> int | None:
        """The pid we spawned, if it is still that very process (not a recycled pid)."""
        pid = self.pids.get(name)
        if not pid:
            return None
        line = self._ps_line(pid)
        # match on the last cmd element (usually the script path); a resolved interpreter
        # path (e.g. a venv python) won't literally match cmd[0], the script will
        return pid if line and str(self.entries[name]["cmd"][-1]) in line else None

    def _health_ok(self, name: str) -> bool:
        url = self.entries[name].get("health")
        if not url:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2.5) as r:
                return 200 <= r.status < 400
        except Exception:  # noqa: BLE001
            return False

    def alive(self, name: str) -> bool:
        """Authoritative liveness (network + ps). Only the watchdog thread and explicit
        start/stop call this — never a request handler: ncm-web's /api/state probes our
        /state on every poll, so probing it back from /state would recurse forever."""
        with self.lock:
            if name not in self.entries:
                return False
        return bool(self._our_pid(name)) or self._health_ok(name)

    def refresh_alive(self) -> None:
        """Watchdog-side liveness sweep → alive_cache. GET /services and /state read ONLY this
        cache: a health probe from inside a request handler would recurse with ncm-web (its
        /api/state probes our /state), piling up HTTP threads until the daemon wedges."""
        for name in list(self.entries):
            try:
                self.alive_cache[name] = self.alive(name)
            except Exception:  # noqa: BLE001
                pass

    # ── control ──
    def start(self, name: str) -> dict:
        with self.lock:
            e = self.entries.get(name)
            if not e:
                raise ServiceError(f"没有注册过 {name}")
            if self.alive(name):
                return {"ok": True, "message": f"{name} 已在运行", "running": True}
            self.log_dir.mkdir(parents=True, exist_ok=True)
            logf = open(self.log_dir / f"{name}.log", "a")
            try:
                proc = subprocess.Popen(e["cmd"], cwd=e.get("cwd") or str(HERMES_HOME),
                                        stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                                        start_new_session=True)
            except OSError as ex:
                raise ServiceError(f"{name} 无法启动 {e['cmd'][0]}：{ex}") from None
            self.pids[name] = proc.pid
        deadline = time.time() + 10
        while time.time() < deadline:
            time.sleep(0.4)
            if self._health_ok(name):
                log.info("service %s started (pid %s, health ok)", name, proc.pid)
                return {"ok": True, "pid": proc.pid, "running": True, "message": f"{name} 已启动"}
            if proc.poll() is not None:
                break   # died immediately — report instead of waiting out the timeout
        if proc.poll() is None and not e.get("health"):
            log.info("service %s started (pid %s, no health url)", name, proc.pid)
            return {"ok": True, "pid": proc.pid, "running": True, "message": f"{name} 已启动（无健康检查）"}
        raise ServiceError(f"{name} 未能启动/健康检查没过（看 {self.log_dir / (name + '.log')}）")

    def stop(self, name: str) -> dict:
        with self.lock:
            e = self.entries.get(name)
            if not e:
                raise ServiceError(f"没有注册过 {name}")
            pids: set[int] = set()
            ours = self._our_pid(name)
            if ours:
                pids.add(ours)
            elif e.get("port"):
                # we didn't spawn it (manual start / another supervisor) — find it by port
                try:
                    r = subprocess.run(["/usr/sbin/lsof", "-ti", f"tcp:{e['port']}", "-sTCP:LISTEN"],
                                       capture_output=True, text=True, timeout=8)
                    pids |= {int(x) for x in (r.stdout or "").split() if x.isdigit()}
                except Exception:  # noqa: BLE001
                    pass
            if not pids and not self._health_ok(name):
                return {"ok": True, "message": f"{name} 没在运行"}
        for pid in pids:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.time() + 8
        while time.time() < deadline and self.alive(name):
            time.sleep(0.4)
        if self.alive(name):
            for pid in pids:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(1.0)
        self.pids.pop(name, None)
        if self.alive(name):
            raise ServiceError(f"{name} 停不下来（SIGKILL 后仍有进程，手动 lsof 查）")
        log.info("service %s stopped", name)
        return {"ok": True, "message": f"{name} 已停止"}

    # ── supervision ──
    def supervise_once(self) -> None:
        """One pass: refresh the liveness cache, then revive autostart entries that died,
        within the per-hour budget."""
        now = time.time()
        self.refresh_alive()
        for name, e in list(self.entries.items()):
            if not e.get("autostart") or self.alive_cache.get(name):
                continue
            if not self.supervise:
                continue
            tries = [t for t in self.restarts.get(name, []) if now - t < 3600]
            self.restarts[name] = tries
            if len(tries) >= self.max_restarts_h:
                if name not in self._budget_logged:
                    self._budget_logged.add(name)
                    log.error("service %s: exceeded %d auto-restarts/hour — suppressed until the "
                              "window rolls; start manually via /services/%s/start", name,
                              self.max_restarts_h, name)
                continue
            self.restarts[name] = tries + [now]
            self._budget_logged.discard(name)
            try:
                r = self.start(name)
                log.info("service %s auto-started (%d this hour)%s", name,
                         len(self.restarts[name]), f" — {r.get('message')}" if r.get("message") else "")
            except Exception as ex:  # noqa: BLE001 — one bad entry must not skip the others
                log.warning("service %s auto-start failed: %s", name, ex)

    def list(self) -> list[dict]:
        """Cache-only view — never probes the network here (see refresh_alive)."""
        with self.lock:
            out = []
            for name, e in self.entries.items():
                running = self.alive_cache.get(name, False)
                out.append({"name": name, "running": running,
                            "pid": self.pids.get(name) if running else None,
                            "autostart": bool(e.get("autostart", True)), "health": e.get("health"),
                            "url": e.get("url"), "note": e.get("note"), "port": e.get("port")})
            return out


# ───────────────────────── speaker link (BLE) ─────────────────────────
class PushCancelled(Exception):
    pass


class Suspended(Exception):
    """Raised by _watch when audio playback asked for the BLE link to be released."""


class Speaker:
    """Persistent BLE link + serialized, cancellable frame pushes."""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.d: MiniToo | None = None
        self.lock = asyncio.Lock()
        self._seq = 0
        self.want_key: str | None = None
        self.shown_key: str | None = None
        self.pushing_key: str | None = None
        self.pending_pushes = 0
        self.backoff = 5
        self.connected = asyncio.Event()
        self._suspend = 0
        self._suspend_req = False
        self._reconnect_req = False
        self._last_drop = time.time()     # a fresh process also keeps the gap after a kill/restart
        self._last_drop_suspended = False
        self._noack_streak = 0
        self._may_connect = asyncio.Event()
        self._may_connect.set()

    async def suspend(self) -> None:
        """Release the BLE link for audio playback (the speaker's BLE UART hangs while A2DP
        streams with a central attached — see references/status-display.md). Paired with resume().
        Safe to call mid-connect: the flag is honoured by the next _watch."""
        self._suspend += 1
        self._may_connect.clear()
        self._suspend_req = True
        # don't let audio start while the link is still up (or mid-connect): wait for the release
        deadline = time.time() + 10
        while self.d is not None and time.time() < deadline:
            await asyncio.sleep(0.1)

    async def resume(self) -> None:
        self._suspend = max(0, self._suspend - 1)
        if self._suspend == 0:
            self._may_connect.set()
            if self.d is None:
                self._suspend_req = False  # nothing to release; don't kill the next link

    async def wait_idle(self) -> None:
        """Block until every requested upload has finished (so an audio suspend doesn't cut a
        push in half, or fire before a just-scheduled push has started)."""
        while self.pushing_key is not None or self.pending_pushes:
            await asyncio.sleep(0.25)

    async def run(self) -> None:
        while True:
            await self._may_connect.wait()
            # Firmware quirks: a fresh LE connection arriving within a few seconds of the previous
            # disconnect, or within ~10 s of A2DP audio ending, can leave the speaker's BLE UART
            # dead (connected, no ACKs). Normal drops wait 5 s; audio releases 15 s (the sound
            # itself takes ~3 s, so this is ≥12 s of silence before the link comes back).
            gap = (15.0 if self._last_drop_suspended else 5.0) - (time.time() - self._last_drop)
            if gap > 0:
                await asyncio.sleep(gap)
            was_suspended = False
            try:
                addr = self.cfg["ble_uuid"] or None
                if not addr:
                    found = await discover(8.0)
                    if not found:
                        raise ConnectionError("speaker not advertising (off, or the phone app holds it)")
                    addr = found[0]
                    log.info("discovered %s at %s", found[1], addr)
                async with MiniToo(addr) as d:
                    self.d = d
                    self._reconnect_req = False  # per-link: a failure from the previous link is stale
                    self.backoff = 5
                    log.info("BLE connected (%s), mtu %s", addr, d.mtu)
                    self.connected.set()
                    await self._on_connected()
                    await self._watch()
            except asyncio.CancelledError:
                raise
            except Suspended:
                was_suspended = True
                log.info("BLE link released for audio")
            except Exception as e:  # noqa: BLE001
                log.warning("BLE link down: %s", e)
                if "ACKed" in str(e):
                    self._noack_streak += 1      # connected but silent: the firmware-hang signature
                else:
                    self._noack_streak = 0       # device absent / connect failed: not a hang
            finally:
                self.d = None
                self.connected.clear()
                self.pushing_key = None
                self._last_drop = time.time()
                self._last_drop_suspended = was_suspended
                if not was_suspended:
                    self.shown_key = None  # a real drop resets the panel to its own clock face
            await self._may_connect.wait()
            if not was_suspended:
                if self._noack_streak >= 3:
                    # Connected fine but nothing is ACKed, three times: the firmware's BLE UART is
                    # hung (power-cycle the speaker). Stop hammering it; retry every 5 minutes.
                    log.error("speaker BLE UART not responding after %d reconnects — power-cycle the "
                              "speaker; retrying every 5 min", self._noack_streak)
                    await asyncio.sleep(300)
                else:
                    await asyncio.sleep(self.backoff)
                    self.backoff = min(60, self.backoff * 2)

    async def _on_connected(self) -> None:
        pass  # the main loop re-renders when `connected` is set

    async def _watch(self) -> None:
        """Liveness. macOS/CoreBluetooth delivers no passive heartbeats from this firmware
        (the 2 s heartbeat in the protocol notes is a BlueZ observation), so a silent link is
        probed with GET-volume and must be ACKed."""
        d = self.d
        assert d
        connected_at = time.time()
        rounds = 0
        while True:
            await asyncio.sleep(1)
            if self._suspend_req:
                self._suspend_req = False
                raise Suspended()
            if self._reconnect_req:
                self._reconnect_req = False
                raise ConnectionError("a command was not ACKed")
            rounds += 1
            if rounds < 10:
                continue
            rounds = 0
            last = d.rx[-1].t if d.rx else connected_at
            if time.time() - last > 12:
                async with self.lock:
                    if self.d is not d:
                        return
                    got = [f for f in await d.send(0x09, wait=1.5) if f.is_ack]
                if not got:
                    raise ConnectionError("liveness probe not ACKed")

    async def _cmd(self, opcode: int, args: bytes = b"", **kw) -> None:
        async with self.lock:
            if self.d is not None:
                await self.d.send(opcode, args, **kw)

    async def brightness(self, level: int) -> None:
        if self.d is None:
            return
        async with self.lock:
            try:
                await self.d.brightness(level)
            except Exception as e:  # noqa: BLE001
                log.warning("brightness %s failed: %s", level, e)

    async def screen(self, on: bool) -> None:
        await self._cmd(0xBD, b"\x2f" + (b"\x01" if on else b"\x00"))

    async def show(self, key: str, frames: list[bytes], speed_ms: int = 150, force: bool = False) -> bool:
        """Push a card/animation. Two rules protect the firmware:
        * never abort a started upload (an interrupted 0x8B transfer can wedge the BLE UART) —
          a superseded request is simply skipped before its first chunk;
        * an identical in-flight/finished card is not re-pushed (the ticker runs faster than a push)."""
        if self.d is None or self._suspend > 0:
            return False
        if not force and key in (self.shown_key, self.pushing_key):
            return True
        self._seq += 1
        seq = self._seq
        self.want_key = key
        async with self.lock:
            if self.d is None or seq != self._seq:
                return False  # superseded while waiting for the link — skip, never start late
            if not force and self.shown_key == key:
                return True
            d = self.d
            self.pushing_key = key
            blob = bytes([0x23, len(frames)]) + speed_ms.to_bytes(2, "big") + bytes([0x08, 0x0A])
            for j in frames:
                blob += b"\x01" + len(j).to_bytes(4, "big") + j
            try:
                if not await d.send_fast(0x8B, b"\x00" + len(blob).to_bytes(4, "little"), timeout=2.0):
                    raise ConnectionError("animation announce not ACKed")
                n = 0
                for idx, off in enumerate(range(0, len(blob), 256)):
                    part = blob[off:off + 256]
                    ok = await d.send_fast(0x8B, b"\x01" + len(blob).to_bytes(4, "little")
                                           + idx.to_bytes(2, "little") + part, timeout=2.0)
                    n += 1
                    if not ok:
                        raise ConnectionError(f"chunk {idx} not ACKed")
                    await asyncio.sleep(0.02)
                self.shown_key = key
                self._noack_streak = 0
                log.info("shown %s (%d frames, %d B, %d chunks)", key, len(frames), len(blob), n)
                return True
            except PushCancelled:
                log.info("push %s superseded by %s", key, self.want_key)
                return False
            except ConnectionError as e:
                self._reconnect_req = True  # let _watch tear the link down and reconnect
                raise
            finally:
                self.pushing_key = None


# ───────────────────────── audio (A2DP) ─────────────────────────
class Audio:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.sounds: dict[str, object] = {}
        self._lock = __import__("threading").Lock()

    def prepare(self) -> None:
        import numpy as np  # noqa: F401  (sounddevice needs it for arrays)
        import sounddevice  # noqa: F401
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for key, name in self.cfg["sounds"].items():
            self.sounds[key] = self._load(name)

    def _load(self, name: str) -> tuple[int, "object"] | None:
        aiff = SYSTEM_SOUNDS / f"{name}.aiff"
        if not aiff.exists():
            log.warning("system sound %s missing", aiff)
            return None
        wav = CACHE_DIR / f"{name}.wav"
        if not wav.exists() or wav.stat().st_mtime < aiff.stat().st_mtime:
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16", str(aiff), str(wav)], check=True)
        import numpy as np
        with wave.open(str(wav)) as w:
            sr = w.getframerate()
            n = w.getnframes()
            data = np.frombuffer(w.readframes(n), dtype="<i2").reshape(-1, w.getnchannels())
        gain = float(self.cfg["volume"]["software_gain"])
        if gain != 1.0:
            data = np.clip(data.astype(np.float32) * gain, -32768, 32767).astype("<i2")
        return sr, data

    # -- device plumbing ---------------------------------------------------
    def _output_index(self) -> int | None:
        import sounddevice as sd
        try:
            devs = sd.query_devices()
        except Exception as e:  # noqa: BLE001
            log.warning("CoreAudio query failed: %s", e)
            return None
        want = self.cfg["speaker"]["audio_name"].lower()
        for i, dv in enumerate(devs):
            if want in dv["name"].lower() and dv["max_output_channels"] >= 2:
                return i
        return None

    def _blueutil(self, *args: str) -> str:
        try:
            r = subprocess.run([BLUEUTIL, *args], capture_output=True, text=True, timeout=30)
            return (r.stdout + r.stderr).strip()
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"

    def ensure_device(self) -> int | None:
        """Return the sounddevice index of the speaker's A2DP sink, reconnecting if needed."""
        idx = self._output_index()
        if idx is not None:
            return idx
        mac = self.cfg["speaker"]["mac"] or self.cfg["speaker"]["audio_name"]  # blueutil takes names too
        log.info("A2DP sink missing — reconnecting %s", mac)
        self._blueutil("--connect", mac)
        idx = self._wait_device(8)
        if idx is None:  # the post-pairing quirk: ACL/AVRCP only, A2DP needs a reconnect
            self._blueutil("--disconnect", mac)
            time.sleep(2)
            self._blueutil("--connect", mac)
            idx = self._wait_device(10)
        if idx is None:
            log.warning("A2DP sink did not come back — sound skipped")
        return idx

    def _wait_device(self, timeout: float) -> int | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            idx = self._output_index()
            if idx is not None:
                return idx
            time.sleep(0.5)
        return None

    def play(self, name: str, music: bool = False) -> bool:
        """Blocking; run in a worker thread. Returns True if a sound was actually played.

        `music=True` means an external player already owns the A2DP stream: then we must NOT
        touch the CoreAudio device volume (mpv's volume lives there) and we skip the BT spin-up
        wait; the chime is made audible with a sample gain instead. CoreAudio mixes our stream
        with mpv's on the same device, so both are heard."""
        loaded = self.sounds.get(name)
        if not loaded:
            return False
        with self._lock:
            idx = self.ensure_device()
            if idx is None:
                return False
            sr, data = loaded
            if music:
                gain = float(self.cfg.get("music", {}).get("chime_gain", 2.5))
                if gain != 1.0:
                    import numpy as np
                    data = np.clip(data.astype(np.float32) * gain, -32768, 32767).astype("<i2")
                spin_up = 0.2
            else:
                ca_volume.set_volume_by_name(self.cfg["speaker"]["audio_name"],
                                             self.cfg["volume"]["device"] / 15.0)
                spin_up = 0.8
            import sounddevice as sd
            try:
                stream = sd.OutputStream(device=idx, samplerate=sr, channels=data.shape[1], dtype="int16", blocksize=0)
                stream.start()
                time.sleep(spin_up)  # let the BT audio link spin up before the first sample
                stream.write(data)
                time.sleep(0.35)
                stream.stop()
                stream.close()
                log.info("played %s on device %s%s", name, sd.query_devices(idx)["name"],
                         " (over music)" if music else "")
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("play %s failed: %s", name, e)
                return False


# ───────────────────────── state machine ─────────────────────────
@dataclass
class Session:
    sid: str
    state: str = "idle"           # working | attention | done | error
    since: float = field(default_factory=time.time)
    started: float | None = None
    kind: str = ""
    duration: float | None = None
    chimes: int = 0
    child: bool = False


class Status:
    def __init__(self, cfg: dict, speaker: Speaker, audio: Audio) -> None:
        self.cfg = cfg
        self.sp = speaker
        self.audio = audio
        self.sessions: dict[str, Session] = {}
        self.children: set[str] = set()
        self.seen: deque[str] = deque(maxlen=512)
        self.message: tuple[str, str, float] | None = None   # (id, text, until)
        self.long_until = 0.0
        self.long_last = 0.0
        self.long_minutes = 0
        self.quiet: bool | None = None   # None = brightness/screen not applied yet
        self._tick_task: asyncio.Task | None = None
        self.flash: tuple[str, list[bytes], float] | None = None   # (key, frames, until)
        self._rot_sig: tuple[str, ...] = ()
        self._rot_idx = 0
        self._rot_next = 0.0
        self._loop_cache: dict[tuple, list[bytes]] = {}
        self._last_chime: tuple[str, float] = ("", 0.0)
        self.think_ms = 300
        # Reasons the BLE link is deliberately held down for external A2DP playback
        # ("auto" = the player process watcher, "manual" = POST /music/hold).
        self.holds: set[str] = set()
        self._hold_seq = 0
        self._held = False             # Speaker.suspend() taken for the current hold episode

    def request_tick(self, force: bool = False) -> None:
        """Schedule one tick; collapses bursts of events into a single refresh."""
        if self._tick_task is not None and not self._tick_task.done():
            return
        self._tick_task = asyncio.get_running_loop().create_task(self.tick(force))

    def prepare(self) -> None:
        # warm the two most common cards (one task, thinking / working) so the first turn is fast
        self._busy_card("正在思考", ["working"], [0])
        self._busy_card("正在工作", ["working"], [0])
        log.info("busy cards: 正在思考 %d B, 正在工作 %d B",
                 len(self._loop_cache[("正在思考", ("working",), (0,))][0]),
                 len(self._loop_cache[("正在工作", ("working",), (0,))][0]))

    def _busy_card(self, text: str, states: list[str], mine) -> list[bytes]:
        """Single-frame 正在思考/正在工作 card with the queue bar, cached per (text, queue, highlight)."""
        key = (text, tuple(states), tuple(mine))
        fr = self._loop_cache.get(key)
        if fr is None:
            q = int(self.cfg["animation"].get("thinking_quality", 70))
            fr = [cards.to_jpeg(cards.thinking_card(text, states, mine), q)]
            if len(self._loop_cache) > 32:
                self._loop_cache.clear()
            self._loop_cache[key] = fr
        return fr

    # -- helpers -------------------------------------------------------------
    def in_quiet(self, now: datetime) -> bool:
        q = self.cfg["quiet_hours"]
        h, m = map(int, q["start"].split(":"))
        eh, em = map(int, q["end"].split(":"))
        cur = now.hour * 60 + now.minute
        s, e = h * 60 + m, eh * 60 + em
        return s <= cur < e if s <= e else (cur >= s or cur < e)

    async def hold(self, key: str, on: bool) -> None:
        """Keep the BLE link down while an external player streams to the speaker.

        Firmware 2.4.0 wedges its BLE UART when A2DP plays with a BLE central attached, so the
        panel is frozen on its last frame for the duration (it comes back with a forced
        re-push afterwards). Chimes keep working — they overlay on the same A2DP sink.
        The three phases (release → grace → resume) live in _hold_release, so a new hold can
        cancel a pending grace without racing the link back up. Speaker.suspend() is a counter:
        release the link exactly once per hold episode (_held), or the counter leaks and the
        link never comes back."""
        if on:
            if key in self.holds:
                return
            self.holds.add(key)
            self._hold_seq += 1           # cancel any grace sleep still waiting for its turn
            if not self._held:
                self._held = True
                log.info("music hold on (%s) — releasing the BLE link", key)
                await self.sp.wait_idle()
                await self.sp.suspend()
            return
        if key not in self.holds:
            return
        self.holds.discard(key)
        if self.holds:
            return
        self._hold_seq += 1
        asyncio.get_running_loop().create_task(self._hold_release(self._hold_seq))

    async def _hold_release(self, seq: int) -> None:
        grace = float(self.cfg.get("music", {}).get("release_grace_s", 15.0))
        log.info("music hold off — BLE back in %.0f s", grace)
        await asyncio.sleep(grace)      # a reconnect within ~10 s of audio ending wedges the UART
        if seq != self._hold_seq or self.holds:
            return                      # playback restarted meanwhile; stay down
        self._held = False
        await self.sp.resume()
        self.request_tick(force=True)   # the panel missed every card pushed while it was dark

    def chime(self, name: str) -> None:
        """Play a system sound: release the BLE link first (the speaker's BLE UART hangs
        while A2DP streams), play, then let the link reconnect and re-push the view.
        Repeat chimes of the *same* sound within `chime_coalesce_s` collapse into one
        (a burst of sessions finishing together); different sounds still both play."""
        if self.quiet:
            return
        now = time.time()
        last_name, last_t = self._last_chime
        if last_name == name and now - last_t < float(self.cfg.get("chime_coalesce_s", 2.0)):
            log.info("chime %s coalesced (same sound %.1fs ago)", name, now - last_t)
            return
        self._last_chime = (name, now)
        asyncio.get_running_loop().create_task(self._chime(name))

    async def _chime(self, name: str) -> None:
        music = bool(self.holds)      # external playback owns the A2DP link — don't fight it
        if self.cfg.get("audio", {}).get("ble_offline", True) and not music:
            # let the card for this very event land on the panel first, then release the link —
            # the panel keeps that frame while the link is away
            if self._tick_task is not None:
                try:
                    await self._tick_task
                except Exception:  # noqa: BLE001
                    pass
            await self.sp.wait_idle()
            if not self.quiet:
                await self.tick()           # make sure the current view is on the panel
                await self.sp.wait_idle()
            await self.sp.suspend()
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.audio.play, name, music)
            await asyncio.sleep(0.5)  # A2DP stream teardown before the BLE link comes back
        finally:
            if not music:
                await self.sp.resume()
        if not self.quiet:
            self.request_tick()

    def push(self, key: str, frames: list[bytes], speed: int, force: bool) -> None:
        self.sp.pending_pushes += 1

        async def _run() -> None:
            try:
                await self.sp.show(key, frames, speed, force=force)
            except Exception as e:  # noqa: BLE001
                log.warning("push %s failed: %s", key, e)
            finally:
                self.sp.pending_pushes -= 1
        asyncio.get_running_loop().create_task(_run())

    def sess(self, sid: str) -> Session:
        return self.sessions.setdefault(sid, Session(sid))

    # -- events ----------------------------------------------------------------
    def handle(self, event: str, p: dict) -> None:
        extra = p.get("extra") or {}
        now = time.time()
        if event == "say":
            self.message = (str(p.get("id") or now), str(p.get("text") or ""), now + float(p.get("linger_s") or 30))
            self.request_tick(force=True)
            return
        sid = str(p.get("session_id") or extra.get("session_id") or "?")
        s = self.sess(sid)
        if event == "pre_llm_call":
            if extra.get("parent_session_id"):
                s.child = True
                self.children.add(sid)
                return
            s.state, s.since, s.started, s.kind, s.duration, s.chimes = "working", now, now, "", None, 0
            log.info("working  %s (%s)", sid[-8:], extra.get("platform"))
        elif event == "post_llm_call":
            if s.child or sid in self.children:
                return
            self._finish(s, "done", now)
            log.info("done     %s", sid[-8:])
        elif event == "on_human_input_request":
            s.state, s.since, s.kind, s.chimes = "attention", now, str(extra.get("kind") or ""), 1
            self.request_tick(force=True)   # card first …
            self.chime("attention")         # … then the chime releases BLE (see _chime)
            log.info("attention %s kind=%s", sid[-8:], s.kind)
        elif event == "on_human_input_resolved":
            if s.state != "attention":
                return
            outcome = str(extra.get("outcome") or "")
            if outcome == "timed_out":
                s.state, s.since, s.kind = "attention_timeout", now, s.kind
            else:
                s.state, s.since = "working", now
            log.info("resolved %s outcome=%s", sid[-8:], outcome)
        elif event == "on_session_end":
            if s.child or sid in self.children:
                return
            if extra.get("interrupted"):
                self._finish(s, "error_interrupted", now)
                log.info("interrupted %s", sid[-8:])
            elif extra.get("completed"):
                if s.state != "done":
                    self._finish(s, "done", now)
            elif extra.get("failed") or s.state == "working":
                self._finish(s, "error_failed", now)
                log.info("failed   %s", sid[-8:])
        elif event == "agent_loop_stopped":
            key = str(extra.get("session_key") or "")
            for ss in self.sessions.values():
                if ss.state == "working" and (not key or key.endswith(ss.sid) or ss.sid in key):
                    self._finish(ss, "error_interrupted", now)
                    log.info("stopped  %s", ss.sid[-8:])
        self.request_tick(force=True)

    def _finish(self, s: Session, state: str, now: float) -> None:
        was = s.state
        s.state, s.since = state, now
        if s.started:
            s.duration = now - s.started
        if was == state:
            return
        if state == "done":
            chime = "done"
        elif state.startswith("error"):
            chime = "error"
        else:
            return
        # Another session still busy? Then the screen is showing 正在思考/需要你 and this
        # terminal card would never be seen — flash it for flash_s, then fall back.
        busy_elsewhere = any(o.sid != s.sid and o.state in ("working", "attention") for o in self.sessions.values())
        if busy_elsewhere:
            states = [t.state for t in self._tasks(now)]
            if state == "done":
                sub = f"用时 {cards._fmt_duration(s.duration)}" if s.duration else ""
                frame = [cards.to_jpeg(cards.status_card("done", sub, states, ()))]
            else:
                frame = [cards.to_jpeg(cards.status_card(state, "可继续对话", states, ()))]
            self.flash = (f"flash:{state}:{int(now)}", frame, now + float(self.cfg.get("flash_s", 10)))
        else:
            self.flash = None
        self.request_tick(force=True)
        self.chime(chime)

    # -- view selection ---------------------------------------------------------
    def _tasks(self, now: float) -> list[Session]:
        """Active tasks in display order: 需要你 (longest waiting) → 工作中 (newest) → 未回答."""
        order = {"attention": 0, "working": 1, "attention_timeout": 2}
        ts = [s for s in self.sessions.values() if s.state in order]
        ts.sort(key=lambda s: (order[s.state], -s.since if s.state == "working" else s.since))
        return ts

    def _slots(self, now: float) -> list[tuple[str, list[bytes], int]]:
        """One card per distinct state (the queue bar still shows every task), in display order."""
        tasks = self._tasks(now)
        states = [s.state for s in tasks]
        wait_after = float(self.cfg["animation"].get("working_after_s", 60))
        groups: dict[tuple[str, str], list[int]] = {}
        for i, s in enumerate(tasks):
            if s.state == "attention":
                sub = {"clarify": "等你回答", "approval": "等你审批", "sudo": "需要密码"}.get(s.kind, "等你确认")
            elif s.state == "attention_timeout":
                sub = "问题超时"
            else:
                sub = ""
            groups.setdefault((s.state, sub), []).append(i)
        slots: list[tuple[str, list[bytes], int]] = []
        for (state, sub), mine in groups.items():
            if state == "attention":
                slots.append((f"attn:{sub}", [cards.to_jpeg(cards.status_card("attention", sub, states, mine))], 150))
            elif state == "attention_timeout":
                slots.append(("timeout", [cards.to_jpeg(cards.status_card("attention_timeout", sub, states, mine))], 150))
            else:
                longest = max(now - tasks[j].since for j in mine)
                if self.long_until > now and self.long_minutes:
                    slots.append(("long", [cards.to_jpeg(cards.long_task_card(self.long_minutes, states, mine))], 150))
                elif longest < wait_after:
                    slots.append(("busy:think", self._busy_card("正在思考", states, mine), 150))
                else:
                    slots.append(("busy:work", self._busy_card("正在工作", states, mine), 150))
        return slots

    def view(self, now: float) -> tuple[str, list[bytes], int] | None:
        dt = datetime.now()
        if self.message and now < self.message[2]:
            mid, text, _ = self.message
            im = cards.message_card(text)
            return f"msg:{mid}", [cards.to_jpeg(im)], 150
        if self.message and now >= self.message[2]:
            self.message = None
        slots = self._slots(now)
        attention = any(s.state == "attention" for s in self.sessions.values())
        # A session that just finished flashes its card even while others keep working — but a
        # pending 需要你 always wins, it is the only state that needs a human.
        if not attention and self.flash:
            key, frames, until = self.flash
            if now < until:
                return key, frames, 150
            self.flash = None
        if slots:
            sig = tuple(k for k, _, _ in slots)
            rot = float(self.cfg.get("rotation_s", 5))
            if sig != self._rot_sig:
                self._rot_sig, self._rot_idx, self._rot_next = sig, 0, now + rot
            elif len(slots) > 1 and now >= self._rot_next:
                self._rot_idx = (self._rot_idx + 1) % len(slots)
                self._rot_next = now + rot
            idx = min(self._rot_idx, len(slots) - 1)
            key, frames, speed = slots[idx]
            # key from the pixels themselves: identical cards never re-push, and a changed queue
            # bar (a task finished / joined) gets pushed even when the state word is the same
            return f"card:{hashlib.md5(frames[0]).hexdigest()[:12]}", frames, speed
        self._rot_sig = ()
        linger = float(self.cfg["done_linger_s"])
        recent = [s for s in self.sessions.values()
                  if s.state in ("done", "error_interrupted", "error_failed") and now - s.since < linger]
        if recent:
            s = max(recent, key=lambda s: s.since)
            states = [s.state]
            if s.state == "done":
                sub = f"用时 {cards._fmt_duration(s.duration)}" if s.duration else ""
                return f"done:{s.sid}:{int(s.since)}", [cards.to_jpeg(cards.status_card("done", sub, states, ()))], 150
            return f"err:{s.sid}:{int(s.since)}", [cards.to_jpeg(cards.status_card(s.state, "可继续对话", states, ()))], 150
        return f"idle:{dt.strftime('%H:%M')}", [cards.to_jpeg(cards.clock_card(dt))], 150

    # -- periodic tick ---------------------------------------------------------------
    async def tick(self, force: bool = False) -> None:
        now = time.time()
        dt = datetime.now()
        q = self.in_quiet(dt)
        if q != self.quiet:
            self.quiet = q
            level = int(self.cfg["brightness"]["night" if q else "day"])
            log.info("quiet hours %s → brightness %s", "start" if q else "end", level)
            await self.sp.brightness(level)
            await self.sp.screen(not q)
            force = True
        # attention re-chimes
        for s in self.sessions.values():
            if s.state == "attention":
                offsets = [0] + [float(x) for x in self.cfg["attention_repeat_s"]]
                for i, off in enumerate(offsets):
                    if s.chimes == i and now - s.since >= off and i > 0:
                        s.chimes = i + 1
                        self.chime("attention")
        # prune: a session stuck in 工作中 for hours lost its end event (closed app, killed worker);
        # finished sessions only need to survive the linger window
        keep = float(self.cfg.get("session_idle_prune_h", 6.0)) * 3600
        linger = float(self.cfg["done_linger_s"])
        for sid, s in list(self.sessions.items()):
            if s.state == "working" and now - s.since > keep:
                log.info("prune stale session %s (no events for %.1f h)", sid[-8:], (now - s.since) / 3600)
                s.state = "idle"
            elif s.state in ("done", "error_interrupted", "error_failed", "attention_timeout") and now - s.since > max(600.0, linger * 10):
                del self.sessions[sid]
        # long-task cards
        longm = float(self.cfg["long_task_minutes"]) * 60
        working = [s for s in self.sessions.values() if s.state == "working" and s.started]
        if working and not self.quiet:
            oldest = max((now - s.started) for s in working)
            if oldest >= longm and now - self.long_last >= longm:
                self.long_minutes = int(oldest // 60)
                self.long_until = now + float(self.cfg["long_card_s"])
                self.long_last = now
                force = True
        if self.quiet:
            return  # screen is off; nothing to push
        v = self.view(now)
        if v is None:
            return
        key, frames, speed = v
        if force or key != self.sp.shown_key:
            self.push(key, frames, speed, force)


# ───────────────────────── HTTP ─────────────────────────
def make_handler(status: Status, loop: asyncio.AbstractEventLoop, path: str, services: Services):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            pass

        def _json(self, code: int, obj) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _ok(self, fn, *a):
            """Run a service-hub call, mapping ServiceError to 400."""
            try:
                self._json(200, fn(*a))
            except ServiceError as e:
                self._json(400, {"error": str(e)})

        def _mutation_allowed(self) -> bool:
            # /services start/stop launches arbitrary processes: loopback only by default.
            if services.remote_listener and not services.allow_remote:
                self._json(403, {"error": "daemon 监听在非回环地址上：远程 start/stop 需在 config 里显式 "
                                          "services.allow_remote=true"})
                return False
            return True

        def do_GET(self):  # noqa: N802
            if self.path == "/state":
                return self._json(200, {
                    "quiet": status.quiet,
                    "ble_connected": status.sp.d is not None,
                    "shown": status.sp.shown_key,
                    "holds": sorted(status.holds),
                    "player_running": player_running(status.cfg.get("music", {}).get("player_process", "mpv")),
                    "player_process": status.cfg.get("music", {}).get("player_process", "mpv"),
                    "sessions": [{"sid": s.sid, "state": s.state, "kind": s.kind,
                                  "age_s": int(time.time() - s.since), "child": s.child}
                                 for s in status.sessions.values()],
                    "services": services.list(),
                })
            if self.path == "/health":
                return self._json(200, {"ok": True})
            if self.path == "/services":
                return self._json(200, {"services": services.list()})
            self._json(404, {"error": "unknown path"})

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                p = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                return self._json(400, {"error": "bad json"})
            if self.path == path:
                ev = str(p.get("hook_event_name") or "")
                did = str(p.get("delivery_id") or "")
                if did and did in status.seen:
                    return self._json(200, {"dup": True})
                if did:
                    status.seen.append(did)
                if not ev:
                    return self._json(400, {"error": "no hook_event_name"})
                loop.call_soon_threadsafe(status.handle, ev, p)
                return self._json(200, {"ok": True, "event": ev})
            if self.path == "/say":
                loop.call_soon_threadsafe(status.handle, "say", p)
                return self._json(200, {"ok": True})
            if self.path == "/music/hold":
                # {"on": true|false} — an external player (ncm-cli/mpv) is about to stream to the
                # speaker, or has stopped. Optional: the watcher does this automatically.
                on = bool(p.get("on", True))
                loop.call_soon_threadsafe(asyncio.ensure_future, status.hold("manual", on))
                return self._json(200, {"ok": True, "on": on})
            if self.path == "/services/register":
                if not self._mutation_allowed():
                    return
                name = str(p.get("name") or "")
                return self._ok(services.register, name, p)
            m = re.fullmatch(r"/services/([a-z0-9_-]+)/(start|stop|restart)", self.path)
            if m:
                if not self._mutation_allowed():
                    return
                name, action = m.group(1), m.group(2)
                fn = {"start": services.start, "stop": services.stop,
                      "restart": lambda n: (services.stop(n), services.start(n))[1]}[action]
                return self._ok(fn, name)
            self._json(404, {"error": "unknown path"})

        def do_DELETE(self):  # noqa: N802
            m = re.fullmatch(r"/services/([a-z0-9_-]+)", self.path)
            if m:
                if not self._mutation_allowed():
                    return
                return self._ok(services.remove, m.group(1))
            self._json(404, {"error": "unknown path"})
    return H


# ───────────────────────── main ─────────────────────────
async def amain(cfg: dict) -> None:
    speaker = Speaker(cfg["speaker"])
    audio = Audio(cfg)
    status = Status(cfg, speaker, audio)
    services = Services(cfg, str(cfg["listen"].get("host") or "127.0.0.1"))
    await loop_run_in_thread(audio.prepare)
    await loop_run_in_thread(status.prepare)

    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    def _on_signal() -> None:
        log.info("signal received — finishing the current upload, then stopping")
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal)

    class LocalHTTPServer(ThreadingHTTPServer):
        def server_bind(self) -> None:
            # HTTPServer.server_bind() calls socket.getfqdn(host) — a reverse-DNS lookup that can
            # hang for 30 s+ when the resolver is slow; we never need the fqdn.
            socketserver.TCPServer.server_bind(self)
            host, port = self.server_address[:2]
            self.server_name, self.server_port = str(host), port

    httpd = None
    deadline = time.time() + 25
    while httpd is None:
        try:
            httpd = LocalHTTPServer((cfg["listen"]["host"], int(cfg["listen"]["port"])),
                                    make_handler(status, loop, cfg["listen"]["path"], services))
        except OSError as e:
            # `launchctl kickstart -k` starts this process before the old one has finished its
            # graceful shutdown (it waits for an upload); the port frees a moment later.
            if time.time() > deadline:
                raise
            log.info("listen port busy (%s) — retrying", e)
            await asyncio.sleep(1)
    httpd.daemon_threads = True
    # plain daemon thread: an executor thread would keep asyncio.run() waiting on shutdown
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("listening on http://%s:%s%s", cfg["listen"]["host"], cfg["listen"]["port"], cfg["listen"]["path"])

    async def ticker() -> None:
        while True:
            await asyncio.sleep(2)
            try:
                await status.tick()
            except Exception:  # noqa: BLE001
                log.exception("tick failed")

    async def renderer() -> None:
        """Push the current view once per (re)connect; the ticker handles later changes.
        After an audio suspend the panel still shows the last frame, so an unchanged key is
        not re-pushed."""
        while True:
            await speaker.connected.wait()
            await asyncio.sleep(1.5)
            try:
                await status.tick()
            except Exception:  # noqa: BLE001
                log.exception("refresh failed")
            while speaker.connected.is_set():
                await asyncio.sleep(1)

    async def music_watcher() -> None:
        """Follow an external player process (ncm-cli → mpv): hold the BLE link down while it
        streams to the speaker, release it a grace period after it exits."""
        mcfg = cfg.get("music", {})
        if not mcfg.get("auto_hold", True):
            return
        name = str(mcfg.get("player_process", "mpv"))
        held = False
        while True:
            await asyncio.sleep(1.0)
            try:
                running = await loop_run_in_thread(player_running, name)
                if running and not held:
                    held = True
                    await status.hold("auto", True)
                elif not running and held:
                    held = False
                    await status.hold("auto", False)
            except Exception:  # noqa: BLE001
                log.exception("music watcher failed")

    async def services_watchdog() -> None:
        """Revive registered autostart services (this also covers the boot case: ~10 s after the
        daemon starts, anything registered-but-down gets launched)."""
        await asyncio.sleep(8)
        if not services.supervise:
            log.info("service hub: supervision disabled (services.supervise=false) — registry kept, "
                     "%d entr%s untouched", len(services.entries), "y" if len(services.entries) == 1 else "ies")
            return
        if services.entries:
            log.info("service hub: supervising %s", ", ".join(services.entries))
        while True:
            try:
                await loop_run_in_thread(services.supervise_once)
            except Exception:  # noqa: BLE001
                log.exception("services supervise failed")
            await asyncio.sleep(services.check_s)

    tasks = [asyncio.create_task(speaker.run()), asyncio.create_task(ticker()),
             asyncio.create_task(renderer()), asyncio.create_task(music_watcher()),
             asyncio.create_task(services_watchdog())]
    done, _pending = await asyncio.wait([*tasks, asyncio.create_task(stop.wait())],
                                        return_when=asyncio.FIRST_COMPLETED)
    stop.set()
    # free the port first (a kickstart replacement binds it while we finish), then let the
    # current upload complete — a process killed mid-upload can wedge the speaker's BLE UART
    httpd.shutdown()
    try:
        await asyncio.wait_for(speaker.wait_idle(), timeout=15)
    except asyncio.TimeoutError:
        log.warning("upload did not finish in 15 s — stopping anyway")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def loop_run_in_thread(fn, *a):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *a)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    a = ap.parse_args()
    setup_logging()
    cfg = load_config(Path(a.config) if a.config else None)
    log.info("minitoo-status starting (pid %s)", os.getpid())
    try:
        asyncio.run(amain(cfg))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
