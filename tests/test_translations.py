"""Every language covers the same texts as English."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from .conftest import ENTITY_ID, Lights

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components/annas_lights/translations"
)
LANGUAGES = sorted(path.stem for path in TRANSLATIONS.glob("*.json"))


def _flatten(node: Any, prefix: str = "") -> dict[str, str]:
    if isinstance(node, str):
        return {prefix: node}
    return {
        key: value
        for name, child in node.items()
        for key, value in _flatten(child, f"{prefix}.{name}").items()
    }


def _texts(language: str) -> dict[str, str]:
    return _flatten(json.loads((TRANSLATIONS / f"{language}.json").read_text()))


def test_the_expected_languages_are_there() -> None:
    assert LANGUAGES == ["de", "en", "fr", "nl"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_language_has_the_same_texts_and_placeholders(language: str) -> None:
    english, other = _texts("en"), _texts(language)

    assert other.keys() == english.keys()
    for key, text in english.items():
        assert re.findall(r"{\w+}", other[key]) == re.findall(r"{\w+}", text), key
        assert "http" not in other[key]


@pytest.mark.parametrize("language", LANGUAGES)
async def test_entity_id_is_the_same_in_every_language(
    hass: HomeAssistant, lights: Lights, entry: MockConfigEntry, language: str
) -> None:
    hass.config.language = language
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.async_entity_ids("light") == [ENTITY_ID]
