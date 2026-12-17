import pytest
from kasa.smart.effects import EFFECT_MAPPING

from tapo_kasa_mcp import effects

AURORA = EFFECT_MAPPING["Aurora"]
CHRISTMAS = EFFECT_MAPPING["Christmas"]


def test_sequence_matches_aurora_shape():
    body = effects.sequence_effect(AURORA["display_colors"], brightness=100, transition_ms=1500, direction=4, spread=7)
    assert set(body) == set(AURORA)
    for key in AURORA:
        if key not in ("id", "name", "custom"):
            assert body[key] == AURORA[key], key
    assert body["custom"] == 1
    assert body["id"].startswith("TapoStrip_") and len(body["id"]) == len("TapoStrip_") + 22


def test_random_has_christmas_fields():
    body = effects.random_effect([[136, 98, 100], [350, 97, 100]])
    assert set(body) == set(CHRISTMAS)
    assert body["type"] == "random"
    assert body["hue_range"] == [136, 146]
    assert body["display_colors"] == [[136, 98, 100], [350, 97, 100]]


def test_static_effect_shape():
    # The body the L920 adopted and showed as still bands (checked by eye).
    palette = [[0, 100, 100], [0, 0, 100], [240, 100, 100]]
    body = effects.static_effect(palette, brightness=60)
    assert body["type"] == "static" and body["custom"] == 1 and body["enable"] == 1
    assert body["display_colors"] == palette and body["sequence"] == palette
    assert (body["transition"], body["duration"], body["direction"], body["spread"]) == (0, 0, 1, 1)
    assert body["expansion_strategy"] == 1 and body["segments"] == [0] and body["brightness"] == 60
    assert body["id"].startswith("TapoStrip_")
    with pytest.raises(ValueError):
        effects.static_effect(palette, brightness=0)


@pytest.mark.parametrize(
    "kwargs",
    [{"brightness": 0}, {"transition_ms": -1}, {"direction": 5}, {"spread": 0}, {"brightness": True}],
)
def test_sequence_validates(kwargs):
    with pytest.raises(ValueError):
        effects.sequence_effect([[0, 100, 100]], **kwargs)


def test_names_are_truncated():
    assert len(effects.sequence_effect([[0, 100, 100]], name="x" * 100)["name"]) == 32
