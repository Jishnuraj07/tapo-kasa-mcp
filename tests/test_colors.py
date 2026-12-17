import pytest

from tapo_kasa_mcp.colors import ColorSpec, hex_to_hsb, parse_color, parse_palette


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#ff0000", (0, 100, 100)),
        ("00ff00", (120, 100, 100)),
        ("#00f", (240, 100, 100)),
        ("#000000", (0, 0, 1)),  # brightness never drops below 1
    ],
)
def test_hex(value, expected):
    assert hex_to_hsb(value) == expected
    assert parse_color(value) == ColorSpec(hsb=expected)


def test_names_are_case_and_space_insensitive():
    assert parse_color("  Royal   Blue ") == ColorSpec(hsb=(225, 85, 90))
    assert parse_color("TEAL").hsb == (175, 100, 75)


def test_white_tones_and_kelvin():
    assert parse_color("warm white") == ColorSpec(kelvin=2700)
    assert parse_color("4000K") == ColorSpec(kelvin=4000)
    assert parse_color("6500k") == ColorSpec(kelvin=6500)


def test_explicit_hsb():
    assert parse_color([30, 100, 80]) == ColorSpec(hsb=(30, 100, 80))
    assert parse_color("hsb(30, 100, 80)") == ColorSpec(hsb=(30, 100, 80))


@pytest.mark.parametrize("bad", ["notacolor", "", [400, 50, 50], [10, 50, 0], [1, 2], 42, "#12345"])
def test_rejects_bad_colors(bad):
    with pytest.raises(ValueError):
        parse_color(bad)


def test_palette():
    assert parse_palette(["red", "#0000ff", [120, 100, 100]]) == [[0, 100, 100], [240, 100, 100], [120, 100, 100]]
    assert parse_palette(["warm white"]) == [[0, 0, 100]]  # white tones become plain white in effects
    with pytest.raises(ValueError):
        parse_palette([])
    with pytest.raises(ValueError):
        parse_palette(["red"] * 17)
