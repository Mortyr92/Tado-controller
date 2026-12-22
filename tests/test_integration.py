"""Tests of the Home Assistant integration against a HomeKit bridge on 127.0.0.1.

They need the Home Assistant test plugin and do not run without it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import patch

import pytest

pytest.importorskip("homeassistant")

import pytest_asyncio  # noqa: E402
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er, issue_registry as ir  # noqa: E402
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.tado_lan import hub as hub_module  # noqa: E402
from custom_components.tado_lan.const import (  # noqa: E402
    CONF_BRIDGE_NAME,
    CONF_PAIRING,
    CONF_POLL_INTERVAL,
    CONF_SETUP_CODE,
    CONF_STORE_SETUP_CODE,
    DOMAIN,
)
from custom_components.tado_lan.diagnostics import async_get_config_entry_diagnostics  # noqa: E402
from custom_components.tado_lan.hap import TadoBridgeClient, find_bridges, pair_bridge  # noqa: E402

from .fake_bridge import SETUP_CODE, FakeTadoBridge, Spec, make_controller  # noqa: E402

LIVING = Spec("RU1111111111", "Living room", aid=2)
BEDROOM = Spec("VA2222222222", "Bedroom", aid=3, model="VA02")

FAST = {
    "relist_interval": 30.0,
    "watchdog_interval": 0.05,
    "retry_min": 0.05,
    "retry_max": 0.3,
    "confirm_delay": 0.05,
}


def fast_client(*args: Any, **kwargs: Any) -> TadoBridgeClient:
    kwargs.update(FAST)
    kwargs["poll_interval"] = min(kwargs.get("poll_interval", 60), 0.3)
    return TadoBridgeClient(*args, **kwargs)


async def wait_for(
    hass: HomeAssistant, condition: Callable[[], Any], timeout: float = 20.0, what: str = "condition"
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"Timed out while waiting for: {what}")
        await asyncio.sleep(0.02)
    await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def _integration(enable_custom_integrations, mock_async_zeroconf):
    """Load the integration from this repository, without real mDNS."""
    with patch.object(hub_module, "TadoBridgeClient", fast_client):
        yield


@pytest_asyncio.fixture
async def bridge(hass: HomeAssistant, tmp_path) -> AsyncIterator[FakeTadoBridge]:
    controller = make_controller()
    hass.data[hub_module._DATA_CONTROLLER] = controller
    bridge = FakeTadoBridge(tmp_path, controller)
    yield bridge
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await bridge.stop()


async def paired_entry(
    hass: HomeAssistant, bridge: FakeTadoBridge, specs: list[Spec], *, store_code: bool = True
) -> MockConfigEntry:
    """Start the bridge, pair with it and load a config entry."""
    await bridge.start(specs)
    found = find_bridges(bridge.controller)[0]
    pairing = await pair_bridge(bridge.controller, found.device_id, SETUP_CODE)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=found.name,
        unique_id=found.device_id,
        data={
            CONF_PAIRING: pairing,
            CONF_BRIDGE_NAME: found.name,
            CONF_SETUP_CODE: SETUP_CODE if store_code else None,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert found is not None, f"no {platform} entity with unique id {unique_id}"
    return found


def state_of(hass: HomeAssistant, platform: str, unique_id: str):
    state = hass.states.get(entity_id(hass, platform, unique_id))
    assert state is not None
    return state


# ---------------------------------------------------------------- config flow


async def test_user_flow_pairs_and_creates_entities(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await bridge.start([LIVING, BEDROOM])
    device_id = find_bridges(bridge.controller)[0].device_id

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"bridge": device_id, CONF_SETUP_CODE: "11122333", CONF_STORE_SETUP_CODE: True},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_setup_code"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"bridge": device_id, CONF_SETUP_CODE: "03145154", CONF_STORE_SETUP_CODE: True},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    entry = result["result"]
    assert entry.unique_id == device_id
    assert entry.data[CONF_SETUP_CODE] == SETUP_CODE
    assert entry.data[CONF_PAIRING]["AccessoryPairingID"].lower() == device_id
    assert entry.state is ConfigEntryState.LOADED
    assert bridge.paired_clients == 1

    climate = state_of(hass, "climate", "RU1111111111")
    assert climate.state == "auto"
    assert climate.attributes["current_temperature"] == 19.5
    assert climate.attributes["temperature"] == 20.0
    assert climate.attributes["current_humidity"] == 55
    assert climate.attributes["hvac_action"] == "idle"
    assert climate.attributes["hvac_modes"] == ["off", "heat", "auto"]
    assert (climate.attributes["min_temp"], climate.attributes["max_temp"]) == (5, 25)
    assert state_of(hass, "binary_sensor", "RU1111111111-heating").state == "off"
    assert float(state_of(hass, "sensor", "VA2222222222-temperature").state) == 19.5
    assert float(state_of(hass, "sensor", "VA2222222222-humidity").state) == 55
    assert state_of(hass, "binary_sensor", f"{entry.entry_id}-heat_demand").state == "off"
    assert state_of(hass, "binary_sensor", f"{entry.entry_id}-connection").state == "on"
    assert state_of(hass, "sensor", f"{entry.entry_id}-link").state == "connected"


async def test_user_flow_without_storing_the_code(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await bridge.start([LIVING])
    device_id = find_bridges(bridge.controller)[0].device_id

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"bridge": device_id, CONF_SETUP_CODE: SETUP_CODE, CONF_STORE_SETUP_CODE: False},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data[CONF_SETUP_CODE] is None


async def test_user_flow_reports_a_malformed_code(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await bridge.start([LIVING])
    device_id = find_bridges(bridge.controller)[0].device_id

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bridge": device_id, CONF_SETUP_CODE: "1234", CONF_STORE_SETUP_CODE: True}
    )

    assert result["errors"] == {"base": "invalid_setup_code"}
    assert bridge.failed_pairing_attempts == 0


async def test_user_flow_reports_a_bridge_that_another_controller_holds(
    hass: HomeAssistant, bridge: FakeTadoBridge
) -> None:
    await bridge.start([LIVING])
    device_id = find_bridges(bridge.controller)[0].device_id
    await pair_bridge(bridge.controller, device_id, SETUP_CODE, alias="other")

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bridge": device_id, CONF_SETUP_CODE: SETUP_CODE, CONF_STORE_SETUP_CODE: True}
    )

    assert result["errors"] == {"base": "already_paired"}


async def test_user_flow_aborts_without_a_bridge(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_bridges"


async def test_zeroconf_flow(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await bridge.start([LIVING])
    found = find_bridges(bridge.controller)[0]
    discovery = ZeroconfServiceInfo(
        ip_address="127.0.0.1",
        ip_addresses=["127.0.0.1"],
        hostname="tado.local.",
        name=f"{found.name}._hap._tcp.local.",
        port=found.port,
        properties={"id": found.device_id.upper(), "md": "tado Internet Bridge", "sf": "1"},
        type="_hap._tcp.local.",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=discovery
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SETUP_CODE: SETUP_CODE, CONF_STORE_SETUP_CODE: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == found.name
    assert result["result"].unique_id == found.device_id
    await hass.async_block_till_done()

    # The same bridge is not offered a second time.
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=discovery
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow_sets_the_poll_interval(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING])

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_POLL_INTERVAL: 120})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert entry.options == {CONF_POLL_INTERVAL: 120}
    assert entry.state is ConfigEntryState.LOADED
    await wait_for(hass, lambda: entry.runtime_data.client.connected, what="connected after reload")


# -------------------------------------------------------------------- control


async def test_services_reach_the_bridge(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await paired_entry(hass, bridge, [LIVING])
    device = bridge.thermostats["RU1111111111"]
    climate = entity_id(hass, "climate", "RU1111111111")

    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": climate, "temperature": 21.5}, blocking=True
    )
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": climate, "hvac_mode": "heat"}, blocking=True
    )
    await hass.services.async_call("climate", "turn_off", {"entity_id": climate}, blocking=True)
    await hass.async_block_till_done()

    assert device.writes == [("temperature", 21.5), ("mode", 1), ("mode", 0)]
    state = hass.states.get(climate)
    assert state.state == "off"
    assert state.attributes["temperature"] == 21.5
    assert state.attributes["hvac_action"] == "off"


async def test_heating_state_follows_the_bridge(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING, BEDROOM])
    heating = entity_id(hass, "binary_sensor", "VA2222222222-heating")
    demand = entity_id(hass, "binary_sensor", f"{entry.entry_id}-heat_demand")
    climate = entity_id(hass, "climate", "VA2222222222")

    bridge.thermostats["VA2222222222"].set_heating(True)
    await wait_for(hass, lambda: hass.states.get(heating).state == "on", what="heating on")

    assert hass.states.get(climate).attributes["hvac_action"] == "heating"
    assert hass.states.get(demand).state == "on"
    assert hass.states.get(demand).attributes["heating"] == ["Bedroom"]
    assert state_of(hass, "binary_sensor", "RU1111111111-heating").state == "off"

    # A change without an event is found by the read.
    bridge.thermostats["VA2222222222"].set_heating(False, send_event=False)
    await wait_for(hass, lambda: hass.states.get(heating).state == "off", what="heating off")
    assert hass.states.get(demand).state == "off"
    assert hass.states.get(climate).attributes["hvac_action"] == "idle"


async def test_a_refused_command_is_an_error(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    await paired_entry(hass, bridge, [LIVING])
    climate = entity_id(hass, "climate", "RU1111111111")

    def refuse(_value: float) -> None:
        raise ConnectionError("no radio contact with the device")

    bridge.thermostats["RU1111111111"].target_temperature.setter_callback = refuse

    with pytest.raises(HomeAssistantError, match="refused"):
        await hass.services.async_call(
            "climate", "set_temperature", {"entity_id": climate, "temperature": 21.5}, blocking=True
        )
    assert hass.states.get(climate).attributes["temperature"] == 20.0


# ----------------------------------------------------------------- power cuts


async def test_power_cut_keeps_entry_and_entities(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING, BEDROOM])
    stored_pairing = dict(entry.data[CONF_PAIRING])
    entity_ids = {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    climate = entity_id(hass, "climate", "RU1111111111")
    demand = entity_id(hass, "binary_sensor", f"{entry.entry_id}-heat_demand")
    link = entity_id(hass, "sensor", f"{entry.entry_id}-link")

    await bridge.stop()
    await wait_for(hass, lambda: hass.states.get(climate).state == "unavailable", what="unavailable")
    assert hass.states.get(demand).state == "unavailable"
    assert hass.states.get(link).state == "disconnected"

    # The bridge starts without its devices; they return one at a time with
    # other accessory ids.
    bridge.set_config_version(0)
    await bridge.start([])
    await wait_for(hass, lambda: hass.states.get(link).state == "connected", what="connected")
    assert hass.states.get(climate).state == "unavailable"

    bridge.add_thermostat(Spec("VA2222222222", "Bedroom", aid=2, model="VA02"))
    living = bridge.add_thermostat(Spec("RU1111111111", "Living room", aid=3))
    living.set_heating(True, send_event=False)
    await wait_for(hass, lambda: hass.states.get(climate).state == "auto", what="living room back")
    await wait_for(hass, lambda: hass.states.get(demand).state == "on", what="heat demand")

    assert hass.states.get(climate).attributes["hvac_action"] == "heating"
    assert state_of(hass, "climate", "VA2222222222").attributes["hvac_action"] == "idle"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_PAIRING] == stored_pairing
    after = {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert after == entity_ids
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_pairs_again_by_itself_and_stores_the_pairing(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING])
    old_pairing = dict(entry.data[CONF_PAIRING])
    climate = entity_id(hass, "climate", "RU1111111111")
    link = entity_id(hass, "sensor", f"{entry.entry_id}-link")

    await bridge.stop()
    bridge.forget_pairings()
    await bridge.start([LIVING])

    await wait_for(
        hass, lambda: entry.data[CONF_PAIRING] != old_pairing, timeout=40, what="new pairing stored"
    )
    await wait_for(hass, lambda: hass.states.get(climate).state == "auto", what="entity back")

    assert bridge.paired_clients == 1
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_SETUP_CODE] == SETUP_CODE
    assert entry.data[CONF_PAIRING]["iOSDeviceLTSK"] != old_pairing["iOSDeviceLTSK"]
    assert hass.states.get(link).attributes["automatic_pairings"] == 1
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # The stored pairing is the one that works after a restart of Home Assistant.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(climate).state == "auto"
    assert hass.states.get(link).attributes["automatic_pairings"] == 0


async def test_asks_for_the_code_when_it_is_not_stored(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING], store_code=False)
    climate = entity_id(hass, "climate", "RU1111111111")

    await bridge.stop()
    bridge.forget_pairings()
    await bridge.start([LIVING])

    def reauth_flows() -> list[Any]:
        return [
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"]["source"] == SOURCE_REAUTH
        ]

    await wait_for(hass, reauth_flows, timeout=40, what="reauth flow")
    (flow,) = reauth_flows()
    assert flow["step_id"] == "reauth_confirm"
    assert hass.states.get(climate).state == "unavailable"

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SETUP_CODE: "111-22-333", CONF_STORE_SETUP_CODE: True}
    )
    assert result["errors"] == {"base": "wrong_setup_code"}
    assert entry.data[CONF_SETUP_CODE] is None

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_SETUP_CODE: SETUP_CODE, CONF_STORE_SETUP_CODE: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()

    assert entry.data[CONF_SETUP_CODE] == SETUP_CODE
    assert hass.states.get(climate).state == "auto"
    assert bridge.paired_clients == 1


async def test_entry_loads_while_the_bridge_is_off(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    """Home Assistant and the bridge start together after a power cut."""
    await bridge.start([LIVING])
    found = find_bridges(bridge.controller)[0]
    pairing = await pair_bridge(bridge.controller, found.device_id, SETUP_CODE)
    await bridge.stop()

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=found.name,
        unique_id=found.device_id,
        data={CONF_PAIRING: pairing, CONF_BRIDGE_NAME: found.name, CONF_SETUP_CODE: SETUP_CODE},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert state_of(hass, "sensor", f"{entry.entry_id}-link").state == "disconnected"
    assert er.async_get(hass).async_get_entity_id("climate", DOMAIN, "RU1111111111") is None

    await bridge.start([LIVING])
    await wait_for(
        hass,
        lambda: er.async_get(hass).async_get_entity_id("climate", DOMAIN, "RU1111111111"),
        what="entity created",
    )
    assert state_of(hass, "climate", "RU1111111111").state == "auto"


async def test_refusal_by_a_paired_bridge_raises_an_issue(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    with patch.object(hub_module, "REJECTED_ISSUE_DELAY", 0.2):
        entry = await paired_entry(hass, bridge, [LIVING])
        good_state = bridge.snapshot_state()
        issue_id = f"bridge_rejects_pairing_{entry.entry_id}"
        link = entity_id(hass, "sensor", f"{entry.entry_id}-link")

        # Another controller takes the bridge over.
        await bridge.stop()
        bridge.forget_pairings()
        bridge.mdns_enabled = False
        await bridge.start([LIVING])
        other = make_controller()
        bridge.controller = other
        bridge.mdns_enabled = True
        bridge.announce()
        await pair_bridge(other, find_bridges(other)[0].device_id, SETUP_CODE, alias="other")
        bridge.controller = hass.data[hub_module._DATA_CONTROLLER]
        bridge.announce()

        await wait_for(hass, lambda: hass.states.get(link).state == "rejected", timeout=40, what="rejected")
        await wait_for(
            hass, lambda: ir.async_get(hass).async_get_issue(DOMAIN, issue_id), what="repair issue"
        )
        assert entry.data[CONF_PAIRING]["AccessoryPairingID"].lower() == entry.unique_id
        assert bridge.paired_clients == 1

        await bridge.stop()
        bridge.restore_state(good_state)
        await bridge.start([LIVING])
        await wait_for(hass, lambda: hass.states.get(link).state == "connected", timeout=40, what="connected")
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


# ------------------------------------------------------------------ lifecycle


async def test_removing_the_entry_frees_the_bridge(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING])
    assert bridge.paired_clients == 1

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert bridge.paired_clients == 0
    assert find_bridges(bridge.controller)[0].paired is False


async def test_diagnostics_hold_no_secret(hass: HomeAssistant, bridge: FakeTadoBridge) -> None:
    entry = await paired_entry(hass, bridge, [LIVING])

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    dump = json.dumps(diagnostics)

    assert diagnostics["client"]["link"] == "connected"
    assert diagnostics["client"]["thermostats"]["RU1111111111"]["values"]["current_temperature"] == 19.5
    assert SETUP_CODE not in dump
    for secret in ("iOSDeviceLTSK", "iOSDeviceLTPK", "AccessoryLTPK"):
        assert entry.data[CONF_PAIRING][secret] not in dump
