"""Stay connected to one controller, so that the lights react right away.

The controller takes one connection at a time and sends out nothing while it is
connected. The lights are therefore in reach when they are connected or when
Home Assistant receives them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import contextlib
import logging
from typing import Final

from homeassistant.components import bluetooth
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_CODE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback

from .connection import (
    CannotConnectError,
    Connection,
    advertised_code,
    received_code,
)
from .telink import Command, LoginRefusedError

_LOGGER = logging.getLogger(__name__)

SEND_ATTEMPTS: Final = 2

# After a loss the controller first has to send itself out again.
RECONNECT_PAUSE: Final = 5
FIRST_RETRY: Final = 10
LAST_RETRY: Final = 300

# A connection that ends sooner counts as a failed one.
STABLE_AFTER: Final = 60


class Controller:
    """The connection of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry[Controller]) -> None:
        """Prepare, without connecting yet."""
        self._hass = hass
        self._entry = entry
        self._connection: Connection | None = None
        self._received = False
        self._received_code: str | None = None
        self._was_available = False
        self._stopped = False
        self._opened_at = float("-inf")
        self._connecting: asyncio.Timeout | None = None
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._listener: Callable[[], None] | None = None
        self.address: str = entry.data[CONF_ADDRESS]
        self.last_error: str | None = None
        self.signal_strength: int | None = None
        self.product_id: bytes | None = None

    @property
    def connected(self) -> bool:
        """Tell whether a command can be sent right away."""
        return self._connection is not None and self._connection.is_open

    @property
    def available(self) -> bool:
        """Tell whether the lights are in reach."""
        return self.connected or self._received

    @callback
    def async_start(self) -> None:
        """Follow whether the lights are in reach, and connect when they are."""
        self._received = self._was_available = bluetooth.async_address_present(
            self._hass, self.address, connectable=True
        )
        for remove in (
            bluetooth.async_track_unavailable(
                self._hass, self._async_not_received, self.address, connectable=True
            ),
            bluetooth.async_register_callback(
                self._hass,
                self._async_received,
                bluetooth.BluetoothCallbackMatcher(
                    address=self.address, connectable=True
                ),
                bluetooth.BluetoothScanningMode.PASSIVE,
            ),
            bluetooth.async_register_advertisement_callback(
                self._hass, self._async_packet, self.address
            ),
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_ha_stops),
        ):
            self._entry.async_on_unload(remove)
        self._task = self._entry.async_create_background_task(
            self._hass, self._async_stay_connected(), "Anna's Lights connection"
        )

    async def async_stop(self) -> None:
        """Disconnect for good, which frees the lights for the app."""
        self._stopped = True
        if self._connecting is not None and not self._connecting.expired():
            self._connecting.reschedule(self._hass.loop.time())
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])
        async with self._lock:
            if self._connection is not None:
                await self._connection.async_close()

    @callback
    def async_listen(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call the listener when the lights come in reach or leave."""
        self._listener = listener

        @callback
        def remove() -> None:
            self._listener = None

        return remove

    async def async_send(self, commands: Sequence[Command]) -> None:
        """Send the commands, again when the connection turns out to be gone.

        Sending twice does no harm, as every command sets a fixed state.
        """
        async with self._lock:
            for attempt in range(1, SEND_ATTEMPTS + 1):
                connection = await self._async_connect()
                try:
                    await connection.async_send(commands)
                except CannotConnectError as err:
                    await connection.async_close()
                    self._async_lost()
                    if attempt == SEND_ATTEMPTS:
                        self._set_error(err)
                        raise
                else:
                    return

    async def _async_stay_connected(self) -> None:
        """Connect again after a loss, with longer pauses while that fails."""
        retry = FIRST_RETRY
        while True:
            self._wake.clear()
            pause = None
            if self._received and not self.connected:
                try:
                    async with self._lock:
                        await self._async_connect()
                except LoginRefusedError:
                    _LOGGER.debug("Waiting for a new code")
                    pause = LAST_RETRY
                except CannotConnectError:
                    pause = retry
                except Exception as err:
                    # Its text can hold the address, so log only what it is.
                    _LOGGER.error("Unexpected error: %s", type(err).__name__)  # noqa: TRY400
                    self._set_error(err)
                    pause = retry
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(pause):
                    await self._wake.wait()
            if self._hass.loop.time() - self._opened_at >= STABLE_AFTER:
                retry = FIRST_RETRY if pause is None else min(retry * 2, LAST_RETRY)
            elif not self.connected:
                if pause is None:
                    await asyncio.sleep(retry)
                retry = min(retry * 2, LAST_RETRY)
            await asyncio.sleep(RECONNECT_PAUSE)

    async def _async_connect(self) -> Connection:
        """Return an open connection. When refused, try the codes sent out now.

        The code changes when the lights are paired again in the app.
        """
        if self._connection is not None and self._connection.is_open:
            return self._connection
        if self._stopped:
            raise CannotConnectError
        # Read it first. Once connected, the name can change to an internal one.
        stored = self._entry.data[CONF_CODE]
        codes = dict.fromkeys(
            (stored, self._received_code, advertised_code(self._hass, self.address))
        )
        try:
            connection = await self._async_open_first([code for code in codes if code])
        except LoginRefusedError as err:
            self._set_error(err)
            self._entry.async_start_reauth(self._hass)
            raise
        except CannotConnectError as err:
            self._set_error(err)
            raise
        self._connection = connection
        self._opened_at = self._hass.loop.time()
        self.signal_strength = connection.signal_strength
        self.product_id = connection.product_id
        self.last_error = None
        self._async_end_reauth()
        self._async_update()
        return connection

    async def _async_open_first(self, codes: list[str]) -> Connection:
        """Open a connection with the first code that is accepted, and save it."""
        for code in codes:
            try:
                connection = await self._async_open(code)
            except LoginRefusedError:
                continue
            if code != self._entry.data[CONF_CODE]:
                self._async_save_code(code)
            return connection
        raise LoginRefusedError

    async def _async_open(self, code: str) -> Connection:
        """Open a new connection. Stopping does not wait for this."""
        connection = Connection(self._hass, self.address, self._async_lost)
        try:
            async with asyncio.timeout(None) as self._connecting:
                await connection.async_open(code)
        except TimeoutError as err:
            raise CannotConnectError from err
        finally:
            self._connecting = None
        return connection

    def _set_error(self, err: Exception) -> None:
        self.last_error = type(err.__cause__ or err).__name__

    @callback
    def _async_save_code(self, code: str) -> None:
        self._hass.config_entries.async_update_entry(
            self._entry, data={**self._entry.data, CONF_CODE: code}
        )

    @callback
    def _async_end_reauth(self) -> None:
        """Take back the request for a code, as the lights accepted one."""
        for flow in list(
            self._entry.async_get_active_flows(self._hass, {SOURCE_REAUTH})
        ):
            self._hass.config_entries.flow.async_abort(flow["flow_id"])

    @callback
    def _async_received(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if not self._received:
            self._received = True
            self._wake.set()
            self._async_update()

    @callback
    def _async_packet(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        """Remember the code, and try it at once when it is a new one."""
        code = received_code(service_info)
        if code is None or code == self._received_code:
            return
        self._received_code = code
        if code != self._entry.data[CONF_CODE] and not self.connected:
            self._wake.set()

    @callback
    def _async_not_received(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        self._received = False
        self._async_update()

    @callback
    def _async_lost(self) -> None:
        self._wake.set()
        self._async_update()

    @callback
    def _async_update(self) -> None:
        """Log a change once, and let the light show it."""
        if self.available == self._was_available:
            return
        self._was_available = self.available
        _LOGGER.info("The lights are %s", "back" if self.available else "out of reach")
        if self._listener is not None:
            self._listener()

    async def _async_ha_stops(self, event: Event) -> None:
        await self.async_stop()
