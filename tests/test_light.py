"""The light: what it sends, what it shows and what happens when that fails."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import json
import logging
from pathlib import Path
import time
from typing import Any
from unittest.mock import MagicMock, patch

from bleak.exc import BleakError
import pytest

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
    async_last_service_info,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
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

from custom_components.annas_lights.connection import CannotConnectError
from custom_components.annas_lights.const import DOMAIN
from custom_components.annas_lights.telink import EFFECTS, login_request, power

from .conftest import (
    ADDRESS,
    CODE,
    CONNECTION,
    CONTROLLER,
    ENTITY_ID,
    OTHER_ADDRESS,
    OTHER_CODE,
    Lights,
    settle,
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
    assert lights.received == []


async def test_on_and_off(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")
    assert shown(hass).state == "on"

    await call(hass, "turn_off")
    assert shown(hass).state == "off"
    assert lights.received == [ON, OFF]
    assert lights.connections == 1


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


async def test_turning_on_also_sends_what_is_shown(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on", effect="Slo-glo", brightness=128)
    await call(hass, "turn_off")
    lights.received.clear()

    await call(hass, "turn_on")

    assert lights.received == [ON, (0xF3, 0), (0xFA, 50)]
    assert shown(hass).attributes["effect"] == "Slo-glo"
    assert shown(hass).attributes["brightness"] == 128


async def test_dimming_does_not_start_the_effect_again(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on", effect="Slo-glo", brightness=128)
    lights.received.clear()

    await call(hass, "turn_on", brightness=255)
    await call(hass, "turn_on", effect="In waves")

    assert lights.received == [ON, (0xFA, 100), ON, (0xF1, 0)]


async def test_a_dropped_connection_is_tried_once_more(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.failures = ["12", "disconnect"]

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert lights.connections == 2


async def test_a_connection_that_ends_between_two_commands(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    write = lights.write_gatt_char

    async def write_and_drop(uuid: str, data: bytes, response: bool) -> None:
        await write(uuid, data, response)
        if lights.received == [ON] and lights.connections == 1:
            lights.drop()

    with patch.object(lights, "write_gatt_char", write_and_drop):
        await call(hass, "turn_on", effect="Steady on")

    assert lights.received == [ON, ON, (0xF7, 0)]
    assert lights.connections == 2


async def test_notifications_are_not_needed(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.failures = ["11"]
    lights.drop()
    await settle(hass)

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert lights.failures == []


async def test_failure_keeps_the_old_state(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")
    lights.failures = ["12", "12"]
    before = lights.connections

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "turn_off")

    assert err.value.translation_key == "cannot_connect"
    assert shown(hass).state == "on"
    assert lights.connections == before + 1


async def test_a_connected_phone_gives_an_error(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.refuse_connection = True
    lights.drop()

    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "turn_on")

    assert err.value.translation_key == "cannot_connect"


async def test_new_code_is_taken_over(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = lights.name = OTHER_CODE
    lights.advertise(hass)
    lights.drop()

    await call(hass, "turn_on")

    assert lights.received == [ON]
    assert loaded.data["code"] == OTHER_CODE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_new_code_that_is_shorter_through_a_proxy(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    proxy: Callable[[Lights], None],
) -> None:
    # Home Assistant keeps the longest name it received.
    lights.name = "JYmeshGP"
    proxy(lights)
    lights.code = lights.name = OTHER_CODE
    proxy(lights)
    # The name is not in every packet.
    lights.name = None
    proxy(lights)
    info = async_last_service_info(hass, ADDRESS, connectable=True)
    assert info is not None
    assert info.name == "JYmeshGP"

    lights.drop()
    await settle(hass)

    assert lights.is_connected
    assert loaded.data["code"] == OTHER_CODE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_new_code_that_the_proxy_did_not_receive(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    proxy: Callable[[Lights], None],
) -> None:
    proxy(lights)
    lights.code = lights.name = "987654"
    with patch(f"{CONTROLLER}.advertised_code", return_value="987654"):
        lights.drop()
        await settle(hass)

    assert lights.is_connected
    assert loaded.data["code"] == "987654"


async def test_new_code_ends_the_wait_after_a_refusal(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    proxy: Callable[[Lights], None],
) -> None:
    lights.code = OTHER_CODE
    lights.drop()
    await settle(hass)
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    before = lights.connections

    proxy(lights)
    await settle(hass)
    assert lights.connections == before

    lights.name = OTHER_CODE
    proxy(lights)
    await settle(hass)

    assert lights.is_connected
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

    with patch(f"{CONNECTION}.login_request", connected):
        lights.drop()
        await call(hass, "turn_on")

    assert loaded.data["code"] == OTHER_CODE


async def test_request_for_a_code_goes_away_when_it_is_found(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = OTHER_CODE
    lights.drop()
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
    info = MagicMock(manufacturer_data={}, address=lights.address, raw=None)
    info.name = CODE
    before = lights.connections
    lights.drop()
    with (
        patch(f"{CONNECTION}.bluetooth.async_last_service_info", return_value=info),
        pytest.raises(HomeAssistantError) as err,
    ):
        await call(hass, "turn_on")

    assert err.value.translation_key == "cannot_connect"
    assert lights.connections == before


async def test_unknown_effect(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "turn_on", effect="steady")

    assert err.value.translation_key == "unknown_effect"
    assert lights.received == []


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
    lights.drop()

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
    assert lights.connections == 1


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


async def silence(hass: HomeAssistant) -> None:
    """Let the time pass after which Bluetooth takes a device to be gone."""
    later = FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 60
    with patch_bluetooth_time(time.monotonic() + later):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=later))
        await settle(hass)


async def test_connected_lights_are_silent_and_in_reach(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    await call(hass, "turn_on")

    await silence(hass)

    assert shown(hass).state == "on"
    assert lights.connections == 1


async def test_out_of_reach_and_back(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    await call(hass, "turn_on")
    await silence(hass)

    lights.drop()
    await settle(hass)
    assert shown(hass).state == "unavailable"
    assert caplog.text.count("out of reach") == 1

    lights.advertise(hass)
    await settle(hass)
    assert shown(hass).state == "on"
    assert lights.is_connected
    assert lights.connections == 2
    assert caplog.text.count("The lights are back") == 1


async def test_connects_again_after_a_loss(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.drop()
    assert not lights.is_connected

    await settle(hass)

    assert lights.is_connected
    assert shown(hass).state != "unavailable"


async def test_keeps_trying_to_connect(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.refuse_connection = True
    with patch(f"{CONTROLLER}.FIRST_RETRY", 0):
        lights.drop()
        await settle(hass)
        assert not lights.is_connected

        lights.refuse_connection = False
        await settle(hass)

    assert lights.is_connected


async def test_waits_longer_after_each_failure(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    pauses: list[float] = []
    timeout = asyncio.timeout

    def record(delay: float | None) -> asyncio.Timeout:
        if delay is None:
            return timeout(None)
        pauses.append(delay)
        return timeout(0 if len(pauses) < 7 else None)

    lights.refuse_connection = True
    with patch(f"{CONTROLLER}.asyncio.timeout", record):
        lights.drop()
        for _ in range(5):
            await settle(hass)

    assert pauses == [10, 20, 40, 80, 160, 300, 300]


async def test_waits_after_a_connection_that_did_not_last(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    with patch(f"{CONTROLLER}.STABLE_AFTER", 60):
        lights.drop()
        await settle(hass)

    assert not lights.is_connected
    # A command does not wait for that.
    await call(hass, "turn_on")
    assert lights.is_connected


async def test_an_unexpected_error_does_not_end_it(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    lights: Lights,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        patch(f"{CONTROLLER}.FIRST_RETRY", 0),
        patch(f"{CONNECTION}.login_request", side_effect=[OSError(ADDRESS)]),
    ):
        lights.drop()
        await settle(hass)
    assert "Unexpected error: OSError" in caplog.text
    assert ADDRESS not in caplog.text
    caplog.clear()

    await settle(hass)
    assert lights.is_connected


async def test_a_loss_during_the_login(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    write = lights.write_gatt_char

    async def lose(uuid: str, data: bytes, response: bool) -> None:
        if uuid.endswith("11"):
            lights.refuse_connection = True
            lights.drop()
            raise BleakError
        await write(uuid, data, response)

    with patch.object(lights, "write_gatt_char", lose):
        lights.drop()
        await settle(hass)

    assert not loaded.runtime_data.connected


async def test_stopping_does_not_wait_for_a_connection(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    async def never(*args: Any, **kwargs: Any) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)

    with patch(f"{CONNECTION}.establish_connection", never):
        lights.drop()
        command = hass.async_create_task(
            loaded.runtime_data.async_send([power(on=True)])
        )
        await asyncio.sleep(0)
        stop = loaded.runtime_data.async_stop
        async with asyncio.timeout(1):
            first = hass.async_create_task(stop())
            await asyncio.sleep(0.02)
            await stop()
            await first
        with pytest.raises(CannotConnectError):
            await command


async def test_the_last_command_gets_time_to_arrive(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    with patch(f"{CONNECTION}.CLOSE_PAUSE", 0.1):
        await call(hass, "turn_off")
        sent = time.monotonic()
        assert await hass.config_entries.async_unload(loaded.entry_id)

    assert not lights.is_connected
    assert time.monotonic() - sent > 0.05


async def test_shows_the_new_state_right_away(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    states: list[str] = []
    write = lights.write_gatt_char

    async def slow(uuid: str, data: bytes, response: bool) -> None:
        states.append(shown(hass).state)
        await write(uuid, data, response)

    with patch.object(lights, "write_gatt_char", slow):
        await call(hass, "turn_on")

    assert states == ["on"]


async def test_stays_disconnected_after_it_stopped(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    controller = loaded.runtime_data
    assert await hass.config_entries.async_unload(loaded.entry_id)

    # A command that was still waiting for its turn.
    with pytest.raises(CannotConnectError):
        await controller.async_send([power(on=True)])

    assert not lights.is_connected


async def test_a_late_report_about_the_refused_connection(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    refused: list[Any] = []

    def login(code: str, nonce: bytes) -> bytes:
        refused.append(lights.on_disconnect)
        return login_request(code, nonce)

    lights.code = lights.name = OTHER_CODE
    lights.advertise(hass)
    with patch(f"{CONNECTION}.login_request", login):
        lights.drop()
        await settle(hass)
    assert lights.is_connected

    refused[0](lights)

    assert loaded.runtime_data.connected


async def test_tries_again_after_a_refusal(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = OTHER_CODE
    with patch(f"{CONTROLLER}.LAST_RETRY", 0):
        lights.drop()
        await settle(hass)
        assert not lights.is_connected

        lights.code = CODE
        await settle(hass)

    assert lights.is_connected


async def test_a_refusal_that_does_not_last(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = OTHER_CODE
    lights.drop()
    await settle(hass)
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    lights.code = CODE
    await call(hass, "turn_on")

    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.parametrize("stop", ["unload", "shutdown"])
async def test_disconnects_when_it_stops(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights, stop: str
) -> None:
    if stop == "unload":
        assert await hass.config_entries.async_unload(loaded.entry_id)
    else:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await settle(hass)

    assert not lights.is_connected
    assert lights.connections == 1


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
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.drop()
    with (
        patch(
            "custom_components.annas_lights.connection.bluetooth"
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
        "entry_id": entry.entry_id,
    }


@pytest.mark.parametrize("same", [True, False])
async def test_lights_that_are_added_again_start_without_a_state(
    hass: HomeAssistant, lights: Lights, entry: MockConfigEntry, same: bool
) -> None:
    stored = {
        "is_on": True,
        "brightness": 77,
        "effect": "Slo-glo",
        "entry_id": entry.entry_id if same else "removed",
    }
    mock_restore_cache_with_extra_data(hass, [(State(ENTITY_ID, "on"), stored)])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)

    assert shown(hass).state == ("on" if same else "unknown")
    await call(hass, "turn_on")
    assert lights.received == ([ON, (0xF3, 0), (0xFA, 30)] if same else [ON])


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
