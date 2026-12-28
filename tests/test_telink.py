"""The protocol, against packets from a script that worked on real lights."""

from __future__ import annotations

import pytest

from custom_components.annas_lights.telink import (
    EFFECTS,
    LoginRefusedError,
    Session,
    brightness,
    controller_id,
    effect,
    is_telink,
    is_valid_code,
    login_request,
    power,
    product_id,
)

NONCE = bytes(range(8))
REPLY = b"\x0d" + bytes(range(16, 24)) + bytes(8)
CONTROLLER = bytes.fromhex("ffeeddcc")
FIRST_PART = {0x0211: b"\x11\x02" + CONTROLLER}


def test_login_request() -> None:
    assert login_request("4821", NONCE).hex() == "0c000102030405060767e78c328de83fef"


def test_commands() -> None:
    session = Session(CONTROLLER, "4821", NONCE, REPLY, 0x1234)

    assert (
        session.encrypt(power(on=True)).hex()
        == "3512003401d5487e075dc8e226e07cf7d5062140"
    )
    assert (
        session.encrypt(effect("Sequential")).hex()
        == "361200bd2803c049177748bb0e9e99e7c479a10b"
    )
    assert (
        session.encrypt(brightness(50)).hex()
        == "37120028d2f00710dcfd440f502c096f66a8757a"
    )


@pytest.mark.parametrize("reply", [b"", b"\x0d", b"\x0e" + bytes(16), bytes(17)])
def test_refused_login(reply: bytes) -> None:
    with pytest.raises(LoginRefusedError):
        Session(CONTROLLER, "4821", NONCE, reply, 1)


def test_effects_in_the_order_of_the_app() -> None:
    assert [effect(name).opcode for name in EFFECTS] == list(range(0xF0, 0xF8))


@pytest.mark.parametrize(("percent", "sent"), [(0, 1), (1, 1), (100, 100), (101, 100)])
def test_brightness_stays_in_range(percent: int, sent: int) -> None:
    assert brightness(percent).parameters == bytes([sent])


def test_advertisement() -> None:
    whole = {0x0211: FIRST_PART[0x0211] + b"\x04\x00\x01\x02\x00"}

    assert is_telink(whole)
    assert is_telink(FIRST_PART)
    assert not is_telink({})
    assert not is_telink({0x0211: b"\x11\x02\x01"})
    assert not is_telink({0x0211: b"\x12\x02" + bytes(8)})
    assert controller_id(whole) == CONTROLLER
    assert product_id(whole) == b"\x04\x00"
    assert product_id(FIRST_PART) is None


@pytest.mark.parametrize(
    ("code", "valid"),
    [
        ("0042", True),
        ("x" * 16, True),
        ("", False),
        ("x" * 17, False),
        ("é" * 9, False),
    ],
)
def test_code_length(code: str, valid: bool) -> None:
    assert is_valid_code(code) is valid
