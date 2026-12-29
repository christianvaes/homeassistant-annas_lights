"""Config flow: find the lights and check the code by logging in."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_CODE
from homeassistant.helpers.selector import TextSelector

from .connection import (
    CannotConnectError,
    advertised_code,
    async_check_code,
    async_listen_for_code,
)
from .const import DOMAIN, NAME
from .telink import (
    PRODUCT_ID,
    LoginRefusedError,
    controller_id,
    is_telink,
    is_valid_code,
    product_id,
)

_LOGGER = logging.getLogger(__name__)

CODE_SCHEMA = probatio.Schema({probatio.Required(CONF_CODE): TextSelector()})


def _title(info: BluetoothServiceInfoBleak) -> str:
    """Name the lights after the end of their address, to tell sets apart."""
    end = controller_id(info.manufacturer_data)[1::-1].hex().upper()
    return f"{NAME} {end}"


class AnnasLightsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a set of lights, or give an existing one a new code."""

    VERSION = 1

    def __init__(self) -> None:
        """Start without any lights."""
        self._found: dict[str, BluetoothServiceInfoBleak] = {}
        self._info: BluetoothServiceInfoBleak | None = None

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Home Assistant received the lights."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        # Other lamps use the same chip. A passive scanner does not get the
        # product id, and Home Assistant does not report the lights a second time.
        if (
            not is_telink(discovery_info.manufacturer_data)
            or product_id(discovery_info.manufacturer_data) not in {None, PRODUCT_ID}
        ):  # fmt: skip
            return self.async_abort(reason="not_supported")
        self._info = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info)}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before connecting, as the lights can be those of a neighbour."""
        assert self._info is not None  # noqa: S101
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_try_advertised_code(errors)
            if result is not None:
                return result
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": _title(self._info)},
            errors=errors,
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose from the lights that are in reach."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._info = self._found[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(self._info.address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            result = await self._async_try_advertised_code(errors)
            if result is not None:
                return result
        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address not in configured and is_telink(info.manufacturer_data):
                self._found[info.address] = info
        if not self._found:
            return self.async_abort(reason="no_devices_found")
        choices = {
            info.address: _title(info)
            for info in sorted(self._found.values(), key=lambda i: i.rssi, reverse=True)
        }
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(choices)}
            ),
            errors=errors,
        )

    async def _async_try_advertised_code(
        self, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Log in with the name the controller sends out, which is its code.

        Returns ``None`` when the step has to show an error.
        """
        assert self._info is not None  # noqa: S101
        if not bluetooth.async_ble_device_from_address(
            self.hass, self._info.address, connectable=True
        ):
            errors["base"] = "cannot_connect"
            return None
        code = advertised_code(self.hass, self._info.address)
        if code is None:
            return await self.async_step_code()
        error = await self._async_check(self._info.address, code)
        if error == "invalid_code":
            # Home Assistant can still have the name from before a new code.
            newer = await async_listen_for_code(self.hass, self._info.address)
            if newer is not None and newer != code:
                code = newer
                error = await self._async_check(self._info.address, code)
        if error is None:
            return self._create_entry(code)
        if error == "invalid_code":
            return await self.async_step_code()
        errors["base"] = error
        return None

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the code, when the lights do not take the one they send out."""
        assert self._info is not None  # noqa: S101
        errors: dict[str, str] = {}
        if user_input is not None:
            code = user_input[CONF_CODE].strip()
            error = await self._async_check(self._info.address, code)
            if error is None:
                return self._create_entry(code)
            errors["base"] = error
        return self.async_show_form(
            step_id="code",
            data_schema=self.add_suggested_values_to_schema(CODE_SCHEMA, user_input),
            errors=errors,
        )

    def _create_entry(self, code: str) -> ConfigFlowResult:
        assert self._info is not None  # noqa: S101
        return self.async_create_entry(
            title=_title(self._info),
            data={CONF_ADDRESS: self._info.address, CONF_CODE: code},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start again with the code, as the lights refuse the stored one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new code."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            code = user_input[CONF_CODE].strip()
            error = await self._async_check(entry.data[CONF_ADDRESS], code)
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_CODE: code}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(CODE_SCHEMA, user_input),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_check(self, address: str, code: str) -> str | None:
        """Log in, and return an error key or ``None`` if the code is right."""
        if not is_valid_code(code):
            return "invalid_code"
        try:
            await async_check_code(self.hass, address, code)
        except LoginRefusedError:
            return "invalid_code"
        except CannotConnectError:
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error while logging in to the lights")
            return "unknown"
        return None
