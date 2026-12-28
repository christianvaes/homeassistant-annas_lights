"""The Telink mesh protocol of the controller, without Bluetooth or Home Assistant.

A session starts with a login: both sides send eight random bytes and prove or
derive a key from the mesh name and password. The mesh name is the code in the
app. Every command after that is encrypted and signed with the session key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_UUID: Final = "00010203-0405-0607-0809-0a0b0c0d19{}"
NOTIFY_UUID: Final = _UUID.format("11")
COMMAND_UUID: Final = _UUID.format("12")
LOGIN_UUID: Final = _UUID.format("14")

COMPANY_ID: Final = 0x0211
VENDOR_ID: Final = b"\x11\x02"
PRODUCT_ID: Final = b"\x04\x00"

# The same on every controller, the app has no way to change it.
PASSWORD: Final = b"123"
NONCE_SIZE: Final = 8
MAX_CODE_SIZE: Final = 16

ENABLE_NOTIFY: Final = b"\x01"

EFFECTS: Final = (
    "Combination",
    "In waves",
    "Sequential",
    "Slo-glo",
    "Chasing/flash",
    "Slow fade",
    "Twinkle/flash",
    "Steady on",
)

_LOGIN_REQUEST: Final = b"\x0c"
_LOGIN_ACCEPTED: Final = 0x0D

_OP_POWER: Final = 0xD0
_OP_FIRST_EFFECT: Final = 0xF0
_OP_BRIGHTNESS: Final = 0xFA

# Address 0 is the controller on the other end of the connection. The broadcast
# address would also reach other sets with the same code.
_CONNECTED_CONTROLLER: Final = b"\x00\x00"

_BLOCK_SIZE: Final = 16
_BODY_SIZE: Final = 15


class LoginRefusedError(Exception):
    """The controller does not accept this code."""


@dataclass(frozen=True, slots=True)
class Command:
    """One command for the controller."""

    opcode: int
    parameters: bytes = b""


def power(*, on: bool) -> Command:
    """Turn the lights on or off."""
    return Command(_OP_POWER, bytes([on]))


def effect(name: str) -> Command:
    """Choose one of the eight light functions."""
    return Command(_OP_FIRST_EFFECT + EFFECTS.index(name))


def brightness(percent: int) -> Command:
    """Dim the lights. At 1 they are still on, so 0 is not used."""
    return Command(_OP_BRIGHTNESS, bytes([min(max(percent, 1), 100)]))


def product_id(manufacturer_data: dict[int, bytes]) -> bytes | None:
    """Return the product id from an advertisement, if it is in there.

    It is only in the scan response, which a passive scanner does not get.
    """
    return manufacturer_data.get(COMPANY_ID, b"")[6:8] or None


def controller_id(manufacturer_data: dict[int, bytes]) -> bytes:
    """Return the last four bytes of the Bluetooth address, in reverse order.

    They are part of the encryption. The advertisement has them on every system,
    while macOS does not give the address itself.
    """
    return manufacturer_data.get(COMPANY_ID, b"")[2:6]


def is_telink(manufacturer_data: dict[int, bytes]) -> bool:
    """Tell whether an advertisement can come from one of these controllers."""
    data = manufacturer_data.get(COMPANY_ID, b"")
    return len(data) >= 6 and data.startswith(VENDOR_ID)


def is_valid_code(code: str) -> bool:
    """Tell whether a code can be a mesh name."""
    return 0 < len(code.encode()) <= MAX_CODE_SIZE


def _pad(data: bytes) -> bytes:
    return data.ljust(_BLOCK_SIZE, b"\x00")


def _xor(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right, strict=False))


def _encrypt(key: bytes, block: bytes) -> bytes:
    """Encrypt one block. Telink has the bytes of AES in reverse order."""
    # The protocol only ever encrypts single blocks, so ECB is what it needs.
    cipher = Cipher(algorithms.AES(key[::-1]), modes.ECB())  # noqa: S305
    encryptor = cipher.encryptor()
    return (encryptor.update(block[::-1]) + encryptor.finalize())[::-1]


def _mesh_key(code: str) -> bytes:
    return _xor(_pad(code.encode()), _pad(PASSWORD))


def login_request(code: str, nonce: bytes) -> bytes:
    """Build the login for a code and eight random bytes."""
    return _LOGIN_REQUEST + nonce + _encrypt(_pad(nonce), _mesh_key(code))[:NONCE_SIZE]


class Session:
    """The encryption after a login that the controller accepted."""

    def __init__(
        self,
        controller: bytes,
        code: str,
        nonce: bytes,
        reply: bytes,
        sequence: int,
    ) -> None:
        """Derive the session key from the reply to the login."""
        if len(reply) <= NONCE_SIZE or reply[0] != _LOGIN_ACCEPTED:
            raise LoginRefusedError
        controller_nonce = reply[1 : 1 + NONCE_SIZE]
        self._key = _encrypt(_mesh_key(code), nonce + controller_nonce)
        self._controller = controller
        self._sequence = sequence

    def encrypt(self, command: Command) -> bytes:
        """Encrypt and sign a command. The controller ignores a repeated one."""
        self._sequence += 1
        sequence = self._sequence.to_bytes(3, "little")
        iv = self._controller + b"\x01" + sequence
        body = (
            _CONNECTED_CONTROLLER
            + bytes([command.opcode])
            + VENDOR_ID
            + command.parameters
        ).ljust(_BODY_SIZE, b"\x00")
        signature = _encrypt(self._key, _pad(iv + bytes([_BODY_SIZE])))
        signature = _encrypt(self._key, _xor(signature, _pad(body)))
        key_stream = _encrypt(self._key, _pad(b"\x00" + iv))
        return sequence + signature[:2] + _xor(body, key_stream)
