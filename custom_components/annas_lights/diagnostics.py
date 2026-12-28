"""Diagnostics, without the address or the code of the lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from . import AnnasLightsConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AnnasLightsConfigEntry
) -> dict[str, Any]:
    """Return how well the lights are received and what went wrong last."""
    controller = entry.runtime_data
    product = controller.product_id
    receivers = bluetooth.async_scanner_devices_by_address(
        hass, controller.address, connectable=True
    )
    return {
        "in_reach": controller.available,
        "connected": controller.connected,
        "signal_strengths": sorted(
            (receiver.advertisement.rssi for receiver in receivers), reverse=True
        ),
        # The lights are silent while connected, so this is from just before.
        "signal_strength_at_connect": controller.signal_strength,
        "product_id": None if product is None else product.hex(),
        "last_error": controller.last_error,
    }
