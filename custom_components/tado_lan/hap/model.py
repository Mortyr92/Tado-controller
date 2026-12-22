"""Data model for the tado bridge client."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Mode(StrEnum):
    """Target mode of a thermostat (HomeKit TargetHeatingCoolingState)."""

    OFF = "off"
    HEAT = "heat"
    COOL = "cool"
    AUTO = "auto"


HAP_TO_MODE: dict[int, Mode] = {0: Mode.OFF, 1: Mode.HEAT, 2: Mode.COOL, 3: Mode.AUTO}
MODE_TO_HAP: dict[Mode, int] = {mode: value for value, mode in HAP_TO_MODE.items()}


class LinkState(StrEnum):
    """State of the link between this client and the bridge."""

    STARTING = "starting"
    CONNECTED = "connected"
    # The bridge does not answer on the network.
    DISCONNECTED = "disconnected"
    # The bridge forgot the pairing and the client is pairing again.
    REPAIRING = "repairing"
    # The bridge answers but refuses the stored pairing, and it does not
    # accept a new pairing either (it reports that it is paired).
    REJECTED = "rejected"
    # The bridge forgot the pairing and no usable setup code is stored.
    NEEDS_SETUP_CODE = "needs_setup_code"


@dataclass(frozen=True, slots=True)
class BridgeInfo:
    """Static information about the bridge accessory."""

    name: str
    manufacturer: str | None
    model: str | None
    serial: str | None
    firmware: str | None


@dataclass(frozen=True, slots=True)
class Thermostat:
    """Snapshot of one thermostat accessory behind the bridge."""

    # Stable identity: the tado serial number when the bridge reports one.
    key: str
    aid: int
    name: str
    manufacturer: str | None
    model: str | None
    serial: str | None
    firmware: str | None
    # False when the bridge no longer lists the accessory, or when the bridge
    # reports that it cannot reach the device.
    available: bool
    current_temperature: float | None
    target_temperature: float | None
    # False for a device without a humidity sensor.
    has_humidity: bool
    humidity: float | None
    mode: Mode | None
    # True when the bridge reports the room as actively heating.
    heating: bool | None
    cooling: bool | None
    supported_modes: tuple[Mode, ...]
    min_temperature: float
    max_temperature: float
    temperature_step: float


@dataclass(frozen=True, slots=True)
class DiscoveredBridge:
    """A HomeKit IP accessory seen on the network."""

    device_id: str
    name: str
    model: str
    address: str
    port: int
    paired: bool
    config_num: int
