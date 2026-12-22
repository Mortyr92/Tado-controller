"""Local client for the HomeKit Accessory Protocol server inside a tado bridge.

This package has no Home Assistant imports so it can be tested on its own.
"""

from .client import TadoBridgeClient, TadoWriteError, find_bridges, pair_bridge
from .model import BridgeInfo, DiscoveredBridge, LinkState, Mode, Thermostat

__all__ = [
    "BridgeInfo",
    "DiscoveredBridge",
    "LinkState",
    "Mode",
    "TadoBridgeClient",
    "TadoWriteError",
    "Thermostat",
    "find_bridges",
    "pair_bridge",
]
