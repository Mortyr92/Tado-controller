"""The integration on the zeroconf component of Home Assistant itself.

The other Home Assistant tests give the integration a controller that the
test feeds. Here the controller is the one that the integration makes, on the
mDNS browser of Home Assistant, and the bridge advertises over real mDNS.

These tests must run before any test that mocks zeroconf. Home Assistant
replaces the constructor of the Zeroconf class for the whole process, so after
a test with a mock every new Zeroconf() is that mock. The name of this file
puts it before test_integration.py.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("homeassistant")

import zeroconf  # noqa: E402
from aiohomekit.controller.ip.controller import IpController  # noqa: E402
from homeassistant import loader  # noqa: E402
from homeassistant.config_entries import SOURCE_ZEROCONF, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

from custom_components.tado_lan import hub as hub_module  # noqa: E402
from custom_components.tado_lan.const import CONF_SETUP_CODE, CONF_STORE_SETUP_CODE, DOMAIN  # noqa: E402

from .fake_bridge import SETUP_CODE, FakeTadoBridge, Spec  # noqa: E402


@pytest.fixture(autouse=True)
def _real_zeroconf(enable_custom_integrations):
    if getattr(zeroconf.Zeroconf.__new__, "__name__", "") == "new_zeroconf_new":
        pytest.skip("an earlier test replaced the Zeroconf class; run this file on its own")


async def test_setup_on_the_zeroconf_of_home_assistant(hass: HomeAssistant, tmp_path) -> None:
    """mDNS, the discovery of Home Assistant, the config flow and the entities.

    One test only: a process can hold one real zeroconf instance of Home
    Assistant.
    """
    # Real mDNS shows every device on the network of this machine. Keep the
    # matchers that Home Assistant read from the manifest of this integration
    # and drop all others, so no other integration starts a flow. Home
    # Assistant also gives a HomeKit device with a model "tado ..." to its
    # cloud integration tado, which is not installed here.
    matchers = {
        service_type: [matcher for matcher in entries if matcher["domain"] == DOMAIN]
        for service_type, entries in (await loader.async_get_zeroconf(hass)).items()
    }
    matchers = {service_type: entries for service_type, entries in matchers.items() if entries}
    assert matchers == {
        "_hap._tcp.local.": [
            {"domain": DOMAIN, "properties": {"md": "tado*"}},
            {"domain": DOMAIN, "properties": {"md": "ac02*"}},
        ]
    }
    with (
        patch("homeassistant.components.zeroconf.async_get_zeroconf", AsyncMock(return_value=matchers)),
        patch("homeassistant.components.zeroconf.async_get_homekit", AsyncMock(return_value={})),
    ):
        assert await async_setup_component(hass, "zeroconf", {})
        await hass.async_block_till_done()

    controller = await hub_module.async_get_controller(hass)
    assert isinstance(controller, IpController)
    assert "_hap._tcp.local." in controller._browser.types
    assert await hub_module.async_get_controller(hass) is controller

    def discovery_flows() -> list:
        return [
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"]["source"] == SOURCE_ZEROCONF
        ]

    bridge = FakeTadoBridge(tmp_path, None, real_mdns=True)
    try:
        await bridge.start([Spec("RU1111111111", "Living room", aid=2)])
        device_id = bridge.driver.state.mac.lower()
        for _ in range(500):
            if discovery_flows() and device_id in controller.discoveries:
                break
            await asyncio.sleep(0.02)
        if device_id not in controller.discoveries:
            pytest.skip("multicast DNS does not work on this machine")
        assert discovery_flows(), "Home Assistant did not offer the bridge as discovered"

        (flow,) = discovery_flows()
        assert flow["step_id"] == "pair"
        assert flow["context"]["unique_id"] == device_id
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_SETUP_CODE: SETUP_CODE, CONF_STORE_SETUP_CODE: True}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        entry = result["result"]
        assert entry.state is ConfigEntryState.LOADED
        assert entry.unique_id == device_id
        climate = er.async_get(hass).async_get_entity_id("climate", DOMAIN, "RU1111111111")
        assert climate is not None
        assert hass.states.get(climate).state == "auto"
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await bridge.stop()
        await hass.async_stop()
