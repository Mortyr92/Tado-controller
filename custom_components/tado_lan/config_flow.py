"""Config flow of the Tado LAN integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from aiohomekit.exceptions import (
    AccessoryNotFoundError,
    AuthenticationError,
    BusyError,
    HomeKitException,
    MalformedPinError,
    MaxTriesError,
    UnavailableError,
)

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_BRIDGE_NAME,
    CONF_PAIRING,
    CONF_POLL_INTERVAL,
    CONF_SETUP_CODE,
    CONF_STORE_SETUP_CODE,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)
from .hap import DiscoveredBridge, LinkState, find_bridges, pair_bridge
from .hap.client import SetupCodeError, normalize_setup_code
from .hub import async_get_controller

_LOGGER = logging.getLogger(__name__)

CONF_BRIDGE = "bridge"

# Time for the running client to pair again after it got a new setup code.
_REAUTH_TIMEOUT = 60.0

_CODE_FIELDS = {
    vol.Required(CONF_SETUP_CODE): selector.TextSelector(),
    vol.Required(CONF_STORE_SETUP_CODE, default=True): selector.BooleanSelector(),
}


def _pairing_error(err: Exception) -> str:
    """Map an error of the pairing to a key of the translations."""
    if isinstance(err, (SetupCodeError, MalformedPinError)):
        return "invalid_setup_code"
    if isinstance(err, AuthenticationError):
        return "wrong_setup_code"
    if isinstance(err, UnavailableError):
        return "already_paired"
    if isinstance(err, MaxTriesError):
        return "max_tries"
    if isinstance(err, BusyError):
        return "busy"
    if isinstance(err, AccessoryNotFoundError):
        return "not_found"
    return "cannot_connect"


class TadoLanConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pair Home Assistant with a tado bridge."""

    VERSION = 1

    def __init__(self) -> None:
        self._bridges: dict[str, DiscoveredBridge] = {}
        self._device_id: str | None = None
        self._name: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TadoLanOptionsFlow:
        return TadoLanOptionsFlow()

    # --------------------------------------------------------------- discovery

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        properties = {key.lower(): value for key, value in discovery_info.properties.items()}
        device_id = properties.get("id")
        if not device_id:
            return self.async_abort(reason="not_found")
        self._device_id = device_id.lower()
        self._name = discovery_info.name.removesuffix(f".{discovery_info.type}")
        await self.async_set_unique_id(self._device_id)
        self._abort_if_unique_id_configured()
        # A bridge gets a new device id when its HomeKit data is reset. The
        # entry that holds it pairs again by itself, so no new entry is offered.
        for entry in self._async_current_entries():
            if entry.data.get(CONF_BRIDGE_NAME) == self._name:
                return self.async_abort(reason="already_configured")
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_pair()

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_pair(user_input, errors)
            if result is not None:
                return result
        return self.async_show_form(
            step_id="pair",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(_CODE_FIELDS), user_input),
            errors=errors,
            description_placeholders={"name": self._name or ""},
        )

    # -------------------------------------------------------------------- user

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        controller = await async_get_controller(self.hass)
        configured = {entry.unique_id for entry in self._async_current_entries()}
        self._bridges = {
            bridge.device_id: bridge
            for bridge in find_bridges(controller)
            if bridge.device_id not in configured
        }
        if not self._bridges:
            return self.async_abort(reason="no_bridges")

        if user_input is not None:
            self._device_id = user_input[CONF_BRIDGE]
            self._name = self._bridges[self._device_id].name
            # The same bridge may also be shown as discovered. The user's
            # choice goes ahead; Home Assistant closes the other flow.
            await self.async_set_unique_id(self._device_id, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            result = await self._async_pair(user_input, errors)
            if result is not None:
                return result

        options = [
            selector.SelectOptionDict(value=bridge.device_id, label=f"{bridge.name} ({bridge.address})")
            for bridge in self._bridges.values()
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_BRIDGE, default=options[0]["value"]): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST)
                ),
                **_CODE_FIELDS,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def _async_pair(self, user_input: dict[str, Any], errors: dict[str, str]) -> ConfigFlowResult | None:
        """Pair with the chosen bridge. Return None and set `errors` on failure."""
        assert self._device_id is not None
        controller = await async_get_controller(self.hass)
        try:
            setup_code = normalize_setup_code(user_input[CONF_SETUP_CODE])
            pairing = await pair_bridge(
                controller, self._device_id, setup_code, alias=f"{DOMAIN}_flow_{self.flow_id}"
            )
        except (SetupCodeError, HomeKitException, OSError, TimeoutError) as err:
            _LOGGER.debug("Pairing with the tado bridge failed: %r", err)
            errors["base"] = _pairing_error(err)
            return None

        return self.async_create_entry(
            title=self._name or "tado bridge",
            data={
                CONF_PAIRING: pairing,
                CONF_BRIDGE_NAME: self._name,
                CONF_SETUP_CODE: setup_code if user_input[CONF_STORE_SETUP_CODE] else None,
            },
        )

    # ------------------------------------------------------------------ reauth

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The bridge lost the pairing: ask for the setup code and pair again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                setup_code = normalize_setup_code(user_input[CONF_SETUP_CODE])
            except SetupCodeError:
                errors["base"] = "invalid_setup_code"
            else:
                error = await self._async_pair_again(entry, setup_code)
                if error is None:
                    if user_input[CONF_STORE_SETUP_CODE]:
                        self.hass.config_entries.async_update_entry(
                            entry, data={**entry.data, CONF_SETUP_CODE: setup_code}
                        )
                    return self.async_abort(reason="reauth_successful")
                errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(_CODE_FIELDS), user_input),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def _async_pair_again(self, entry: ConfigEntry, setup_code: str) -> str | None:
        """Give the running client the setup code. Return an error key or None."""
        if entry.state is not ConfigEntryState.LOADED:
            return "not_loaded"
        client = entry.runtime_data.client
        client.provide_setup_code(setup_code)
        try:
            async with asyncio.timeout(_REAUTH_TIMEOUT):
                while not client.connected:
                    if client.setup_code_rejected:
                        return "wrong_setup_code"
                    await asyncio.sleep(0.25)
        except TimeoutError:
            if client.link is LinkState.REJECTED:
                return "already_paired"
            return "cannot_connect"
        return None


class TadoLanOptionsFlow(OptionsFlowWithReload):
    """Options of a tado bridge."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={CONF_POLL_INTERVAL: int(user_input[CONF_POLL_INTERVAL])})
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_POLL_INTERVAL,
                    default=self.config_entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_POLL_INTERVAL,
                        max=MAX_POLL_INTERVAL,
                        step=5,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
