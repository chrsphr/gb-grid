"""Tests for tools/tiles/build_power_tiles.py."""

from __future__ import annotations

import importlib.util
import subprocess
import threading
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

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
        "interconnector": "INTVKL",
    }


def test_match_interconnector_all_ten_and_rejects_non_interconnectors():
    cases = [
        ({"name": "IFA 2000 bipole 1", "operator": "NGC", "frequency": "0"}, "INTFR"),
        ({"name": "IFA2", "frequency": "0"}, "INTIFA2"),
        ({"name": "ElecLink", "frequency": "0"}, "INTELEC"),
        ({"operator": "TenneT (BritNed)", "frequency": "0"}, "INTNED"),
        ({"name": "Nemo Link UK onshore", "frequency": "0"}, "INTNEM"),
        ({"name": "Moyle Interconnector North", "frequency": "0"}, "INTIRL"),
        ({"name": "East-West Interconnector", "frequency": "0"}, "INTEW"),
        (
            {"name": "Greenlink", "operator": "Greenlink Interconnector Limited", "frequency": "0"},
            "INTGRNL",
        ),
        ({"name": "North Sea Link", "frequency": "0"}, "INTNSL"),
        ({"name": "Viking Link", "frequency": "0"}, "INTVKL"),
    ]
    for tags, expected in cases:
        feat = {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[0.0, 51.0], [1.0, 51.0]]},
            "properties": {"power": "cable", "voltage": "320000", **tags},
        }
        out = mod.transform_feature(feat)
        assert len(out) == 1
        assert out[0]["properties"].get("interconnector") == expected, tags

    # Non-interconnector lines/cables must not be tagged.
    negatives = [
        # AC link associated with IFA2 converter station
        {"power": "cable", "name": "IFA2 HVAC Link", "voltage": "400000", "frequency": "50"},
        # Domestic HVDC under construction (space in "Green Link")
        {
            "construction:power": "cable",
            "name": "Eastern Green Link 2",
            "voltage": "525000",
            "frequency": "0",
        },
        # Substring trap ("Newick" contains "ewic")
        {"power": "cable", "name": "Lewes Grid - Newick", "voltage": "33000", "frequency": "0"},
        # Under-construction interconnector
        {
            "construction:power": "cable",
            "name": "NeuConnect",
            "voltage": "525000",
            "frequency": "0",
        },
        # Offshore wind HVDC export cable
        {
            "power": "cable",
            "name": "Dogger Bank Export Cable",
            "voltage": "320000",
            "frequency": "0",
        },
    ]
    for props in negatives:
        feat = {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": [[0.0, 51.0], [1.0, 51.0]]},
            "properties": props,
        }
        out = mod.transform_feature(feat)
        assert len(out) == 1
        assert "interconnector" not in out[0]["properties"], props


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


def _point_in_poly(lon: float, lat: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > lat) != (y2 > lat)) and (lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1):
            inside = not inside
    return inside


def test_uk_eez_offshore_polygons_cover_uk_wind_farms_and_exclude_eu_neighbours():
    ns = mod.UK_EEZ_OFFSHORE_POLYGONS["north_sea"]
    # Major UK outer-North-Sea wind farms missed by Geofabrik's UK polygon
    must_include = [
        ("Dogger Bank A", 1.93, 54.75),
        ("Dogger Bank B", 1.66, 54.98),
        ("Dogger Bank C", 2.77, 55.04),
        ("Sofia", 2.23, 54.98),
        ("Hornsea 1", 1.94, 53.90),
        ("Hornsea 3", 2.50, 53.83),
        ("East Anglia ONE", 2.50, 52.24),
        ("East Anglia THREE", 2.88, 52.64),
        ("Norfolk Vanguard East", 2.95, 52.91),
        ("Outer Dowsing", 1.28, 53.56),
    ]
    for name, lon, lat in must_include:
        assert _point_in_poly(lon, lat, ns), f"expected {name} inside North Sea UK EEZ lobe"

    # Neighbouring Dutch / Belgian wind farms & UK onshore points must stay outside
    must_exclude = [
        ("Borssele I (NL)", 3.05, 51.75),
        ("IJmuiden Ver Alpha (NL)", 3.50, 52.83),
        ("Thorntonbank (BE)", 2.95, 51.55),
        ("London onshore", -0.1, 51.5),
        ("Norwich onshore", 1.30, 52.63),
    ]
    for name, lon, lat in must_exclude:
        assert not _point_in_poly(lon, lat, ns), f"expected {name} outside North Sea EEZ lobe"


