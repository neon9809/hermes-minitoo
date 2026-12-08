#!/usr/bin/env python3
"""gatt_dump.py — connect to a BLE device and dump every service / characteristic / descriptor.

Usage: python gatt_dump.py <MAC|Divoom> [notify_seconds]
  MAC may be an address; the word "Divoom" auto-discovers the first device whose name starts with it.
Reads every readable characteristic, subscribes to every notify/indicate characteristic and prints
whatever the device pushes during the wait window.
"""
import asyncio
import sys
import time

from bleak import BleakClient


def hx(b: bytes) -> str:
    if not b:
        return "<empty>"
    return f"{len(b)}B hex={b.hex()} ascii=" + "".join(chr(c) if 32 <= c < 127 else "." for c in b)


async def resolve(target: str) -> tuple[str, str]:
    if target.lower().startswith("divoom"):
        from minitoo import discover
        found = await discover()
        if not found:
            sys.exit("no Divoom device found")
        return found
    return target, ""


async def main(target: str, wait_s: float) -> None:
    mac, name = await resolve(target)
    t0 = time.time()
    notifies = []
    async with BleakClient(mac, timeout=25.0) as client:
        try:
            await client._backend._acquire_mtu()
        except Exception:  # noqa: BLE001
            pass
        print(f"CONNECTED {mac} {name} in {time.time()-t0:.1f}s  mtu={client.mtu_size}")
        for svc in client.services:
            print(f"\n[SERVICE] {svc.uuid}  handle=0x{svc.handle:04x}  \"{svc.description}\"")
            for ch in svc.characteristics:
                props = ",".join(p.upper() for p in ch.properties)
                print(f"  [CHAR ] {ch.uuid}  handle=0x{ch.handle:04x}  props={props}  \"{ch.description}\"")
                if any("notify" in p or "indicate" in p for p in ch.properties):
                    notifies.append(ch)
                if any("read" in p for p in ch.properties):
                    try:
                        print(f"           READ  -> {hx(await client.read_gatt_char(ch))}")
                    except Exception as e:  # noqa: BLE001
                        print(f"           READ  -> ERR {type(e).__name__}: {e}")
                for d in ch.descriptors:
                    line = f"           [DESC ] {d.uuid} handle=0x{d.handle:04x}"
                    try:
                        line += f" -> {hx(await client.read_gatt_descriptor(d))}"
                    except Exception as e:  # noqa: BLE001
                        line += f" -> ERR {type(e).__name__}"
                    print(line)
        print(f"\n=== subscribing to {len(notifies)} notifying characteristics for {wait_s:.0f}s ===")
        for ch in notifies:
            def mk(ch=ch):
                def cb(_, data: bytearray):
                    print(f"  [{time.time()-t0:7.2f}s] NOTIFY 0x{ch.handle:04x}: {hx(bytes(data))}")
                return cb
            try:
                await client.start_notify(ch, mk())
            except Exception as e:  # noqa: BLE001
                print(f"  subscribe ERR 0x{ch.handle:04x}: {e}")
        await asyncio.sleep(wait_s)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Divoom", float(sys.argv[2]) if len(sys.argv) > 2 else 6.0))
