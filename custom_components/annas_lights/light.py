"""The light: on, off, brightness and the eight light functions."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components import bluetooth
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_CODE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util.color import brightness_to_value

from . import AnnasLightsConfigEntry
from .const import DOMAIN, MANUFACTURER
from .controller import CannotConnectError
from .telink import EFFECTS, Command, LoginRefusedError, brightness, effect, power

# One command at a time for each set. The controller has a lock of its own.
PARALLEL_UPDATES = 1

BRIGHTNESS_SCALE = (1, 100)
ATTR_IS_ON = "is_on"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AnnasLightsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the light."""
    async_add_entities([AnnasLight(entry)])


class AnnasLight(LightEntity, RestoreEntity):
    """One set of lights.

    The controller does not report its state, so this shows what was sent last.
    """

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_translation_key = "string_lights"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, entry: AnnasLightsConfigEntry) -> None:
        """Attach to the controller of this config entry."""
        self._entry = entry
        self._controller = entry.runtime_data
        address = self._controller.address
        self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
        self._attr_effect_list = list(EFFECTS)
        self._attr_unique_id = address
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, address)},
            identifiers={(DOMAIN, address)},
            name=entry.title,
            manufacturer=MANUFACTURER,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last state and follow whether the lights are in reach."""
        await super().async_added_to_hass()
        # The state itself has no brightness when off, and nothing when unavailable.
        if (last := await self.async_get_last_extra_data()) is not None:
            data = last.as_dict()
            self._attr_is_on = data.get(ATTR_IS_ON)
            self._attr_brightness = data.get(ATTR_BRIGHTNESS)
            self._attr_effect = data.get(ATTR_EFFECT)

        address = self._controller.address
        self._attr_available = bluetooth.async_address_present(
            self.hass, address, connectable=True
        )
        self.async_on_remove(
            bluetooth.async_track_unavailable(
                self.hass, self._async_out_of_reach, address, connectable=True
            )
        )
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._async_in_reach,
                bluetooth.BluetoothCallbackMatcher(address=address, connectable=True),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )

    @property
    @override
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Store what was sent last, also when the lights are out of reach."""
        return RestoredExtraData(
            {
                ATTR_IS_ON: self._attr_is_on,
                ATTR_BRIGHTNESS: self._attr_brightness,
                ATTR_EFFECT: self._attr_effect,
            }
        )

    @callback
    def _async_in_reach(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        self._async_set_available(available=True)

    @callback
    def _async_out_of_reach(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        self._async_set_available(available=False)

    @callback
    def _async_set_available(self, *, available: bool) -> None:
        if available != self._attr_available:
            self._attr_available = available
            self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, with the light function and brightness that were asked for."""
        # Always turn on first. The lights can be off while this shows on, for
        # example after the app was used.
        commands = [power(on=True)]
        if ATTR_EFFECT in kwargs:
            if kwargs[ATTR_EFFECT] not in EFFECTS:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_effect",
                    translation_placeholders={"effect": kwargs[ATTR_EFFECT]},
                )
            commands.append(effect(kwargs[ATTR_EFFECT]))
        if ATTR_BRIGHTNESS in kwargs:
            percent = brightness_to_value(BRIGHTNESS_SCALE, kwargs[ATTR_BRIGHTNESS])
            commands.append(brightness(round(percent)))
        await self._async_send(commands)
        self._attr_is_on = True
        self._attr_effect = kwargs.get(ATTR_EFFECT, self._attr_effect)
        self._attr_brightness = kwargs.get(ATTR_BRIGHTNESS, self._attr_brightness)
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._async_send([power(on=False)])
        self._attr_is_on = False
        self.async_write_ha_state()

    async def _async_send(self, commands: list[Command]) -> None:
        try:
            await self._controller.async_send(commands)
        except LoginRefusedError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="login_refused"
            ) from err
        except CannotConnectError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        if self._controller.code != self._entry.data[CONF_CODE]:
            # Paired again in the app, and the new code turned out to work.
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_CODE: self._controller.code},
            )
            for flow in list(
                self._entry.async_get_active_flows(self.hass, {SOURCE_REAUTH})
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