def test_build_overpass_eez_query_and_dedup_key():
    q = mod.build_overpass_eez_query()
    assert "[out:xml]" in q
    assert "(._;>;);" in q
    assert q.count("(poly:") == len(mod.UK_EEZ_OFFSHORE_POLYGONS) * 2

    feat_poly = {
        "geometry": {"type": "MultiPolygon", "coordinates": []},
        "properties": {"@type": "relation", "@id": 11894296},
    }
    feat_same = {
        "geometry": {"type": "Polygon", "coordinates": []},
        "properties": {"@type": "relation", "@id": 11894296},
    }
    feat_line = {
        "geometry": {"type": "LineString", "coordinates": []},
        "properties": {"@type": "way", "@id": 11894296},
    }
    assert mod._osm_dedup_key(feat_poly) == mod._osm_dedup_key(feat_same)
    assert mod._osm_dedup_key(feat_poly) != mod._osm_dedup_key(feat_line)


def test_download_pbf_atomic_and_handles_304_and_failures(tmp_path: Path):
    state = {
        "body": b"fake-pbf-v1",
        "mtime": 1_700_000_000,
        "fail": False,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:
            if state["fail"]:
                # Write truncated body then abort so curl exits non-zero.
                self.send_response(200)
                self.send_header("Content-Length", "10000")
                self.end_headers()
                self.wfile.write(b"partial-bytes")
                self.wfile.flush()
                return

            ims = self.headers.get("If-Modified-Since")
            if ims is not None:
                ims_ts = int(parsedate_to_datetime(ims).timestamp())
                if state["mtime"] <= ims_ts:
                    self.send_response(304)
                    self.end_headers()
                    return

            self.send_response(200)
            self.send_header("Last-Modified", formatdate(state["mtime"], usegmt=True))
            self.send_header("Content-Length", str(len(state["body"])))
            self.end_headers()
            self.wfile.write(state["body"])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/uk.osm.pbf"
        dest = tmp_path / "united-kingdom-latest.osm.pbf"
        stale = tmp_path / ".united-kingdom-latest.osm.pbf.tmp.99999"
        stale.write_bytes(b"leftover-from-sigkill")

        # 1. Interrupted initial download must not leave a truncated file at dest.
        state["fail"] = True
        with pytest.raises(subprocess.CalledProcessError):
            mod.download_pbf(url, dest)
        assert not dest.exists()
        assert not stale.exists()
        assert list(tmp_path.glob(".*.tmp.*")) == []

        # 2. Clean initial download writes dest and sets remote mtime.
        state["fail"] = False
        assert mod.download_pbf(url, dest) is True
        assert dest.read_bytes() == b"fake-pbf-v1"
        assert int(dest.stat().st_mtime) == state["mtime"]
        assert list(tmp_path.glob(".*.tmp.*")) == []

        # 3. Unchanged server returns 304 -> False, dest untouched.
        assert mod.download_pbf(url, dest) is False
        assert dest.read_bytes() == b"fake-pbf-v1"

        # 4. Failed refresh must preserve the existing good cached file.
        state["fail"] = True
        with pytest.raises(subprocess.CalledProcessError):
            mod.download_pbf(url, dest)
        assert dest.read_bytes() == b"fake-pbf-v1"
        assert list(tmp_path.glob(".*.tmp.*")) == []

        # 5. Updated remote file replaces dest atomically.
        state["fail"] = False
        state["body"] = b"fake-pbf-v2-newer"
        state["mtime"] = 1_700_086_400
        assert mod.download_pbf(url, dest) is True
        assert dest.read_bytes() == b"fake-pbf-v2-newer"
        assert int(dest.stat().st_mtime) == state["mtime"]
    finally:
        server.shutdown()
        server.server_close()
