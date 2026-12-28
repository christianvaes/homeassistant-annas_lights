"""The light: what it sends, what it shows and what happens when that fails."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from pathlib import Path
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.components.bluetooth import patch_bluetooth_time

from custom_components.annas_lights.const import DOMAIN
from custom_components.annas_lights.telink import EFFECTS, login_request

from .conftest import (
    ADDRESS,
    CODE,
    CONTROLLER,
    ENTITY_ID,
    OTHER_ADDRESS,
    OTHER_CODE,
    Lights,
)

ON, OFF = (0xD0, 1), (0xD0, 0)


async def call(hass: HomeAssistant, action: str, **data: Any) -> None:
    data = {"entity_id": ENTITY_ID, **data}
    await hass.services.async_call("light", action, data, blocking=True)


def shown(hass: HomeAssistant, entity_id: str = ENTITY_ID) -> State:
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_state_is_unknown_until_the_first_command(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    state = shown(hass)

    assert state.state == "unknown"
    assert state.attributes["effect_list"] == list(EFFECTS)
    assert state.attributes["supported_color_modes"] == ["brightness"]
    assert lights.connections == 0


async def test_on_and_off(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")
    assert shown(hass).state == "on"

    await call(hass, "turn_off")
    assert shown(hass).state == "off"
    assert lights.received == [ON, OFF]
    assert lights.connections == 2


@pytest.mark.parametrize(("value", "sent"), [(1, 1), (3, 1), (128, 50), (255, 100)])
async def test_brightness(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    value: int,
    sent: int,
) -> None:
    await call(hass, "turn_on", brightness=value)

    assert lights.received == [ON, (0xFA, sent)]
    assert shown(hass).attributes["brightness"] == value


@pytest.mark.parametrize(("index", "name"), list(enumerate(EFFECTS)))
async def test_effect(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    index: int,
    name: str,
) -> None:
    await call(hass, "turn_on", effect=name, brightness=255)

    assert lights.received == [ON, (0xF0 + index, 0), (0xFA, 100)]
    assert shown(hass).attributes["effect"] == name


async def test_a_dropped_connection_is_tried_once_more(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.failures = ["12", "disconnect"]

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert lights.connections == 2


async def test_notifications_are_not_needed(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.failures = ["11"]

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert lights.connections == 1


async def test_failure_keeps_the_old_state(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")
    lights.failures = ["12", "12"]

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "turn_off")

    assert err.value.translation_key == "cannot_connect"
    assert shown(hass).state == "on"
    assert lights.connections == 3


async def test_a_connected_phone_gives_an_error(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.refuse_connection = True

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "turn_on")

    assert err.value.translation_key == "cannot_connect"


async def test_new_code_is_taken_over(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = lights.name = OTHER_CODE
    lights.advertise(hass)

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert loaded.data["code"] == OTHER_CODE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_new_code_from_before_the_connection(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    # Bluetooth can put the internal name of the controller in place of the code
    # as soon as it is connected.
    lights.code = lights.name = OTHER_CODE
    lights.advertise(hass)

    def connected(code: str, nonce: bytes) -> bytes:
        lights.name = "Internal name"
        lights.advertise(hass)
        return login_request(code, nonce)

    with patch(f"{CONTROLLER}.login_request", connected):
        await call(hass, "turn_on")

    assert loaded.data["code"] == OTHER_CODE


async def test_request_for_a_code_goes_away_when_it_is_found(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = OTHER_CODE
    with pytest.raises(HomeAssistantError):
        await call(hass, "turn_on")
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    lights.name = OTHER_CODE
    lights.advertise(hass)
    await call(hass, "turn_on")

    assert loaded.data["code"] == OTHER_CODE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_incomplete_advertisement(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    # Without the address in it, the controller would ignore every command.
    info = MagicMock(manufacturer_data={}, address=lights.address)
    info.name = CODE
    with (
        patch(f"{CONTROLLER}.bluetooth.async_last_service_info", return_value=info),
        pytest.raises(HomeAssistantError) as err,
    ):
        await call(hass, "turn_on")

    assert err.value.translation_key == "cannot_connect"
    assert lights.connections == 0


async def test_unknown_effect(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "turn_on", effect="steady")

    assert err.value.translation_key == "unknown_effect"
    assert lights.connections == 0


def test_debug_logging_leaves_out_libraries_that_log_the_code() -> None:
    manifest = Path(__file__).parent.parent / (
        "custom_components/annas_lights/manifest.json"
    )
    assert "loggers" not in json.loads(manifest.read_text())


@pytest.mark.parametrize("name", [CODE, "Another name", None])
async def test_refused_code_asks_for_a_new_one(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    name: str | None,
) -> None:
    lights.code = OTHER_CODE
    lights.name = name
    lights.advertise(hass)

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "turn_on")

    assert err.value.translation_key == "login_refused"
    assert lights.received == []
    assert loaded.data["code"] == CODE
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == "reauth"


async def test_commands_wait_for_each_other(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await asyncio.gather(
        call(hass, "turn_on"),
        call(hass, "turn_on", effect="Steady on"),
        call(hass, "turn_off"),
    )

    assert len(lights.received) == 4
    assert lights.connections == 3


async def test_two_sets_with_the_same_code(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    connections: dict[str, Lights],
) -> None:
    other = connections[OTHER_ADDRESS] = Lights(address=OTHER_ADDRESS)
    other.advertise(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Anna's Lights 90AB",
        unique_id=OTHER_ADDRESS,
        data={"address": OTHER_ADDRESS, "code": CODE},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await call(hass, "turn_on", entity_id="light.anna_s_lights_90ab")

    assert other.received == [ON]
    assert lights.received == []
    assert shown(hass).state == "unknown"


async def test_out_of_reach_and_back(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")
    later = FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 60

    with patch_bluetooth_time(time.monotonic() + later):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=later))
        await hass.async_block_till_done()
    assert shown(hass).state == "unavailable"

    lights.advertise(hass)
    await hass.async_block_till_done()
    assert shown(hass).state == "on"


async def test_setup_without_the_lights(
    hass: HomeAssistant, entry: MockConfigEntry, connections: dict[str, Lights]
) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert shown(hass).state == "unavailable"

    lights = connections[ADDRESS] = Lights()
    lights.advertise(hass)
    await hass.async_block_till_done()
    assert shown(hass).state == "unknown"


async def test_lights_that_left_just_before_a_command(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    with (
        patch(
            "custom_components.annas_lights.controller.bluetooth"
            ".async_last_service_info",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await call(hass, "turn_on")

    assert err.value.translation_key == "cannot_connect"


async def test_restores_what_was_sent_last(
    hass: HomeAssistant, lights: Lights, entry: MockConfigEntry
) -> None:
    # The lights were out of reach when Home Assistant stopped.
    stored = {"is_on": True, "brightness": 77, "effect": "Slo-glo"}
    mock_restore_cache_with_extra_data(
        hass, [(State(ENTITY_ID, "unavailable"), stored)]
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = shown(hass)
    assert state.state == "on"
    assert state.attributes["brightness"] == 77
    assert state.attributes["effect"] == "Slo-glo"

    await call(hass, "turn_off")
    data = await async_mock_restore_state_shutdown_restart(hass)
    last = data.async_get_stored_state(ENTITY_ID)
    assert last is not None
    assert last.extra_data is not None
    assert last.extra_data.as_dict() == {
        **stored,
        "is_on": False,
    }


async def test_unload(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(loaded.entry_id)

    assert loaded.state is ConfigEntryState.NOT_LOADED
    assert shown(hass).state == "unavailable"


async def test_code_stays_out_of_the_log(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lights.failures = ["12", "11", "disconnect"]
    await call(hass, "turn_on")

    ours = [r for r in caplog.records if r.name.startswith("custom_components")]
    assert ours
    assert not [r for r in ours if CODE in r.getMessage()]
