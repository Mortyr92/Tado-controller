"""Supervised connection to the HomeKit server inside a tado bridge.

The client keeps one pairing alive without help from the user:

* it reconnects when the bridge was away, also on a new address;
* it lists the accessories again after every reconnect and whenever the
  advertised configuration number differs, because a bridge that restarts
  hands its thermostats over one at a time;
* it identifies a thermostat by its serial number, so a thermostat keeps its
  identity when the bridge gives it another accessory id;
* it never discards the stored pairing, and it pairs again by itself with the
  stored setup code when the bridge reports that it lost the pairing;
* it polls next to the event subscription, so a missed event cannot leave a
  stale "heating" state.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aiohomekit.controller.ip.controller import IpController
from aiohomekit.controller.ip.pairing import IpPairing
from aiohomekit.exceptions import (
    AccessoryNotFoundError,
    AuthenticationError,
    HomeKitException,
    IncorrectPairingIdError,
    InvalidSignatureError,
    ProtocolError,
    UnpairedError,
)
from aiohomekit.model.characteristics import CharacteristicsTypes
from aiohomekit.model.services import ServicesTypes

from .model import (
    HAP_TO_MODE,
    MODE_TO_HAP,
    BridgeInfo,
    DiscoveredBridge,
    LinkState,
    Mode,
    Thermostat,
)

_LOGGER = logging.getLogger(__name__)

_ROLE_CURRENT_STATE = "current_state"
_ROLE_TARGET_STATE = "target_state"
_ROLE_CURRENT_TEMP = "current_temperature"
_ROLE_TARGET_TEMP = "target_temperature"
_ROLE_HUMIDITY = "humidity"

_THERMOSTAT_ROLES: dict[str, str] = {
    _ROLE_CURRENT_STATE: CharacteristicsTypes.HEATING_COOLING_CURRENT,
    _ROLE_TARGET_STATE: CharacteristicsTypes.HEATING_COOLING_TARGET,
    _ROLE_CURRENT_TEMP: CharacteristicsTypes.TEMPERATURE_CURRENT,
    _ROLE_TARGET_TEMP: CharacteristicsTypes.TEMPERATURE_TARGET,
    _ROLE_HUMIDITY: CharacteristicsTypes.RELATIVE_HUMIDITY_CURRENT,
}

_HAP_HEATING = 1
_HAP_COOLING = 2

# The bridge answered, and it refuses the stored pairing.
_REJECTED_ERRORS = (
    AuthenticationError,
    UnpairedError,
    InvalidSignatureError,
    IncorrectPairingIdError,
)

_DEFAULT_MIN_TEMPERATURE = 5.0
_DEFAULT_MAX_TEMPERATURE = 30.0
_DEFAULT_TEMPERATURE_STEP = 0.1

_SETUP_CODE_DIGITS = re.compile(r"\D")


class TadoWriteError(Exception):
    """The bridge did not accept a command."""


class SetupCodeError(ValueError):
    """The setup code does not have 8 digits."""


def normalize_setup_code(code: str) -> str:
    """Return a HomeKit setup code in the form 123-45-678."""
    digits = _SETUP_CODE_DIGITS.sub("", code)
    if len(digits) != 8:
        raise SetupCodeError("A HomeKit setup code has 8 digits")
    return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"


def _is_tado(name: str, model: str) -> bool:
    return model.lower().startswith("tado") or "tado" in name.lower()


def find_bridges(controller: IpController, *, only_tado: bool = True) -> list[DiscoveredBridge]:
    """Return the HomeKit IP accessories that mDNS currently shows."""
    found: list[DiscoveredBridge] = []
    for discovery in controller.discoveries.values():
        desc = discovery.description
        if only_tado and not _is_tado(desc.name, desc.model):
            continue
        found.append(
            DiscoveredBridge(
                device_id=desc.id,
                name=desc.name,
                model=desc.model,
                address=desc.address,
                port=desc.port,
                paired=discovery.paired,
                config_num=desc.config_num,
            )
        )
    return sorted(found, key=lambda bridge: bridge.name)


async def _pair(discovery: Any, setup_code: str, alias: str) -> dict[str, Any]:
    """Pair with a discovered accessory and return the pairing data."""
    controller = discovery.controller
    try:
        finish = await discovery.async_start_pairing(alias)
        pairing = await finish(setup_code)
    finally:
        await discovery.close()
    data = dict(pairing.pairing_data)
    # aiohomekit registers the new pairing under the alias. The caller loads
    # it again from the data, under the device id, where mDNS updates reach it.
    controller.pairings.pop(alias, None)
    await pairing.close()
    return data


async def pair_bridge(
    controller: IpController,
    device_id: str,
    setup_code: str,
    *,
    alias: str = "tado_lan",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Pair with the bridge and return the pairing data to store.

    Raises aiohomekit.exceptions.AccessoryNotFoundError when mDNS does not show
    the bridge, UnavailableError when the bridge is paired to another
    controller, and AuthenticationError when the setup code is wrong.
    """
    discovery = await controller.async_find(device_id, timeout)
    return await _pair(discovery, normalize_setup_code(setup_code), alias)


