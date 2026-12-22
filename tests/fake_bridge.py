"""A HomeKit bridge on 127.0.0.1 that behaves like a tado Internet Bridge.

It is a real HomeKit accessory server (HAP-python): the client under test
pairs, encrypts and talks to it over TCP. mDNS is not used. The bridge hands
each advertisement straight to the aiohomekit controller of the test, so the
tests do not depend on multicast or on the firewall of the machine.

The values of the thermostats are invented. Nothing here was captured from a
real tado bridge.
"""

from __future__ import annotations

import asyncio
import json
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ip.controller import IpController
from pyhap.accessory import Accessory, Bridge
from pyhap.accessory_driver import AccessoryDriver

SETUP_CODE = "031-45-154"
BRIDGE_NAME = "tado Internet Bridge"


class OfflineIpController(IpController):
    """An aiohomekit IP controller that gets its mDNS records from the test."""

    async def async_start(self):
        return self

    async def async_stop(self):
        self._running = False


def make_controller() -> OfflineIpController:
    return OfflineIpController(char_cache=CharacteristicCacheMemory(), zeroconf_instance=None)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@dataclass(frozen=True)
class Spec:
    """A thermostat that the bridge exposes."""

    serial: str
    name: str
    aid: int | None = None
    model: str = "RU02"


class FakeThermostat:
    def __init__(self, driver: AccessoryDriver, spec: Spec) -> None:
        self.spec = spec
        self.writes: list[tuple[str, Any]] = []
        self.unreachable = False

        acc = Accessory(driver, spec.name, aid=spec.aid)
        acc.set_info_service(
            firmware_revision="54.20",
            manufacturer="tado",
            model=spec.model,
            serial_number=spec.serial,
        )
        service = acc.add_preload_service("Thermostat", chars=["CurrentRelativeHumidity"])
        self.current_state = service.configure_char(
            "CurrentHeatingCoolingState", value=0, valid_values={"Off": 0, "Heat": 1}
        )
        self.target_state = service.configure_char(
            "TargetHeatingCoolingState",
            value=3,
            valid_values={"Off": 0, "Heat": 1, "Auto": 3},
            setter_callback=lambda value: self.writes.append(("mode", value)),
        )
        self.current_temperature = service.configure_char("CurrentTemperature", value=19.5)
        self.current_temperature.getter_callback = self._read_temperature
        self.target_temperature = service.configure_char(
            "TargetTemperature",
            value=20.0,
            properties={"minValue": 5, "maxValue": 25, "minStep": 0.1},
            setter_callback=lambda value: self.writes.append(("temperature", value)),
        )
        self.humidity = service.configure_char("CurrentRelativeHumidity", value=55)
        self.accessory = acc

    def _read_temperature(self) -> float:
        if self.unreachable:
            raise ConnectionError("no radio contact with the device")
        return self.current_temperature.value

    def set_heating(self, heating: bool, *, send_event: bool = True) -> None:
        self.current_state.set_value(1 if heating else 0, should_notify=send_event)

    def set_temperature(self, value: float, *, send_event: bool = True) -> None:
        self.current_temperature.set_value(value, should_notify=send_event)


class FakeTadoBridge:
    def __init__(
        self,
        directory: Path,
        controller: IpController | None,
        *,
        setup_code: str = SETUP_CODE,
        real_mdns: bool = False,
    ) -> None:
        self.persist_file = Path(directory) / "bridge.state"
        self.controller = controller
        self.real_mdns = real_mdns
        self.setup_code = setup_code
        self.port = _free_port()
        self.mdns_enabled = True
        self.driver: AccessoryDriver | None = None
        self.bridge: Bridge | None = None
        self.thermostats: dict[str, FakeThermostat] = {}

    # ------------------------------------------------------------- power

    async def start(self, specs: list[Spec] | None = None) -> None:
        assert self.driver is None, "the bridge is already running"
        driver = AccessoryDriver(
            address="127.0.0.1",
            port=self.port,
            persist_file=str(self.persist_file),
            pincode=self.setup_code.encode(),
            async_zeroconf_instance=None if self.real_mdns else _Advertiser(self),
            loop=asyncio.get_running_loop(),
        )
        bridge = Bridge(driver, BRIDGE_NAME)
        bridge.set_info_service(
            firmware_revision="92.1", manufacturer="tado", model="IB01", serial_number="IB0123456789"
        )
        self.thermostats = {}
        for spec in specs or []:
            thermostat = FakeThermostat(driver, spec)
            bridge.add_accessory(thermostat.accessory)
            self.thermostats[spec.serial] = thermostat
        driver.add_accessory(bridge)
        await driver.async_start()
        self.driver = driver
        self.bridge = bridge

    async def stop(self) -> None:
        """Cut the power: the server and every connection go away."""
        driver, self.driver = self.driver, None
        if driver is not None:
            await driver.async_stop()

    def add_thermostat(self, spec: Spec) -> FakeThermostat:
        """A device checks in after the bridge started: the bridge lists it."""
        assert self.driver is not None and self.bridge is not None
        thermostat = FakeThermostat(self.driver, spec)
        self.bridge.add_accessory(thermostat.accessory)
        self.thermostats[spec.serial] = thermostat
        self.driver.config_changed()
        return thermostat

    # ------------------------------------------------- state on "flash"

    def _edit_state(self, edit) -> None:
        assert self.driver is None, "stop the bridge before editing its state"
        state = json.loads(self.persist_file.read_text())
        edit(state)
        self.persist_file.write_text(json.dumps(state))

    def forget_pairings(self) -> None:
        """The bridge loses its HomeKit pairings and keeps its identity."""

        def edit(state: dict[str, Any]) -> None:
            state["paired_clients"] = {}
            state["client_properties"] = {}

        self._edit_state(edit)

    def set_config_version(self, version: int) -> None:
        self._edit_state(lambda state: state.update(config_version=version))

    def snapshot_state(self) -> str:
        return self.persist_file.read_text()

    def restore_state(self, snapshot: str) -> None:
        assert self.driver is None
        self.persist_file.write_text(snapshot)

    @property
    def paired_clients(self) -> int:
        assert self.driver is not None
        return len(self.driver.state.paired_clients)

    @property
    def failed_pairing_attempts(self) -> int:
        assert self.driver is not None
        return self.driver._failed_pairing_attempts

    @property
    def config_version(self) -> int:
        assert self.driver is not None
        return self.driver.state.config_version

    # -------------------------------------------------------------- mDNS

    def announce(self) -> None:
        """Send the current advertisement again."""
        assert self.driver is not None and self.driver.mdns_service_info is not None
        self._deliver(self.driver.mdns_service_info)

    def _deliver(self, info: Any) -> None:
        if self.mdns_enabled and self.controller is not None:
            self.controller._async_handle_loaded_service_info(info)


class _Advertiser:
    """Stands in for zeroconf inside HAP-python."""

    def __init__(self, bridge: FakeTadoBridge) -> None:
        self._bridge = bridge

    @staticmethod
    def _done() -> asyncio.Future[None]:
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    async def async_register_service(self, info: Any, **_kwargs: Any) -> asyncio.Future[None]:
        self._bridge._deliver(info)
        return self._done()

    async def async_update_service(self, info: Any) -> asyncio.Future[None]:
        self._bridge._deliver(info)
        return self._done()

    async def async_unregister_service(self, info: Any) -> asyncio.Future[None]:
        return self._done()

    async def async_close(self) -> None:
        return None
