"""Tests for tools/tiles/build_power_tiles.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "tiles" / "build_power_tiles.py"
_SPEC = importlib.util.spec_from_file_location("build_power_tiles", _SCRIPT)
assert _SPEC and _SPEC.loader
mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mod)


def test_parse_voltages_kv():
    assert mod.parse_voltages_kv("400000") == [400.0]
    assert mod.parse_voltages_kv("132000;400000;275000") == [400.0, 275.0, 132.0]
    assert mod.parse_voltages_kv("400 kV; 132kV") == [400.0, 132.0]
    assert mod.parse_voltages_kv("high;unknown") == []
    assert mod.parse_voltages_kv(None) == []


def test_parse_output_mw():
    assert mod.parse_output_mw("1200 MW") == 1200.0
    assert mod.parse_output_mw("3.6 GW") == 3600.0
    assert mod.parse_output_mw("500 kW") == 0.5
    assert mod.parse_output_mw("yes") is None


def test_parse_frequency():
    assert mod.parse_frequency("50") == "50"
    assert mod.parse_frequency("50;0") == "0"
    assert mod.parse_frequency("0 Hz") == "0"
    assert mod.parse_frequency(None) is None


def test_transform_subsea_hvdc_cable():
    feat = {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[0.1, 53.0], [5.0, 55.0]]},
        "properties": {
            "power": "cable",
            "voltage": "525000",
            "frequency": "0",
            "seamark:type": "cable_submarine",
            "name": "Viking Link",
        },
    }
    out = mod.transform_feature(feat)
    assert len(out) == 1
    assert out[0]["tippecanoe"] == {"layer": "power_line", "minzoom": 4}
    assert out[0]["properties"] == {
        "name": "Viking Link",
        "type": "cable",
        "voltage": 525.0,
        "frequency": "0",
        "location": "underwater",
    }


def test_transform_substation_polygon_emits_area_and_point():
    feat = {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-1.0, 52.0], [-0.99, 52.0], [-0.99, 52.01], [-1.0, 52.01], [-1.0, 52.0]]],
        },
        "properties": {"power": "substation", "voltage": "400000;132000", "name": "Walpole"},
    }
    out = mod.transform_feature(feat)
    assert [f["tippecanoe"]["layer"] for f in out] == [
        "power_substation",
        "power_substation_point",
    ]
    assert out[0]["properties"]["voltage"] == 400.0
    assert out[0]["properties"]["voltage_2"] == 132.0
    assert out[1]["geometry"]["type"] == "Point"
    assert out[1]["properties"]["area"] > 100_000
