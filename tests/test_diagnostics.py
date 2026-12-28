"""Diagnostics hold what helps, and nothing that leads to the lights."""

from __future__ import annotations

import json

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.annas_lights.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import ADDRESS, CODE, ENTITY_ID, Lights


async def test_diagnostics(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.refuse_connection = True
    lights.drop()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": ENTITY_ID}, blocking=True
        )

    result = await async_get_config_entry_diagnostics(hass, loaded)

    assert result == {
        "in_reach": True,
        "connected": False,
        "signal_strengths": [],
        "signal_strength_at_connect": -70,
        "product_id": "0400",
        "last_error": "BleakError",
    }
    text = json.dumps(result)
    assert CODE not in text
    assert ADDRESS not in text


async def test_diagnostics_without_the_lights(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)

    assert await async_get_config_entry_diagnostics(hass, entry) == {
        "in_reach": False,
        "connected": False,
        "signal_strengths": [],
        "signal_strength_at_connect": None,
        "product_id": None,
        "last_error": None,
    }
