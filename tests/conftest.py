"""Shared fixtures: simulated lights that check the login and decrypt commands."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from dataclasses import dataclass, field
import time
from typing import Any
from unittest.mock import MagicMock, patch

from bleak.exc import BleakError
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from habluetooth import BaseHaRemoteScanner, HaBluetoothConnector, get_manager
import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
    inject_advertisement_with_time_and_source,
)

from custom_components.annas_lights.const import DOMAIN

ADDRESS = "AA:BB:CC:DD:EE:FF"
OTHER_ADDRESS = "12:34:56:78:90:AB"
CODE = "4821"
OTHER_CODE = "7305"
TITLE = "Anna's Lights EEFF"
ENTITY_ID = "light.anna_s_lights_eeff"

CONNECTION = "custom_components.annas_lights.connection"
CONTROLLER = "custom_components.annas_lights.controller"


def encrypt(key: bytes, block: bytes) -> bytes:
    """AES with all bytes reversed, written apart from the integration."""
    encryptor = Cipher(algorithms.AES(key[::-1]), modes.ECB()).encryptor()
    return encryptor.update(block[::-1])[::-1]


@dataclass
class Lights:
    """A set of lights. ``received`` has the decrypted opcodes and parameters."""

    address: str = ADDRESS
    code: str = CODE
    name: str | None = CODE
    product: bytes = b"\x04\x00\x01\x02\x00"
    received: list[tuple[int, int]] = field(default_factory=list)
    connections: int = 0
    is_connected: bool = False
    # The writes to a characteristic that fail, by the end of its UUID.
    failures: list[str] = field(default_factory=list)
    refuse_connection: bool = False
    on_disconnect: Callable[[Any], None] | None = None
    _key: bytes = b""
    _reply: bytes = b""
    _last_sequence: int = 0

    @property
    def controller(self) -> bytes:
        return bytes.fromhex(self.address.replace(":", ""))[::-1][:4]

    @property
    def manufacturer_data(self) -> dict[int, bytes]:
        return {0x0211: b"\x11\x02" + self.controller + self.product}

    def advertise(self, hass: HomeAssistant) -> None:
        device = generate_ble_device(address=self.address, name=self.name, details={})
        data = generate_advertisement_data(
            local_name=self.name, manufacturer_data=self.manufacturer_data, rssi=-70
        )
        inject_advertisement_with_time_and_source(
            hass, device, data, time.monotonic(), "local"
        )

    def packet(self) -> bytes:
        """Return the advertisement the way it goes through the air."""
        name = b"" if self.name is None else self.name.encode()
        data = self.manufacturer_data[0x0211]
        parts = [b"\xff\x11\x02" + data, *([b"\x09" + name] if name else [])]
        return b"".join(bytes([len(part)]) + part for part in parts)

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool) -> None:
        assert self.is_connected
        end = uuid[-2:]
        if end in self.failures:
            self.failures.remove(end)
            raise BleakError("dropped")
        if end == "14":
            self._login(data)
        elif end == "12":
            self._command(data)
        else:
            assert end == "11", "never touch another characteristic"

    async def read_gatt_char(self, uuid: str) -> bytearray:
        assert uuid.endswith("14")
        return bytearray(self._reply)

    async def disconnect(self) -> None:
        self.drop()
        if "disconnect" in self.failures:
            self.failures.remove("disconnect")
            raise BleakError("gone")

    def drop(self) -> None:
        """End the connection, which Bluetooth reports to who opened it."""
        if self.is_connected:
            self.is_connected = False
            assert self.on_disconnect is not None
            self.on_disconnect(self)

    def _login(self, data: bytes) -> None:
        nonce, proof = data[1:9], data[9:17]
        name = self.code.encode().ljust(16, b"\x00")
        mesh = bytes(
            a ^ b for a, b in zip(name, b"123".ljust(16, b"\x00"), strict=True)
        )
        if data[0] != 0x0C or proof != encrypt(nonce.ljust(16, b"\x00"), mesh)[:8]:
            self._reply = b"\x0e" + bytes(16)
            return
        own = bytes(range(16, 24))
        self._key = encrypt(mesh, nonce + own)
        self._last_sequence = 0
        self._reply = b"\x0d" + own + bytes(8)

    def _command(self, data: bytes) -> None:
        assert len(data) == 20
        assert int.from_bytes(data[:3], "little") > self._last_sequence
        self._last_sequence = int.from_bytes(data[:3], "little")
        iv = self.controller + b"\x01" + data[:3]
        stream = encrypt(self._key, (b"\x00" + iv).ljust(16, b"\x00"))
        body = bytes(a ^ b for a, b in zip(data[5:], stream, strict=False))
        check = encrypt(self._key, (iv + b"\x0f").ljust(16, b"\x00"))
        padded = body.ljust(16, b"\x00")
        check = encrypt(
            self._key, bytes(a ^ b for a, b in zip(check, padded, strict=True))
        )
        assert data[3:5] == check[:2], "wrong signature"
        assert body[:2] == b"\x00\x00", "only for the connected controller"
        assert body[3:5] == b"\x11\x02"
        assert body[6:] == bytes(9)
        opcode = body[2]
        # Nothing else, so never a reset, a new address or a group.
        assert opcode in {0xD0, *range(0xF0, 0xF8), 0xFA}
        self.received.append((opcode, body[5]))


@pytest.fixture(autouse=True, scope="session")
def bluetooth_history() -> Generator[None]:
    """Start without earlier devices. Reading them only works on Linux."""
    with (
        patch("bluetooth_adapters.systems.linux.LinuxAdapters.history", {}),
    ):
        yield


@pytest.fixture(autouse=True)
async def bluetooth(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    mock_bleak_scanner_start: MagicMock,
) -> None:
    """Load Bluetooth without an adapter. The tests hand it the advertisements."""
    assert await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def connections() -> Generator[dict[str, Lights]]:
    """Connect to simulated lights by address, without waiting."""
    in_reach: dict[str, Lights] = {}

    async def establish_connection(
        client_class: Any, device: Any, name: str, **kwargs: Any
    ) -> Lights:
        assert name == "Anna's Lights", "the name is logged, so not the code"
        lights = in_reach[device.address]
        if lights.refuse_connection:
            raise BleakError("busy")
        assert not lights.is_connected, "one connection at a time"
        lights.connections += 1
        lights.is_connected = True
        lights.on_disconnect = kwargs["disconnected_callback"]
        return lights

    with (
        patch(f"{CONNECTION}.establish_connection", establish_connection),
        patch(f"{CONNECTION}.CONNECT_PAUSE", 0),
        patch(f"{CONNECTION}.COMMAND_PAUSE", 0),
        patch(f"{CONNECTION}.CLOSE_PAUSE", 0),
        patch(f"{CONNECTION}.LISTEN_TIME", 0),
        patch(f"{CONTROLLER}.RECONNECT_PAUSE", 0),
        patch(f"{CONTROLLER}.STABLE_AFTER", 0),
    ):
        yield in_reach


async def settle(hass: HomeAssistant) -> None:
    """Let the task that stays connected do its work. It never ends by itself."""
    for _ in range(30):
        await asyncio.sleep(0)
    await hass.async_block_till_done()


@pytest.fixture
def lights(hass: HomeAssistant, connections: dict[str, Lights]) -> Lights:
    """Lights in reach."""
    connections[ADDRESS] = Lights()
    connections[ADDRESS].advertise(hass)
    return connections[ADDRESS]


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry that is not set up yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        unique_id=ADDRESS,
        data={"address": ADDRESS, "code": CODE},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded(
    hass: HomeAssistant, lights: Lights, entry: MockConfigEntry
) -> AsyncGenerator[MockConfigEntry]:
    """A config entry that is connected to its lights."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    assert lights.is_connected
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def proxy(
    hass: HomeAssistant, bluetooth: None
) -> AsyncGenerator[Callable[[Lights], None]]:
    """A Bluetooth proxy. It hands Home Assistant the packets as they are."""
    scanner = BaseHaRemoteScanner(
        "proxy", "proxy", HaBluetoothConnector(MagicMock, "proxy", lambda: True), True
    )
    stop = scanner.async_setup()
    unregister = get_manager().async_register_scanner(scanner)

    def receive(lights: Lights) -> None:
        scanner._async_on_raw_advertisement(
            lights.address, -40, lights.packet(), {}, time.monotonic()
        )

    yield receive
    unregister()
    stop()
