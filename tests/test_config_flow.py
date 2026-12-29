"""Adding lights: found by Home Assistant, chosen by hand, and a new code."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.annas_lights.const import DOMAIN

from .conftest import (
    ADDRESS,
    CODE,
    CONNECTION,
    ENTITY_ID,
    OTHER_ADDRESS,
    OTHER_CODE,
    TITLE,
    Lights,
    settle,
)


async def discovered(hass: HomeAssistant) -> dict[str, Any]:
    """Return the only flow Home Assistant started for received lights."""
    await hass.async_block_till_done(wait_background_tasks=True)
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == "bluetooth"
    return flow


async def step(
    hass: HomeAssistant, flow: Any, data: dict[str, Any] | None = None
) -> Any:
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], data or {})
    await hass.async_block_till_done()
    return result


def assert_added(result: Any, code: str = CODE) -> None:
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {"address": ADDRESS, "code": code}
    assert result["result"].unique_id == ADDRESS


# A passive scanner only gets the first part, without the product id.
@pytest.mark.parametrize("product", [b"\x04\x00\x01\x02\x00", b""])
async def test_lights_are_found_and_added(
    hass: HomeAssistant, connections: dict[str, Lights], product: bytes
) -> None:
    lights = connections[ADDRESS] = Lights(product=product)
    lights.advertise(hass)

    flow = await discovered(hass)
    assert flow["step_id"] == "confirm"
    assert flow["context"]["title_placeholders"] == {"name": TITLE}
    assert lights.connections == 0

    assert_added(await step(hass, flow))
    assert lights.received == []
    assert hass.states.get(ENTITY_ID) is not None


async def test_other_telink_lamps_are_not_reported(
    hass: HomeAssistant, connections: dict[str, Lights]
) -> None:
    Lights(product=b"\x07\x00\x01\x02\x00").advertise(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_known_lights_are_not_reported_again(
    hass: HomeAssistant, entry: MockConfigEntry, lights: Lights
) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_two_sets_are_found_apart(
    hass: HomeAssistant, lights: Lights, connections: dict[str, Lights]
) -> None:
    connections[OTHER_ADDRESS] = Lights(address=OTHER_ADDRESS)
    connections[OTHER_ADDRESS].advertise(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        result = await step(hass, flow)
        assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {entry.title for entry in hass.config_entries.async_entries(DOMAIN)} == {
        TITLE,
        "Anna's Lights 90AB",
    }


@pytest.mark.parametrize("name", ["Another name", None])
async def test_asks_for_the_code_when_the_name_is_not_it(
    hass: HomeAssistant, connections: dict[str, Lights], name: str | None
) -> None:
    lights = connections[ADDRESS] = Lights(name=name)
    lights.advertise(hass)

    result = await step(hass, await discovered(hass))
    assert result["step_id"] == "code"
    assert result["errors"] == {}

    for wrong in (OTHER_CODE, " ", "x" * 17):
        result = await step(hass, result, {"code": wrong})
        assert result["step_id"] == "code"
        assert result["errors"] == {"base": "invalid_code"}

    assert_added(await step(hass, result, {"code": f" {CODE} "}))


async def test_a_wrong_code_is_not_saved_when_the_advertised_one_works(
    hass: HomeAssistant, connections: dict[str, Lights]
) -> None:
    lights = connections[ADDRESS] = Lights(name="Another name")
    lights.advertise(hass)
    result = await step(hass, await discovered(hass))
    lights.name = CODE
    lights.advertise(hass)

    result = await step(hass, result, {"code": OTHER_CODE})

    assert result["errors"] == {"base": "invalid_code"}


async def test_a_shorter_code_through_a_proxy(
    hass: HomeAssistant,
    connections: dict[str, Lights],
    proxy: Callable[[Lights], None],
) -> None:
    lights = connections[ADDRESS] = Lights(name="JYmeshGP")
    proxy(lights)
    lights.name = CODE
    proxy(lights)

    assert_added(await step(hass, await discovered(hass)))
    # Once to check the code and once to stay connected.
    assert lights.connections == 2


async def test_a_refused_code_is_not_tried_again(
    hass: HomeAssistant,
    connections: dict[str, Lights],
    proxy: Callable[[Lights], None],
) -> None:
    lights = connections[ADDRESS] = Lights(name="JYmeshGP")
    proxy(lights)
    flow = await discovered(hass)

    with patch(f"{CONNECTION}.LISTEN_TIME", 5):
        adding = hass.async_create_task(step(hass, flow))
        for _ in range(30):
            await asyncio.sleep(0)
        proxy(lights)
        result = await adding

    assert result["step_id"] == "code"
    assert lights.connections == 1


async def test_a_code_that_comes_in_after_the_refusal(
    hass: HomeAssistant,
    connections: dict[str, Lights],
    proxy: Callable[[Lights], None],
) -> None:
    lights = connections[ADDRESS] = Lights(name="JYmeshGP")
    proxy(lights)
    lights.name = None
    proxy(lights)
    flow = await discovered(hass)

    with patch(f"{CONNECTION}.LISTEN_TIME", 5):
        adding = hass.async_create_task(step(hass, flow))
        for _ in range(30):
            await asyncio.sleep(0)
        proxy(lights)
        lights.name = CODE
        proxy(lights)
        assert_added(await adding)


async def test_connection_error_can_be_tried_again(
    hass: HomeAssistant, lights: Lights
) -> None:
    lights.refuse_connection = True
    result = await step(hass, await discovered(hass))
    assert result["step_id"] == "confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    lights.refuse_connection = False
    assert_added(await step(hass, result))


async def test_unexpected_error_can_be_tried_again(
    hass: HomeAssistant, lights: Lights
) -> None:
    flow = await discovered(hass)
    with patch(f"{CONNECTION}.login_request", side_effect=ValueError):
        result = await step(hass, flow)
    assert result["errors"] == {"base": "unknown"}

    assert_added(await step(hass, result))


async def start_by_hand(hass: HomeAssistant) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def test_add_by_hand(hass: HomeAssistant, connections: dict[str, Lights]) -> None:
    # Another product id, so Home Assistant does not report these by itself.
    lights = connections[ADDRESS] = Lights(product=b"\x07\x00\x01\x02\x00")
    lights.advertise(hass)
    result = await start_by_hand(hass)
    assert result["step_id"] == "user"

    lights.refuse_connection = True
    result = await step(hass, result, {"address": ADDRESS})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    lights.refuse_connection = False
    assert_added(await step(hass, result, {"address": ADDRESS}))


async def test_add_by_hand_while_the_lights_are_also_reported(
    hass: HomeAssistant, lights: Lights
) -> None:
    await discovered(hass)
    result = await start_by_hand(hass)

    assert_added(await step(hass, result, {"address": ADDRESS}))
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_chosen_lights_that_left_in_the_meantime(
    hass: HomeAssistant, lights: Lights
) -> None:
    result = await start_by_hand(hass)
    with patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address",
        return_value=None,
    ):
        result = await step(hass, result, {"address": ADDRESS})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    assert_added(await step(hass, result, {"address": ADDRESS}))


async def test_nothing_to_choose_from(
    hass: HomeAssistant, entry: MockConfigEntry, lights: Lights
) -> None:
    result = await start_by_hand(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_lights_added_in_the_meantime(
    hass: HomeAssistant, lights: Lights
) -> None:
    result = await start_by_hand(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS).add_to_hass(hass)

    result = await step(hass, result, {"address": ADDRESS})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_new_code(
    hass: HomeAssistant, loaded: MockConfigEntry, lights: Lights
) -> None:
    lights.code = OTHER_CODE
    lights.drop()
    await settle(hass)
    (result,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert result["step_id"] == "reauth_confirm"

    result = await step(hass, result, {"code": CODE})
    assert result["description_placeholders"]["name"] == TITLE
    assert result["errors"] == {"base": "invalid_code"}

    result = await step(hass, result, {"code": OTHER_CODE})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded.data == {"address": ADDRESS, "code": OTHER_CODE}