@dataclass(slots=True)
class _Slot:
    """One thermostat accessory and where its characteristics are."""

    key: str
    aid: int
    name: str
    manufacturer: str | None
    model: str | None
    serial: str | None
    firmware: str | None
    iids: dict[str, int]
    supported_modes: tuple[Mode, ...]
    min_temperature: float
    max_temperature: float
    temperature_step: float
    listed: bool = True

    def ids(self) -> list[tuple[int, int]]:
        return [(self.aid, iid) for iid in self.iids.values()]


@dataclass(slots=True)
class _Stats:
    connects: int = 0
    disconnects: int = 0
    repairs: int = 0
    polls: int = 0
    events: int = 0
    relists: int = 0
    last_error: str | None = None
    last_connected: float | None = None
    last_update: float | None = None
    link_since: float = field(default_factory=time.time)


class TadoBridgeClient:
    """Keeps the pairing with one tado bridge alive and mirrors its state."""

    def __init__(
        self,
        controller: IpController,
        pairing_data: dict[str, Any],
        *,
        setup_code: str | None = None,
        bridge_name: str | None = None,
        alias: str = "tado_lan",
        poll_interval: float = 60.0,
        relist_interval: float = 600.0,
        watchdog_interval: float = 5.0,
        retry_min: float = 1.0,
        retry_max: float = 30.0,
        confirm_delay: float = 2.0,
        on_pairing_data: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._controller = controller
        self._pairing_data = dict(pairing_data)
        self._device_id: str = self._pairing_data["AccessoryPairingID"].lower()
        self._setup_code = normalize_setup_code(setup_code) if setup_code else None
        self._setup_code_rejected = False
        self._bridge_name = bridge_name
        self._alias = alias
        self._poll_interval = poll_interval
        self._relist_interval = relist_interval
        self._watchdog_interval = watchdog_interval
        self._retry_min = retry_min
        self._retry_max = retry_max
        self._confirm_delay = confirm_delay
        self._on_pairing_data = on_pairing_data

        self._pairing: IpPairing | None = None
        self._unsubscribe: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._first_result = asyncio.Event()
        self._poll_requested = False
        self._config_dirty = False
        self._listed_config_num: int | None = None
        self._confirm_handle: asyncio.TimerHandle | None = None

        self._link = LinkState.STARTING
        self._bridge: BridgeInfo | None = None
        self._slots: dict[str, _Slot] = {}
        self._values: dict[tuple[int, int], Any] = {}
        self._unreachable: set[tuple[int, int]] = set()
        self._snapshots: dict[str, Thermostat] = {}
        self._listeners: list[Callable[[], None]] = []
        self._stats = _Stats()

    # ------------------------------------------------------------------ state

    @property
    def device_id(self) -> str:
        """HomeKit device id of the bridge. It changes when the bridge is reset."""
        return self._device_id

    @property
    def link(self) -> LinkState:
        return self._link

    @property
    def connected(self) -> bool:
        return self._link is LinkState.CONNECTED

    @property
    def bridge(self) -> BridgeInfo | None:
        return self._bridge

    @property
    def thermostats(self) -> dict[str, Thermostat]:
        """Thermostats by key. A thermostat stays here when the bridge drops it."""
        return self._snapshots

    @property
    def any_heating(self) -> bool | None:
        """True when the bridge reports at least one thermostat as heating."""
        if not self.connected:
            return None
        states = [t.heating for t in self._snapshots.values() if t.available]
        if any(states):
            return True
        return False if states else None

    @property
    def last_error(self) -> str | None:
        return self._stats.last_error

    @property
    def bridge_name(self) -> str | None:
        """mDNS name of the bridge, used to find it again after a reset."""
        return self._bridge_name

    @property
    def setup_code_rejected(self) -> bool:
        """True when the bridge refused the stored setup code."""
        return self._setup_code_rejected

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call the listener after each change of the link or of a thermostat."""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def diagnostics(self) -> dict[str, Any]:
        discovery = self._controller.discoveries.get(self._device_id)
        desc = discovery.description if discovery else None
        stats = self._stats
        return {
            "link": self._link.value,
            "link_since": stats.link_since,
            "device_id": self._device_id,
            "has_setup_code": self._setup_code is not None,
            "setup_code_rejected": self._setup_code_rejected,
            "advertised": None
            if desc is None
            else {
                "name": desc.name,
                "model": desc.model,
                "addresses": list(desc.addresses),
                "port": desc.port,
                "paired": discovery.paired,
                "config_num": desc.config_num,
                "state_num": desc.state_num,
            },
            "listed_config_num": self._listed_config_num,
            "counters": {
                "connects": stats.connects,
                "disconnects": stats.disconnects,
                "repairs": stats.repairs,
                "polls": stats.polls,
                "events": stats.events,
                "relists": stats.relists,
            },
            "last_error": stats.last_error,
            "last_connected": stats.last_connected,
            "last_update": stats.last_update,
            "bridge": None
            if self._bridge is None
            else {
                "name": self._bridge.name,
                "model": self._bridge.model,
                "firmware": self._bridge.firmware,
            },
            "thermostats": {
                key: {
                    "aid": slot.aid,
                    "listed": slot.listed,
                    "model": slot.model,
                    "firmware": slot.firmware,
                    "roles": sorted(slot.iids),
                    "values": {role: self._values.get((slot.aid, iid)) for role, iid in slot.iids.items()},
                    "unreachable": sorted(
                        role for role, iid in slot.iids.items() if (slot.aid, iid) in self._unreachable
                    ),
                }
                for key, slot in self._slots.items()
            },
        }

    # -------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Start the supervisor. Returns at once; see wait_first_result()."""
        if self._task is not None:
            return
        self._load_pairing()
        self._task = asyncio.create_task(self._run(), name=f"tado_lan supervisor {self._device_id}")

    async def wait_first_result(self, timeout: float) -> LinkState:
        """Wait until the first connection attempt has succeeded or failed."""
        try:
            await asyncio.wait_for(self._first_result.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self._link

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._confirm_handle is not None:
            self._confirm_handle.cancel()
            self._confirm_handle = None
        await self._drop_pairing()

    def provide_setup_code(self, setup_code: str) -> None:
        """Store a new setup code and try to pair again at once."""
        self._setup_code = normalize_setup_code(setup_code)
        self._setup_code_rejected = False
        self._wake.set()

    async def refresh(self) -> None:
        """Ask the supervisor to read all values now."""
        self._request_poll()

    # ---------------------------------------------------------------- control

    async def set_target_temperature(self, key: str, temperature: float) -> None:
        await self.set_state(key, temperature=temperature)

    async def set_mode(self, key: str, mode: Mode) -> None:
        await self.set_state(key, mode=mode)

    async def set_state(
        self, key: str, *, temperature: float | None = None, mode: Mode | None = None
    ) -> None:
        """Write a target temperature, a mode, or both to one thermostat."""
        slot = self._slots.get(key)
        if slot is None or not slot.listed:
            raise TadoWriteError(f"The bridge does not list thermostat {key}")
        pairing = self._pairing
        if pairing is None or not self.connected:
            raise TadoWriteError("The bridge is not connected")

        writes: list[tuple[int, int, Any]] = []
        if mode is not None:
            if mode not in slot.supported_modes or _ROLE_TARGET_STATE not in slot.iids:
                raise TadoWriteError(f"Thermostat {key} does not support the mode {mode.value}")
            writes.append((slot.aid, slot.iids[_ROLE_TARGET_STATE], MODE_TO_HAP[mode]))
        if temperature is not None:
            if _ROLE_TARGET_TEMP not in slot.iids:
                raise TadoWriteError(f"Thermostat {key} has no target temperature")
            writes.append((slot.aid, slot.iids[_ROLE_TARGET_TEMP], float(temperature)))
        if not writes:
            return

        try:
            failures = await pairing.put_characteristics(writes)
        except (HomeKitException, OSError, asyncio.TimeoutError) as err:
            self._wake.set()
            raise TadoWriteError(f"Could not reach the bridge: {err}") from err
        if failures:
            reasons = sorted({str(result.get("description", result)) for result in failures.values()})
            raise TadoWriteError("The bridge refused the command: " + "; ".join(reasons))

        # The bridge sets the heating state a moment after the command.
        if self._confirm_handle is not None:
            self._confirm_handle.cancel()
        self._confirm_handle = asyncio.get_running_loop().call_later(self._confirm_delay, self._request_poll)

    # ------------------------------------------------------------- supervisor

    async def _run(self) -> None:
        delay = self._retry_min
        while True:
            try:
                await self._connect()
                delay = self._retry_min
                await self._serve()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - the supervisor must survive
                if self._link is LinkState.CONNECTED:
                    self._stats.disconnects += 1
                rejected = self._rejection(err)
                if rejected is not None:
                    if await self._handle_rejected(rejected):
                        delay = self._retry_min
                        continue
                else:
                    if not isinstance(err, (HomeKitException, OSError, asyncio.TimeoutError)):
                        _LOGGER.exception("Unexpected error in the link to the tado bridge")
                    self._set_link(LinkState.DISCONNECTED, err)
            self._first_result.set()
            await self._wait_wake(delay)
            delay = min(delay * 2, self._retry_max)

    def _rejection(self, err: Exception) -> Exception | None:
        """Return the error with which the bridge refused the pairing, if it did."""
        errors = [err]
        pairing = self._pairing
        if pairing is not None and not pairing.is_connected:
            # aiohomekit keeps most pair-verify errors inside its connector
            # and reports a timeout instead.
            if (last := pairing.connection.last_connector_error) is not None:
                errors.append(last)
        for error in errors:
            if isinstance(error, _REJECTED_ERRORS):
                return error
        # A bridge without any pairing can refuse pair-verify with another
        # protocol error. The advertisement then tells that the pairing is gone.
        for error in errors:
            if isinstance(error, ProtocolError) and self._find_unpaired_bridge() is not None:
                return error
        return None

    async def _connect(self) -> None:
        pairing = self._pairing
        assert pairing is not None
        # Skip the wait of the reconnect loop inside aiohomekit.
        pairing.connection.reconnect_soon()
        await self._relist()
        self._stats.connects += 1
        self._stats.last_connected = time.time()
        self._stats.last_error = None
        self._set_link(LinkState.CONNECTED)
        self._first_result.set()

    async def _serve(self) -> None:
        """Poll and watch the connection. Returns only by raising."""
        loop = asyncio.get_running_loop()
        next_poll = loop.time() + self._poll_interval
        next_relist = loop.time() + self._relist_interval
        while True:
            now = loop.time()
            await self._wait_wake(max(0.0, min(self._watchdog_interval, next_poll - now)))
            pairing = self._pairing
            assert pairing is not None
            if not pairing.is_connected:
                raise ConnectionError("The connection to the bridge was lost")

            now = loop.time()
            advertised = self._advertised_config_num()
            config_changed = advertised is not None and advertised != self._listed_config_num
            if self._config_dirty or config_changed or now >= next_relist:
                await self._relist()
                next_poll = loop.time() + self._poll_interval
                next_relist = loop.time() + self._relist_interval
            elif self._poll_requested or now >= next_poll:
                await self._poll()
                next_poll = loop.time() + self._poll_interval

    async def _wait_wake(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    def _request_poll(self) -> None:
        self._poll_requested = True
        self._wake.set()

    def _advertised_config_num(self) -> int | None:
        discovery = self._controller.discoveries.get(self._device_id)
        return discovery.description.config_num if discovery else None

    # ---------------------------------------------------------------- pairing

    def _load_pairing(self) -> None:
        pairing = self._controller.load_pairing(self._alias, dict(self._pairing_data))
        if pairing is None:
            raise ValueError("The stored pairing is not a HomeKit IP pairing")
        self._pairing = pairing
        self._unsubscribe = [
            pairing.dispatcher_connect(self._on_event),
            pairing.dispatcher_connect_config_changed(self._on_config_changed),
        ]

    async def _drop_pairing(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        pairing, self._pairing = self._pairing, None
        if pairing is None:
            return
        if self._controller.pairings.get(self._device_id) is pairing:
            self._controller.pairings.pop(self._device_id, None)
        if self._controller.aliases.get(self._alias) is pairing:
            self._controller.aliases.pop(self._alias, None)
        try:
            await pairing.shutdown()
        except (HomeKitException, OSError) as err:
            _LOGGER.debug("Error while closing the pairing: %s", err)

    def _find_unpaired_bridge(self) -> Any | None:
        """Find our bridge among the accessories that accept a pairing.

        A HomeKit reset may give the bridge a new device id, so the mDNS name
        and the address also identify it.
        """
        discoveries = self._controller.discoveries
        same_id = discoveries.get(self._device_id)
        if same_id is not None:
            return None if same_id.paired else same_id

        unpaired = [
            d
            for d in discoveries.values()
            if not d.paired and _is_tado(d.description.name, d.description.model)
        ]
        if self._bridge_name:
            by_name = [d for d in unpaired if d.description.name == self._bridge_name]
            if len(by_name) == 1:
                return by_name[0]
        known = set(self._pairing_data.get("AccessoryIPs") or [])
        if address := self._pairing_data.get("AccessoryIP"):
            known.add(address)
        by_address = [d for d in unpaired if known.intersection(d.description.addresses)]
        return by_address[0] if len(by_address) == 1 else None

    async def _handle_rejected(self, err: Exception) -> bool:
        """The bridge refuses the pairing. Return True when a new pairing exists."""
        candidate = self._find_unpaired_bridge()
        if candidate is None:
            # The bridge says it is paired, or mDNS does not show it yet. The
            # stored pairing is kept: a bridge that is still starting can
            # refuse a pairing that it accepts a minute later.
            self._set_link(LinkState.REJECTED, err)
            return False
        if self._setup_code is None or self._setup_code_rejected:
            self._set_link(LinkState.NEEDS_SETUP_CODE, err)
            return False

        _LOGGER.warning(
            "The tado bridge %s lost its HomeKit pairing; pairing again with the stored setup code",
            candidate.description.name,
        )
        self._set_link(LinkState.REPAIRING, err)
        try:
            data = await _pair(candidate, self._setup_code, self._alias)
        except AuthenticationError as pair_err:
            # A wrong code must not be sent again: the bridge locks pairing
            # after repeated failures.
            self._setup_code_rejected = True
            self._set_link(LinkState.NEEDS_SETUP_CODE, pair_err)
            return False
        except (HomeKitException, OSError, asyncio.TimeoutError) as pair_err:
            self._set_link(LinkState.REJECTED, pair_err)
            return False

        await self._drop_pairing()
        self._pairing_data = data
        self._device_id = data["AccessoryPairingID"].lower()
        self._bridge_name = candidate.description.name
        self._load_pairing()
        self._stats.repairs += 1
        if self._on_pairing_data is not None:
            self._on_pairing_data(dict(data))
        return True

    # ------------------------------------------------------------------ state

    def _set_link(self, link: LinkState, err: Exception | None = None) -> None:
        if err is not None:
            self._stats.last_error = f"{type(err).__name__}: {err}"
        if link is self._link:
            return
        _LOGGER.debug("Link to the tado bridge: %s -> %s (%s)", self._link.value, link.value, err)
        self._link = link
        self._stats.link_since = time.time()
        self._publish(force=True)

    def _on_config_changed(self, _config_num: int) -> None:
        self._config_dirty = True
        self._wake.set()

    def _on_event(self, event: dict[tuple[int, int], dict[str, Any]]) -> None:
        if not event:
            # aiohomekit sends an empty event after it connected again.
            self._request_poll()
            return
        self._stats.events += 1
        if self._apply(event):
            self._publish()

    def _apply(self, results: dict[tuple[int, int], dict[str, Any]]) -> bool:
        changed = False
        for key, data in results.items():
            if "value" in data:
                if key in self._unreachable:
                    self._unreachable.discard(key)
                    changed = True
                if self._values.get(key, _MISSING) != data["value"]:
                    self._values[key] = data["value"]
                    changed = True
            elif data.get("status"):
                if key not in self._unreachable:
                    self._unreachable.add(key)
                    changed = True
        if changed:
            self._stats.last_update = time.time()
        return changed

    async def _relist(self) -> None:
        """Read the accessory list and all values."""
        pairing = self._pairing
        assert pairing is not None
        advertised = self._advertised_config_num()
        await pairing.list_accessories_and_characteristics()
        self._config_dirty = False
        self._listed_config_num = advertised
        self._stats.relists += 1
        self._rebuild_slots()
        ids = [pair for slot in self._slots.values() if slot.listed for pair in slot.ids()]
        if ids:
            await pairing.subscribe(ids)
        await self._poll()
        self._publish()

    def _rebuild_slots(self) -> None:
        pairing = self._pairing
        assert pairing is not None
        accessories = pairing.accessories
        listed: set[str] = set()
        used_serials: set[str] = set()

        for accessory in accessories or []:
            if accessory.aid == 1:
                self._bridge = BridgeInfo(
                    name=accessory.name or self._bridge_name or "tado bridge",
                    manufacturer=accessory.manufacturer or None,
                    model=accessory.model or None,
                    serial=(accessory.serial_number or "").strip() or None,
                    firmware=accessory.firmware_revision or None,
                )
            service = accessory.services.first(service_type=ServicesTypes.THERMOSTAT)
            if service is None:
                continue

            serial = (accessory.serial_number or "").strip()
            if serial and serial not in used_serials:
                used_serials.add(serial)
                key = serial
            else:
                key = f"aid-{accessory.aid}"

            iids: dict[str, int] = {}
            for role, char_type in _THERMOSTAT_ROLES.items():
                char = service[char_type] if service.has(char_type) else None
                if char is None and role == _ROLE_HUMIDITY:
                    humidity = accessory.services.first(service_type=ServicesTypes.HUMIDITY_SENSOR)
                    if humidity is not None and humidity.has(char_type):
                        char = humidity[char_type]
                if char is None:
                    continue
                iids[role] = char.iid
                if char.value is not None:
                    self._values[(accessory.aid, char.iid)] = char.value

            target = service[_THERMOSTAT_ROLES[_ROLE_TARGET_TEMP]] if _ROLE_TARGET_TEMP in iids else None
            old = self._slots.get(key)
            if old is not None and old.aid != accessory.aid:
                _LOGGER.info(
                    "Thermostat %s moved from accessory id %s to %s", key, old.aid, accessory.aid
                )
                for pair in old.ids():
                    self._values.pop(pair, None)
                    self._unreachable.discard(pair)
            self._slots[key] = _Slot(
                key=key,
                aid=accessory.aid,
                name=accessory.name or key,
                manufacturer=accessory.manufacturer or None,
                model=accessory.model or None,
                serial=serial or None,
                firmware=accessory.firmware_revision or None,
                iids=iids,
                supported_modes=self._supported_modes(service),
                min_temperature=_number(getattr(target, "minValue", None), _DEFAULT_MIN_TEMPERATURE),
                max_temperature=_number(getattr(target, "maxValue", None), _DEFAULT_MAX_TEMPERATURE),
                temperature_step=_number(getattr(target, "minStep", None), _DEFAULT_TEMPERATURE_STEP),
            )
            listed.add(key)

        for key, slot in self._slots.items():
            slot.listed = key in listed

    @staticmethod
    def _supported_modes(service: Any) -> tuple[Mode, ...]:
        target_type = _THERMOSTAT_ROLES[_ROLE_TARGET_STATE]
        if not service.has(target_type):
            return ()
        allowed = _allowed_values(service[target_type])
        current_type = _THERMOSTAT_ROLES[_ROLE_CURRENT_STATE]
        if service.has(current_type) and _HAP_COOLING not in _allowed_values(service[current_type]):
            # A device that can never report "cooling" is a heating device.
            allowed = [value for value in allowed if value != _HAP_COOLING]
        return tuple(HAP_TO_MODE[value] for value in allowed if value in HAP_TO_MODE)

    async def _poll(self) -> None:
        pairing = self._pairing
        assert pairing is not None
        self._poll_requested = False
        ids = [pair for slot in self._slots.values() if slot.listed for pair in slot.ids()]
        if not ids:
            return
        results = await pairing.get_characteristics(ids)
        self._stats.polls += 1
        if self._apply(results):
            self._publish()

    def _publish(self, force: bool = False) -> None:
        snapshots = {key: self._snapshot(slot) for key, slot in self._slots.items()}
        if not force and snapshots == self._snapshots:
            return
        self._snapshots = snapshots
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - one listener must not stop the others
                _LOGGER.exception("Error in a tado bridge listener")

    def _snapshot(self, slot: _Slot) -> Thermostat:
        def value(role: str) -> Any:
            iid = slot.iids.get(role)
            return None if iid is None else self._values.get((slot.aid, iid))

        def reachable(role: str) -> bool:
            iid = slot.iids.get(role)
            return iid is None or (slot.aid, iid) not in self._unreachable

        current_state = value(_ROLE_CURRENT_STATE)
        target_state = value(_ROLE_TARGET_STATE)
        return Thermostat(
            key=slot.key,
            aid=slot.aid,
            name=slot.name,
            manufacturer=slot.manufacturer,
            model=slot.model,
            serial=slot.serial,
            firmware=slot.firmware,
            available=slot.listed and reachable(_ROLE_CURRENT_TEMP) and reachable(_ROLE_CURRENT_STATE),
            current_temperature=_float(value(_ROLE_CURRENT_TEMP)),
            target_temperature=_float(value(_ROLE_TARGET_TEMP)),
            has_humidity=_ROLE_HUMIDITY in slot.iids,
            humidity=_float(value(_ROLE_HUMIDITY)),
            mode=HAP_TO_MODE.get(target_state) if isinstance(target_state, int) else None,
            heating=None if current_state is None else current_state == _HAP_HEATING,
            cooling=None if current_state is None else current_state == _HAP_COOLING,
            supported_modes=slot.supported_modes,
            min_temperature=slot.min_temperature,
            max_temperature=slot.max_temperature,
            temperature_step=slot.temperature_step,
        )


_MISSING = object()


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _number(value: Any, default: float) -> float:
    number = _float(value)
    return default if number is None else number


def _allowed_values(char: Any) -> list[int]:
    """Return the values that a characteristic accepts, from its metadata."""
    if char.valid_values:
        return [int(value) for value in char.valid_values]
    low = 0 if char.minValue is None else int(char.minValue)
    high = 3 if char.maxValue is None else int(char.maxValue)
    return list(range(low, high + 1))


__all__ = [
    "AccessoryNotFoundError",
    "SetupCodeError",
    "TadoBridgeClient",
    "TadoWriteError",
    "find_bridges",
    "normalize_setup_code",
    "pair_bridge",
]
