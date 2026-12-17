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


def test_segment_rule_matches_device_rule_shape():
    # Shape the strip returned from get_segment_effect_rule.
    device_rule = {"id": "x", "name": "star", "custom": 0, "enable": 0, "brightness": 50,
                   "display_colors": [[0, 0, 100, 0]]}
    rule = effects.segment_rule([[0, 0, 100], [240, 100, 100]], brightness=60)
    assert set(rule) == set(device_rule)
    assert rule["display_colors"] == [[0, 0, 100, 0], [240, 100, 100, 0]]
    assert rule["enable"] == 1 and rule["brightness"] == 60
    # the strip only accepts its built-in preset id (verified on an L920)
    assert rule["id"] == effects.STAR_SEGMENT_PRESET and rule["custom"] == 0


@pytest.mark.parametrize(
    "kwargs",
    [{"brightness": 0}, {"transition_ms": -1}, {"direction": 5}, {"spread": 0}, {"brightness": True}],
)
def test_sequence_validates(kwargs):
    with pytest.raises(ValueError):
        effects.sequence_effect([[0, 100, 100]], **kwargs)


def test_names_are_truncated():
    assert len(effects.sequence_effect([[0, 100, 100]], name="x" * 100)["name"]) == 32
