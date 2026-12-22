"""Tests of the bridge client against a HomeKit bridge on 127.0.0.1."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
import pytest_asyncio

from ._core import hap, hap_client
from .fake_bridge import BRIDGE_NAME, SETUP_CODE, FakeTadoBridge, Spec, make_controller

LinkState = hap.LinkState
Mode = hap.Mode
TadoBridgeClient = hap.TadoBridgeClient

LIVING = Spec("RU1111111111", "Living room", aid=2)
BEDROOM = Spec("VA2222222222", "Bedroom", aid=3, model="VA02")

FAST = {
    "poll_interval": 0.3,
    "relist_interval": 30.0,
    "watchdog_interval": 0.05,
    "retry_min": 0.05,
    "retry_max": 0.3,
    "confirm_delay": 0.05,
}


async def wait_for(condition: Callable[[], Any], timeout: float = 15.0, what: str = "condition") -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"Timed out while waiting for: {what}")
        await asyncio.sleep(0.02)


class Rig:
    """A fake bridge, a controller and the clients of one test."""

    def __init__(self, directory) -> None:
        self.controller = make_controller()
        self.bridge = FakeTadoBridge(directory, self.controller)
        self.clients: list[Any] = []
        self.saved_pairings: list[dict[str, Any]] = []

    async def pair(self) -> dict[str, Any]:
        device_id = hap.find_bridges(self.controller)[0].device_id
        return await hap.pair_bridge(self.controller, device_id, SETUP_CODE)

    async def client(self, pairing_data: dict[str, Any], **kwargs: Any):
        options = {**FAST, "setup_code": SETUP_CODE, "bridge_name": BRIDGE_NAME, **kwargs}
        client = TadoBridgeClient(
            self.controller, pairing_data, on_pairing_data=self.saved_pairings.append, **options
        )
        self.clients.append(client)
        await client.start()
        return client

    async def close(self) -> None:
        for client in self.clients:
            await client.stop()
        await self.bridge.stop()


@pytest_asyncio.fixture
async def rig(tmp_path) -> AsyncIterator[Rig]:
    rig = Rig(tmp_path)
    yield rig
    await rig.close()


async def connected_client(rig: Rig, specs: list[Spec], **kwargs: Any):
    await rig.bridge.start(specs)
    client = await rig.client(await rig.pair(), **kwargs)
    assert await client.wait_first_result(15) is LinkState.CONNECTED
    return client


def test_setup_code_is_normalized() -> None:
    assert hap_client.normalize_setup_code("03145154") == "031-45-154"
    assert hap_client.normalize_setup_code(" 031-45-154 ") == "031-45-154"
    with pytest.raises(hap_client.SetupCodeError):
        hap_client.normalize_setup_code("1234")


async def test_discovery_shows_the_unpaired_bridge(rig: Rig) -> None:
    await rig.bridge.start([LIVING])
    (found,) = hap.find_bridges(rig.controller)
    assert found.name.startswith(BRIDGE_NAME)
    assert found.paired is False
    assert (found.address, found.port) == ("127.0.0.1", rig.bridge.port)


async def test_reads_thermostats_by_serial_number(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING, BEDROOM])

    assert set(client.thermostats) == {"RU1111111111", "VA2222222222"}
    living = client.thermostats["RU1111111111"]
    assert living.name == "Living room"
    assert living.model == "RU02"
    assert living.available is True
    assert living.current_temperature == 19.5
    assert living.target_temperature == 20.0
    assert living.humidity == 55
    assert living.mode is Mode.AUTO
    assert living.heating is False
    assert living.supported_modes == (Mode.OFF, Mode.HEAT, Mode.AUTO)
    assert (living.min_temperature, living.max_temperature) == (5, 25)
    assert client.bridge.model == "IB01"
    assert client.any_heating is False
    assert hap.find_bridges(rig.controller)[0].paired is True


async def test_commands_reach_the_bridge(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING])
    device = rig.bridge.thermostats["RU1111111111"]

    await client.set_target_temperature("RU1111111111", 21.5)
    await client.set_mode("RU1111111111", Mode.HEAT)

    assert device.writes == [("temperature", 21.5), ("mode", 1)]
    living = client.thermostats["RU1111111111"]
    assert living.target_temperature == 21.5
    assert living.mode is Mode.HEAT

    with pytest.raises(hap.TadoWriteError):
        await client.set_mode("RU1111111111", Mode.COOL)
    with pytest.raises(hap.TadoWriteError):
        await client.set_target_temperature("unknown", 20)


async def test_heating_state_arrives_as_event(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING, BEDROOM], poll_interval=3600)
    changes: list[bool | None] = []
    client.add_listener(lambda: changes.append(client.any_heating))

    rig.bridge.thermostats["VA2222222222"].set_heating(True)
    await wait_for(lambda: client.thermostats["VA2222222222"].heating, what="heating event")

    assert client.thermostats["RU1111111111"].heating is False
    assert client.any_heating is True
    assert changes[-1] is True

    rig.bridge.thermostats["VA2222222222"].set_heating(False)
    await wait_for(lambda: client.any_heating is False, what="heating off event")


async def test_poll_corrects_a_missed_event(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING])

    rig.bridge.thermostats["RU1111111111"].set_heating(True, send_event=False)
    rig.bridge.thermostats["RU1111111111"].set_temperature(18.0, send_event=False)

    await wait_for(lambda: client.thermostats["RU1111111111"].heating, what="poll finds heating")
    assert client.thermostats["RU1111111111"].current_temperature == 18.0


async def test_a_command_is_confirmed_by_a_read(rig: Rig) -> None:
    """The bridge starts to heat after a command and sends no event."""
    client = await connected_client(rig, [LIVING], poll_interval=3600)
    device = rig.bridge.thermostats["RU1111111111"]
    device.target_temperature.setter_callback = lambda _value: device.set_heating(True, send_event=False)

    await client.set_target_temperature("RU1111111111", 24)

    await wait_for(lambda: client.thermostats["RU1111111111"].heating, what="confirming read")


async def test_device_without_radio_contact_is_unavailable(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING, BEDROOM])

    rig.bridge.thermostats["VA2222222222"].unreachable = True
    await wait_for(lambda: not client.thermostats["VA2222222222"].available, what="device unavailable")
    assert client.thermostats["RU1111111111"].available is True
    assert client.connected

    rig.bridge.thermostats["VA2222222222"].unreachable = False
    await wait_for(lambda: client.thermostats["VA2222222222"].available, what="device available")


async def test_power_cycle_keeps_the_pairing(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING])

    await rig.bridge.stop()
    await wait_for(lambda: client.link is LinkState.DISCONNECTED, what="link down")
    assert client.any_heating is None
    assert "RU1111111111" in client.thermostats

    await rig.bridge.start([LIVING])
    rig.bridge.thermostats["RU1111111111"].set_heating(True, send_event=False)
    await wait_for(lambda: client.connected, what="link up")
    await wait_for(lambda: client.thermostats["RU1111111111"].heating, what="state after reconnect")

    assert rig.saved_pairings == []
    assert client.diagnostics()["counters"]["repairs"] == 0
    assert rig.bridge.paired_clients == 1


async def test_reconnects_when_the_bridge_moves_to_another_port(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING])

    await rig.bridge.stop()
    await wait_for(lambda: client.link is LinkState.DISCONNECTED, what="link down")
    rig.bridge.port = rig.bridge.port + 1 if rig.bridge.port < 65000 else rig.bridge.port - 1
    await rig.bridge.start([LIVING])

    await wait_for(lambda: client.connected, what="link up on the new port")
    assert client.diagnostics()["advertised"]["port"] == rig.bridge.port


async def test_restart_with_slow_handover_and_new_accessory_ids(rig: Rig) -> None:
    """After a restart the bridge lists its devices one at a time.

    The configuration number starts below the old one and the devices get
    other accessory ids than before.
    """
    client = await connected_client(rig, [LIVING, BEDROOM])
    old_config = rig.bridge.config_version

    await rig.bridge.stop()
    rig.bridge.set_config_version(0)
    await rig.bridge.start([])
    assert rig.bridge.config_version < old_config

    await wait_for(lambda: client.connected, what="link up")
    await wait_for(
        lambda: not any(t.available for t in client.thermostats.values()), what="devices unavailable"
    )
    assert set(client.thermostats) == {"RU1111111111", "VA2222222222"}
    assert client.any_heating is None

    # The devices return in the other order, so each one gets the id that the
    # other one had.
    bedroom = rig.bridge.add_thermostat(Spec("VA2222222222", "Bedroom", aid=2, model="VA02"))
    bedroom.set_temperature(17.0, send_event=False)
    await wait_for(lambda: client.thermostats["VA2222222222"].available, what="bedroom back")
    assert client.thermostats["RU1111111111"].available is False
    assert client.thermostats["VA2222222222"].aid == 2

    living = rig.bridge.add_thermostat(Spec("RU1111111111", "Living room", aid=3))
    living.set_heating(True, send_event=False)
    await wait_for(lambda: client.thermostats["RU1111111111"].available, what="living room back")
    await wait_for(lambda: client.thermostats["RU1111111111"].heating, what="living room heating")

    assert client.thermostats["VA2222222222"].current_temperature == 17.0
    assert client.thermostats["VA2222222222"].heating is False
    assert client.thermostats["VA2222222222"].name == "Bedroom"

    # A command goes to the device, not to the accessory id it had before.
    await client.set_target_temperature("RU1111111111", 22.0)
    assert living.writes == [("temperature", 22.0)]
    assert bedroom.writes == []

    # Events of the new accessory ids arrive.
    bedroom.set_heating(True)
    await wait_for(lambda: client.thermostats["VA2222222222"].heating, what="event after handover")
    assert rig.saved_pairings == []


async def test_pairs_again_when_the_bridge_forgot_the_pairing(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING])
    first_pairing_id = client.diagnostics()["device_id"]

    await rig.bridge.stop()
    rig.bridge.forget_pairings()
    await rig.bridge.start([LIVING])
    assert rig.bridge.paired_clients == 0

    await wait_for(lambda: client.connected and rig.saved_pairings, what="automatic pairing")

    assert len(rig.saved_pairings) == 1
    assert rig.saved_pairings[0]["AccessoryPairingID"].lower() == first_pairing_id
    assert client.diagnostics()["counters"]["repairs"] == 1
    assert rig.bridge.paired_clients == 1
    assert client.thermostats["RU1111111111"].available is True

    # The new pairing works for commands and events.
    await client.set_target_temperature("RU1111111111", 23.0)
    assert rig.bridge.thermostats["RU1111111111"].writes == [("temperature", 23.0)]
    rig.bridge.thermostats["RU1111111111"].set_heating(True)
    await wait_for(lambda: client.any_heating, what="event on the new pairing")

    # The stored data lets a new client connect without the setup code.
    await client.stop()
    rig.clients.remove(client)
    second = await rig.client(rig.saved_pairings[0], setup_code=None)
    assert await second.wait_first_result(15) is LinkState.CONNECTED


async def test_asks_for_the_setup_code_when_none_is_stored(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING], setup_code=None)

    await rig.bridge.stop()
    rig.bridge.forget_pairings()
    await rig.bridge.start([LIVING])

    await wait_for(lambda: client.link is LinkState.NEEDS_SETUP_CODE, what="needs setup code")
    assert rig.saved_pairings == []

    client.provide_setup_code("03145154")
    await wait_for(lambda: client.connected, what="paired with the provided code")
    assert len(rig.saved_pairings) == 1


async def test_a_wrong_stored_setup_code_is_sent_once(rig: Rig) -> None:
    client = await connected_client(rig, [LIVING], setup_code="111-22-333")

    await rig.bridge.stop()
    rig.bridge.forget_pairings()
    await rig.bridge.start([LIVING])

    await wait_for(lambda: client.link is LinkState.NEEDS_SETUP_CODE, what="needs setup code")
    await asyncio.sleep(1.0)

    assert client.link is LinkState.NEEDS_SETUP_CODE
    assert rig.bridge.failed_pairing_attempts == 1
    assert client.diagnostics()["setup_code_rejected"] is True
    assert rig.saved_pairings == []


async def test_keeps_the_pairing_while_a_paired_bridge_refuses_it(rig: Rig) -> None:
    """The bridge reports that it is paired and refuses the stored pairing.

    This is the state of a bridge that another controller took over, and
    possibly of a bridge that is still starting. The client keeps its pairing
    and connects when the bridge accepts it again.
    """
    client = await connected_client(rig, [LIVING])
    good_state = rig.bridge.snapshot_state()

    # Another controller takes the bridge over.
    await rig.bridge.stop()
    rig.bridge.forget_pairings()
    await rig.bridge.start([LIVING])
    rig.bridge.mdns_enabled = False
    other = make_controller()
    rig.bridge.controller = other
    rig.bridge.mdns_enabled = True
    rig.bridge.announce()
    await hap.pair_bridge(other, hap.find_bridges(other)[0].device_id, SETUP_CODE, alias="other")
    rig.bridge.controller = rig.controller
    rig.bridge.announce()

    await wait_for(lambda: client.link is LinkState.REJECTED, what="rejected")
    await asyncio.sleep(0.5)
    assert client.link is LinkState.REJECTED
    assert rig.saved_pairings == []
    assert rig.bridge.paired_clients == 1

    # The bridge returns to the state in which it knows the client.
    await rig.bridge.stop()
    rig.bridge.restore_state(good_state)
    await rig.bridge.start([LIVING])

    await wait_for(lambda: client.connected, what="accepted again")
    assert rig.saved_pairings == []
    assert client.diagnostics()["counters"]["repairs"] == 0


async def test_start_while_the_bridge_is_off(rig: Rig) -> None:
    await rig.bridge.start([LIVING])
    pairing_data = await rig.pair()
    await rig.bridge.stop()

    client = await rig.client(pairing_data)
    assert await client.wait_first_result(20) is LinkState.DISCONNECTED
    assert client.thermostats == {}

    await rig.bridge.start([LIVING])
    await wait_for(lambda: client.connected, what="link up")
    assert set(client.thermostats) == {"RU1111111111"}
