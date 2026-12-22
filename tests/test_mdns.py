"""The client with real mDNS: a zeroconf browser feeds the aiohomekit controller.

This is the discovery path that Home Assistant uses. The other tests hand the
advertisements to the controller directly. The test is skipped where multicast
does not work. It is also skipped with Home Assistant installed: Home
Assistant makes every new Zeroconf() its own instance, and test_ha_zeroconf.py
covers mDNS there.
"""

from __future__ import annotations

import asyncio
import sys

import pytest
from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ip.controller import IpController
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

from ._core import hap
from .fake_bridge import SETUP_CODE, FakeTadoBridge, Spec
from .test_client import FAST, wait_for

LIVING = Spec("RU1111111111", "Living room", aid=2)


async def test_discovery_pairing_and_power_cycle_over_mdns(tmp_path) -> None:
    if "pytest_socket" in sys.modules:
        pytest.skip("with Home Assistant installed, test_ha_zeroconf.py covers mDNS")
    async_zeroconf = AsyncZeroconf()
    browser = AsyncServiceBrowser(async_zeroconf.zeroconf, ["_hap._tcp.local."], handlers=[lambda **_: None])
    controller = IpController(char_cache=CharacteristicCacheMemory(), zeroconf_instance=async_zeroconf)
    await controller.async_start()
    bridge = FakeTadoBridge(tmp_path, None, real_mdns=True)
    client = None
    try:
        await bridge.start([LIVING])
        device_id = bridge.driver.state.mac.lower()
        try:
            await wait_for(lambda: device_id in controller.discoveries, timeout=8, what="mDNS discovery")
        except AssertionError:
            pytest.skip("multicast DNS does not work on this machine")

        (found,) = [b for b in hap.find_bridges(controller) if b.device_id == device_id]
        assert found.paired is False
        pairing = await hap.pair_bridge(controller, device_id, SETUP_CODE)

        saved: list[dict] = []
        client = hap.TadoBridgeClient(
            controller,
            pairing,
            setup_code=SETUP_CODE,
            bridge_name=found.name,
            on_pairing_data=saved.append,
            **FAST,
        )
        await client.start()
        assert await client.wait_first_result(15) is hap.LinkState.CONNECTED
        assert client.thermostats["RU1111111111"].current_temperature == 19.5
        await wait_for(lambda: client.diagnostics()["advertised"]["paired"], what="paired advertisement")

        # Power cut in which the bridge loses the pairing.
        await bridge.stop()
        await wait_for(lambda: client.link is hap.LinkState.DISCONNECTED, what="link down")
        bridge.forget_pairings()
        await bridge.start([LIVING])

        await wait_for(lambda: client.connected and saved, timeout=40, what="automatic pairing over mDNS")
        assert client.diagnostics()["counters"]["repairs"] == 1
        assert bridge.paired_clients == 1
    finally:
        if client is not None:
            await client.stop()
        await bridge.stop()
        await controller.async_stop()
        await browser.async_cancel()
        await async_zeroconf.async_close()
        await asyncio.sleep(0)
