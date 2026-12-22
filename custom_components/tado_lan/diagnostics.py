"""Diagnostics of the Tado LAN integration."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
from .hub import TadoLanConfigEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: TadoLanConfigEntry) -> dict[str, Any]:
    """Return the state of the link. Keys and the setup code are not included."""
    return {
        "poll_interval": entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        "client": entry.runtime_data.client.diagnostics(),
    }
