"""Watch what a tado bridge advertises on the local network.

The bridge announces its HomeKit server with mDNS. The announcement tells
whether the bridge has a pairing, and it changes when the list of devices
changes. Run this tool, cut the power of the bridge, restore it, and read what
the bridge does. Then you know why the connection was lost.

    pip install zeroconf
    python tools/tado_probe.py            # watch until Ctrl+C
    python tools/tado_probe.py --seconds 20
    python tools/tado_probe.py --all      # every HomeKit accessory, not only tado

The tool only listens. It does not pair and it changes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt

from zeroconf import IPVersion, ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

HAP_TYPE = "_hap._tcp.local."


def describe(info: AsyncServiceInfo) -> dict[str, str]:
    props = {key.lower(): value for key, value in info.decoded_properties.items() if value is not None}
    status = int(props.get("sf", "0") or 0)
    return {
        "name": info.name.removesuffix(f".{HAP_TYPE}"),
        "model": props.get("md", "?"),
        "id": props.get("id", "?"),
        "address": ", ".join(str(a) for a in info.ip_addresses_by_version(IPVersion.All)) or "?",
        "port": str(info.port),
        "pairing": "NOT PAIRED (accepts a new pairing)" if status & 1 else "paired",
        "config number c#": props.get("c#", "?"),
        "state number s#": props.get("s#", "?"),
    }


def is_tado(desc: dict[str, str]) -> bool:
    return desc["model"].lower().startswith("tado") or "tado" in desc["name"].lower()


class Probe:
    def __init__(self, show_all: bool) -> None:
        self.show_all = show_all
        self.last: dict[str, dict[str, str]] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def on_change(self, zeroconf: Zeroconf, service_type: str, name: str, state_change: ServiceStateChange) -> None:
        if state_change is ServiceStateChange.Removed:
            if name in self.last:
                self.report(name, None)
            return
        task = asyncio.ensure_future(self.resolve(zeroconf, service_type, name))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def resolve(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        info = AsyncServiceInfo(service_type, name)
        if not await info.async_request(zeroconf, 3000):
            return
        desc = describe(info)
        if self.show_all or is_tado(desc):
            self.report(name, desc)

    def report(self, name: str, desc: dict[str, str] | None) -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        old = self.last.get(name)
        if desc is None:
            print(f"[{stamp}] GONE     {old['name'] if old else name}")
            self.last.pop(name, None)
            return
        if old is None:
            print(f"[{stamp}] FOUND    {desc['name']}")
            for key, value in desc.items():
                if key != "name":
                    print(f"             {key:<17} {value}")
        else:
            changes = {key: (old[key], value) for key, value in desc.items() if old[key] != value}
            if not changes:
                return
            print(f"[{stamp}] CHANGED  {desc['name']}")
            for key, (before, after) in changes.items():
                print(f"             {key:<17} {before}  ->  {after}")
        self.last[name] = desc


async def run(seconds: float | None, show_all: bool) -> int:
    probe = Probe(show_all)
    async_zeroconf = AsyncZeroconf()
    browser = AsyncServiceBrowser(async_zeroconf.zeroconf, [HAP_TYPE], handlers=[probe.on_change])
    what = "HomeKit accessories" if show_all else "tado bridges"
    print(f"Listening for {what} on the local network. Press Ctrl+C to stop.")
    try:
        await asyncio.sleep(seconds if seconds is not None else 10**9)
    except asyncio.CancelledError:
        pass
    finally:
        await browser.async_cancel()
        await async_zeroconf.async_close()
    if not probe.last:
        print(f"No {what} seen. Is this computer in the same network as the bridge?")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=None, help="stop after this time")
    parser.add_argument("--all", action="store_true", help="show every HomeKit accessory")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.seconds, args.all))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
