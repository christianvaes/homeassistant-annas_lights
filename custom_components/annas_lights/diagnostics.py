"""Diagnostics, without the address or the code of the lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from . import AnnasLightsConfigEntry
from .telink import product_id


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AnnasLightsConfigEntry
) -> dict[str, Any]:
    """Return how well the lights are received and what went wrong last."""
    controller = entry.runtime_data
    info = bluetooth.async_last_service_info(hass, controller.address, connectable=True)
    product = None if info is None else product_id(info.manufacturer_data)
    receivers = bluetooth.async_scanner_devices_by_address(
        hass, controller.address, connectable=True
    )
    return {
        "in_reach": info is not None,
        "signal_strengths": sorted(
            (receiver.advertisement.rssi for receiver in receivers), reverse=True
        ),
        "product_id": None if product is None else product.hex(),
        "last_error": controller.last_error,
    }
