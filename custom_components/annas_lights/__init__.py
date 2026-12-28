"""The Anna's Lights integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .controller import Controller

PLATFORMS = [Platform.LIGHT]

type AnnasLightsConfigEntry = ConfigEntry[Controller]


async def async_setup_entry(hass: HomeAssistant, entry: AnnasLightsConfigEntry) -> None:
    """Set up one set of lights.

    This does not wait for the connection. The lights are stored away for most of
    the year, so without them the entity is unavailable and the setup still
    succeeds.
    """
    entry.runtime_data = Controller(hass, entry)
    entry.runtime_data.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: AnnasLightsConfigEntry
) -> None:
    """Remove the light and disconnect."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.async_stop()
