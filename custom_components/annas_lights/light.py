"""The light: on, off, brightness and the eight light functions."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util.color import brightness_to_value

from . import AnnasLightsConfigEntry
from .connection import CannotConnectError
from .const import DOMAIN, MANUFACTURER
from .telink import EFFECTS, Command, LoginRefusedError, brightness, effect, power

# One command at a time for each set, so a failed one can restore the old state.
PARALLEL_UPDATES = 1

BRIGHTNESS_SCALE = (1, 100)
ATTR_IS_ON = "is_on"
ATTR_ENTRY_ID = "entry_id"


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
        last = await self.async_get_last_extra_data()
        data = {} if last is None else last.as_dict()
        # Lights that were removed and added again start without a state. Version
        # 0.1.1 did not store the entry.
        if data.get(ATTR_ENTRY_ID, self._entry.entry_id) == self._entry.entry_id:
            self._attr_is_on = data.get(ATTR_IS_ON)
            self._attr_brightness = data.get(ATTR_BRIGHTNESS)
            self._attr_effect = data.get(ATTR_EFFECT)

        self.async_on_remove(self._controller.async_listen(self.async_write_ha_state))

    @property
    @override
    def available(self) -> bool:
        """Tell whether the lights are in reach."""
        return self._controller.available

    @property
    @override
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Store what was sent last, also when the lights are out of reach."""
        return RestoredExtraData(
            {
                ATTR_IS_ON: self._attr_is_on,
                ATTR_BRIGHTNESS: self._attr_brightness,
                ATTR_EFFECT: self._attr_effect,
                ATTR_ENTRY_ID: self._entry.entry_id,
            }
        )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, with the light function and brightness that were asked for."""
        # Always turn on first. The lights can be off while this shows on, for
        # example after a power cut.
        commands = [power(on=True)]
        # Without a choice, also send what is shown. The lights can be different
        # after a reset. Not while dimming, as that would start the effect again.
        if ATTR_EFFECT not in kwargs and ATTR_BRIGHTNESS not in kwargs:
            if self._attr_effect is not None:
                kwargs[ATTR_EFFECT] = self._attr_effect
            if self._attr_brightness is not None:
                kwargs[ATTR_BRIGHTNESS] = self._attr_brightness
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
        await self._async_send(
            commands,
            is_on=True,
            level=kwargs.get(ATTR_BRIGHTNESS, self._attr_brightness),
            effect_name=kwargs.get(ATTR_EFFECT, self._attr_effect),
        )

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._async_send(
            [power(on=False)],
            is_on=False,
            level=self._attr_brightness,
            effect_name=self._attr_effect,
        )

    async def _async_send(
        self,
        commands: list[Command],
        *,
        is_on: bool,
        level: int | None,
        effect_name: str | None,
    ) -> None:
        """Show the new state right away, and the old one again when it fails."""
        before = self._attr_is_on, self._attr_brightness, self._attr_effect
        self._async_show(is_on, level, effect_name)
        sent = False
        try:
            await self._controller.async_send(commands)
            sent = True
        except LoginRefusedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="login_refused"
            ) from err
        except CannotConnectError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        finally:
            if not sent:
                self._async_show(*before)

    @callback
    def _async_show(
        self, is_on: bool | None, level: int | None, effect_name: str | None
    ) -> None:
        self._attr_is_on = is_on
        self._attr_brightness = level
        self._attr_effect = effect_name
        self.async_write_ha_state()
