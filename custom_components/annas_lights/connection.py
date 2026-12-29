"""One Bluetooth connection to a controller, logged in and ready for commands."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import logging
import secrets
from typing import Final

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import (
    BLEAK_RETRY_EXCEPTIONS,
    BleakClientWithServiceCache,
    establish_connection,
)
from bluetooth_data_tools import parse_advertisement_data_bytes

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import NAME
from .telink import (
    COMMAND_UUID,
    ENABLE_NOTIFY,
    LOGIN_UUID,
    NONCE_SIZE,
    NOTIFY_UUID,
    Command,
    Session,
    controller_id,
    is_telink,
    is_valid_code,
    login_request,
    product_id,
)

_LOGGER = logging.getLogger(__name__)

CONNECT_ATTEMPTS: Final = 3
TIMEOUT: Final = 20

# The controller does not confirm a command, so give it time to take it in.
CONNECT_PAUSE: Final = 0.5
COMMAND_PAUSE: Final = 0.2
CLOSE_PAUSE: Final = 1.0

# Long enough for the lights to send themselves out again after a refusal.
LISTEN_TIME: Final = 5


class CannotConnectError(Exception):
    """The controller is out of reach or the connection failed."""


def received_code(info: bluetooth.BluetoothServiceInfoBleak) -> str | None:
    """Return the code in the packet itself.

    Home Assistant keeps the longest name it received, so a new code that is
    shorter does not show up there. Not every Bluetooth adapter hands over the
    packet, and not every packet has the name.
    """
    if info.raw is None:
        return None
    name = parse_advertisement_data_bytes(info.raw)[0]
    return name if name and is_valid_code(name) else None


def advertised_code(hass: HomeAssistant, address: str) -> str | None:
    """Return the code the controller sends out as its name."""
    info = bluetooth.async_last_service_info(hass, address, connectable=True)
    if info is None:
        return None
    if (code := received_code(info)) is not None:
        return code
    # Without a name in the advertisement, Home Assistant fills in the address.
    if info.name == address or not is_valid_code(info.name):
        return None
    return info.name


async def async_listen_for_code(hass: HomeAssistant, address: str) -> str | None:
    """Wait a moment for a packet with the code in it."""
    found: asyncio.Future[str] = hass.loop.create_future()

    @callback
    def received(info: bluetooth.BluetoothServiceInfoBleak) -> None:
        if not found.done() and (code := received_code(info)) is not None:
            found.set_result(code)

    remove = bluetooth.async_register_advertisement_callback(hass, received, address)
    try:
        async with asyncio.timeout(LISTEN_TIME):
            return await found
    except TimeoutError:
        return None
    finally:
        remove()


class Connection:
    """Connect to one controller, log in and send it commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        on_lost: Callable[[], None] | None = None,
    ) -> None:
        """Remember how to reach the controller, without connecting yet."""
        self._hass = hass
        self._address = address
        self._on_lost = on_lost
        self._client: BleakClientWithServiceCache | None = None
        self._session: Session | None = None
        self._last_command = 0.0
        self.signal_strength: int | None = None
        self.product_id: bytes | None = None

    @property
    def is_open(self) -> bool:
        """Tell whether the controller accepted the login and is still there."""
        return self._session is not None

    async def async_open(self, code: str) -> None:
        """Connect and log in. When this raises, nothing stays open."""
        info = bluetooth.async_last_service_info(
            self._hass, self._address, connectable=True
        )
        # Without the address in it, the controller would ignore every command.
        if info is None or not is_telink(info.manufacturer_data):
            raise CannotConnectError
        self.signal_strength = info.rssi
        self.product_id = product_id(info.manufacturer_data)
        try:
            # The name ends up in log messages, so it is not the one with the code.
            self._client = await establish_connection(
                BleakClientWithServiceCache,
                info.device,
                NAME,
                disconnected_callback=self._handle_disconnect,
                max_attempts=CONNECT_ATTEMPTS,
            )
            async with asyncio.timeout(TIMEOUT):
                session = await self._async_login(
                    self._client, controller_id(info.manufacturer_data), code
                )
            # A loss during the login was not reported, as nothing was open yet.
            if not self._client.is_connected:
                raise CannotConnectError
            self._session = session
        except BLEAK_RETRY_EXCEPTIONS as err:
            raise CannotConnectError from err
        finally:
            if self._session is None:
                await self.async_close()

    async def async_send(self, commands: Sequence[Command]) -> None:
        """Send the commands in order."""
        try:
            async with asyncio.timeout(TIMEOUT):
                for command in commands:
                    await self._async_pause(COMMAND_PAUSE)
                    if self._client is None or self._session is None:
                        raise CannotConnectError
                    await self._client.write_gatt_char(
                        COMMAND_UUID, self._session.encrypt(command), response=False
                    )
                    self._last_command = self._hass.loop.time()
        except BLEAK_RETRY_EXCEPTIONS as err:
            raise CannotConnectError from err

    async def async_close(self) -> None:
        """Disconnect, once the last command had time to arrive."""
        client, self._client = self._client, None
        was_open, self._session = self.is_open, None
        if client is None:
            return
        try:
            if was_open:
                await self._async_pause(CLOSE_PAUSE)
        finally:
            try:
                await client.disconnect()
            except BLEAK_RETRY_EXCEPTIONS as err:
                _LOGGER.debug("Disconnect failed: %s", type(err).__name__)

    async def _async_pause(self, seconds: float) -> None:
        """Wait until this long after the last command."""
        await asyncio.sleep(self._last_command + seconds - self._hass.loop.time())

    def _handle_disconnect(self, client: BleakClient) -> None:
        """Report a connection that was in use. Closing it is no loss."""
        if self.is_open:
            self._session = None
            if self._on_lost is not None:
                self._on_lost()

    @staticmethod
    async def _async_login(
        client: BleakClientWithServiceCache, controller: bytes, code: str
    ) -> Session:
        await asyncio.sleep(CONNECT_PAUSE)
        nonce = secrets.token_bytes(NONCE_SIZE)
        await client.write_gatt_char(
            LOGIN_UUID, login_request(code, nonce), response=True
        )
        reply = bytes(await client.read_gatt_char(LOGIN_UUID))
        session = Session(
            controller, code, nonce, reply, sequence=secrets.randbelow(0xFFFF)
        )
        # The app does this first as well. The lights also work without it.
        try:
            await client.write_gatt_char(NOTIFY_UUID, ENABLE_NOTIFY, response=True)
        except BleakError as err:
            _LOGGER.debug("Notifications not enabled: %s", type(err).__name__)
        return session


async def async_check_code(hass: HomeAssistant, address: str, code: str) -> None:
    """Log in once, without sending a command."""
    connection = Connection(hass, address)
    await connection.async_open(code)
    await connection.async_close()
