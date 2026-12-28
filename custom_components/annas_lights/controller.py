"""The Bluetooth connection to one controller, open only while it is needed.

The controller takes one connection at a time. Closing it right after a command
keeps the app usable and does not hold a connection of a Bluetooth proxy.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import logging
import secrets
from typing import Final

from bleak.exc import BleakError
from bleak_retry_connector import (
    BLEAK_RETRY_EXCEPTIONS,
    BleakClientWithServiceCache,
    establish_connection,
)

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import NAME
from .telink import (
    COMMAND_UUID,
    ENABLE_NOTIFY,
    LOGIN_UUID,
    NONCE_SIZE,
    NOTIFY_UUID,
    Command,
    LoginRefusedError,
    Session,
    controller_id,
    is_telink,
    is_valid_code,
    login_request,
)

_LOGGER = logging.getLogger(__name__)

CONNECT_ATTEMPTS: Final = 3
SESSION_ATTEMPTS: Final = 2
SESSION_TIMEOUT: Final = 20

# The controller does not confirm a command, so give it time to take it in.
CONNECT_PAUSE: Final = 0.5
COMMAND_PAUSE: Final = 0.5
CLOSE_PAUSE: Final = 1.0


class CannotConnectError(Exception):
    """The controller is out of reach or the connection failed."""


def advertised_code(hass: HomeAssistant, address: str) -> str | None:
    """Return the code the controller sends out as its name."""
    info = bluetooth.async_last_service_info(hass, address, connectable=True)
    # Without a name in the advertisement, Home Assistant fills in the address.
    if info is None or info.name == address or not is_valid_code(info.name):
        return None
    return info.name


class Controller:
    """Log in to one controller and send it commands."""

    def __init__(self, hass: HomeAssistant, address: str, code: str) -> None:
        """Remember how to reach the controller, without connecting yet."""
        self._hass = hass
        self._lock = asyncio.Lock()
        self.address = address
        self.code = code
        self.last_error: str | None = None

    async def async_login(self) -> None:
        """Check the code, without sending a command."""
        async with self._lock:
            await self._async_send(self.code, ())

    async def async_send(self, commands: Sequence[Command]) -> None:
        """Log in and send the commands in order.

        When the controller refuses the code, the code it sends out now is tried
        once, as that changes when the lights are paired again in the app.
        """
        async with self._lock:
            try:
                await self._async_send_with_newest_code(commands)
            except (CannotConnectError, LoginRefusedError) as err:
                self.last_error = type(err.__cause__ or err).__name__
                raise
            self.last_error = None

    async def _async_send_with_newest_code(self, commands: Sequence[Command]) -> None:
        # Read it first. Once connected, the name can change to an internal one.
        code = advertised_code(self._hass, self.address)
        try:
            await self._async_send(self.code, commands)
        except LoginRefusedError:
            if code is None or code == self.code:
                raise
            await self._async_send(code, commands)
            self.code = code

    async def _async_send(self, code: str, commands: Sequence[Command]) -> None:
        """Send again when the connection drops. Every command sets a fixed state."""
        for attempt in range(1, SESSION_ATTEMPTS + 1):
            controller, client = await self._async_connect()
            try:
                async with asyncio.timeout(SESSION_TIMEOUT):
                    await self._async_session(client, controller, code, commands)
            except BLEAK_RETRY_EXCEPTIONS as err:
                _LOGGER.debug("Attempt %s failed: %s", attempt, type(err).__name__)
                if attempt == SESSION_ATTEMPTS:
                    raise CannotConnectError from err
            else:
                return
            finally:
                await self._async_disconnect(client)

    async def _async_connect(self) -> tuple[bytes, BleakClientWithServiceCache]:
        """Connect, and return what the encryption needs from the advertisement."""
        info = bluetooth.async_last_service_info(
            self._hass, self.address, connectable=True
        )
        # Without the address in it, the controller would ignore every command.
        if info is None or not is_telink(info.manufacturer_data):
            raise CannotConnectError
        try:
            # The name ends up in log messages, so it is not the one with the code.
            client = await establish_connection(
                BleakClientWithServiceCache,
                info.device,
                NAME,
                max_attempts=CONNECT_ATTEMPTS,
            )
        except BLEAK_RETRY_EXCEPTIONS as err:
            raise CannotConnectError from err
        return controller_id(info.manufacturer_data), client

    async def _async_session(
        self,
        client: BleakClientWithServiceCache,
        controller: bytes,
        code: str,
        commands: Sequence[Command],
    ) -> None:
        await asyncio.sleep(CONNECT_PAUSE)
        nonce = secrets.token_bytes(NONCE_SIZE)
        await client.write_gatt_char(
            LOGIN_UUID, login_request(code, nonce), response=True
        )
        reply = bytes(await client.read_gatt_char(LOGIN_UUID))
        session = Session(
            controller, code, nonce, reply, sequence=secrets.randbelow(0xFFFF)
        )
        if not commands:
            return
        # The app does this first as well. The lights also work without it.
        try:
            await client.write_gatt_char(NOTIFY_UUID, ENABLE_NOTIFY, response=True)
        except BleakError as err:
            _LOGGER.debug("Notifications not enabled: %s", type(err).__name__)
        for index, command in enumerate(commands):
            if index:
                await asyncio.sleep(COMMAND_PAUSE)
            await client.write_gatt_char(
                COMMAND_UUID, session.encrypt(command), response=False
            )
        await asyncio.sleep(CLOSE_PAUSE)

    @staticmethod
    async def _async_disconnect(client: BleakClientWithServiceCache) -> None:
        try:
            await client.disconnect()
        except BLEAK_RETRY_EXCEPTIONS as err:
            _LOGGER.debug("Disconnect failed: %s", type(err).__name__)
