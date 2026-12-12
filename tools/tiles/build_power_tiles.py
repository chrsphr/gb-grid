#!/usr/bin/env python3
"""Build a self-hosted PMTiles vector tileset of UK/GB power infrastructure from OSM.

Pipeline:
  1. Download (or reuse cached via HTTP If-Modified-Since) Geofabrik's
     ``united-kingdom-latest.osm.pbf`` extract, which Geofabrik cuts with
     complete ways so cables crossing the UK boundary remain intact.
  2. Download (or reuse cached) offshore power infrastructure inside the UK
     Exclusive Economic Zone (Marine Regions MRGID 5696) lobes that extend
     beyond Geofabrik's UK polygon — notably the outer North Sea (Dogger Bank,
     Sofia, Hornsea 1/2/3, East Anglia ONE/TWO/THREE, Norfolk Vanguard, Outer
     Dowsing) plus Celtic Sea, Irish Sea, and North Atlantic UK EEZ waters —
     via Overpass API with ``(._;>;);`` so ways and relations stay complete
     ("hairy tiles", no geometric clipping).
  3. Filter the UK PBF to power infrastructure with ``osmium tags-filter``
     (preserving complete ways/relations), then stream ``osmium export`` over
     the EEZ supplement first and the filtered UK PBF second, deduplicating by
     OSM ``(@type, @id)`` into OpenInfraMap-compatible vector layers
     (``power_line``, ``power_substation``, ``power_substation_point``,
     ``power_plant``, ``power_plant_point``, ``power_generator``,
     ``power_generator_area``).
  4. Pack into a single ``.pmtiles`` archive with ``tippecanoe`` using a "hairy
     tiles" approach (no bounding-box clip, so offshore wind export cables and
     subsea interconnectors keep extending across the surrounding seas).

Requires ``curl``, ``osmium`` (osmium-tool), and ``tippecanoe`` on PATH.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_PBF_URL = "https://download.geofabrik.de/europe/united-kingdom-latest.osm.pbf"
DEFAULT_OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
DEFAULT_EEZ_MAX_AGE_DAYS = 6.0
DEFAULT_ATTRIBUTION = (
    '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
)

# Simplified offshore UK Exclusive Economic Zone polygons (lon, lat) derived from
# Marine Regions British EEZ (MRGID 5696) for the marine lobes extending outside
# Geofabrik's `united-kingdom.poly`. Each polygon closes strictly over water just
# inside Geofabrik's boundary so there are zero offshore gaps and zero onshore
# overlap (keeping the Overpass supplement tiny, ~1.5 MiB).
UK_EEZ_OFFSHORE_POLYGONS: dict[str, list[tuple[float, float]]] = {
    # North Sea & Dover Strait UK EEZ eastern median line (Shetland -> Channel).
    "north_sea": [
        (0.5568, 62.9721),
        (0.8564, 62.6657),
        (1.0721, 62.4153),
        (1.5582, 61.7362),
        (1.7882, 61.3562),
        (1.8310, 61.1468),
        (2.0750, 59.8961),
        (1.7100, 59.2894),
        (1.4817, 58.4294),
        (1.9635, 57.9044),
        (2.6119, 56.5943),
        (3.2500, 56.0867),
        (3.4000, 55.8350),
        (2.8983, 54.6217),
        (2.7633, 54.3800),
        (2.8667, 53.9633),
        (2.9883, 53.5850),
        (3.2050, 52.7833),
        (3.1833, 52.6217),
        (3.0583, 52.4167),
        (2.7033, 52.0883),
        (2.4817, 51.8050),
        (2.2533, 51.6131),
        (2.2383, 51.5578),
        (2.1203, 51.5031),
        (2.0370, 51.3356),
        (1.9536, 51.2400),
        (1.7253, 51.0994),
        (1.5467, 51.0378),
        (1.3556, 50.9491),
        (1.2814, 50.8955),
        (1.2648, 50.7964),
        (1.1226, 50.6430),
        (0.7762, 50.3886),
        (0.6020, 50.3272),
        (0.0359, 50.2358),
        (-0.2597, 50.2194),
        # Western closure strictly over sea, overlapping Geofabrik's eastern edge.
        (0.0000, 50.5500),
        (1.1000, 50.9500),
        (1.6500, 51.4500),
        (1.9000, 52.5000),
        (1.1000, 53.5000),
        (0.3000, 55.8000),
        (0.0000, 61.1000),
    ],
    # Celtic Sea / SW Approaches UK EEZ lobe (future floating offshore wind & cables).
    "celtic_sea": [
        (-2.8081, 49.9629),
        (-3.5820, 49.5524),
        (-5.6978, 49.1990),
        (-9.6098, 48.0989),
        (-9.8773, 47.4354),
        (-10.8094, 48.1802),
        (-9.9167, 48.1802),
        (-9.8000, 48.5000),
        (-9.4089, 48.5000),
        (-9.2000, 49.3333),
        (-8.7500, 49.5000),
        (-8.4000, 50.1667),
        (-8.0000, 50.3333),
        (-8.0000, 50.5000),
        (-7.6000, 50.5000),
        (-7.6000, 50.6667),
        (-7.2000, 50.6667),
        (-6.5500, 51.5000),
        (-6.1000, 51.6667),
        (-5.8000, 51.3000),
        (-6.0000, 50.3000),
        (-6.6000, 49.7000),
        (-4.5000, 49.8500),
    ],
    # Irish Sea offshore corridor around Isle of Man waters excluded from Geofabrik UK.
    "irish_sea": [
        (-5.4500, 52.5000),
        (-5.4500, 54.1500),
        (-4.8500, 54.1500),
        (-4.8500, 53.9500),
        (-4.2000, 53.9500),
        (-3.8000, 54.1500),
        (-3.8000, 53.5500),
        (-5.0000, 52.5000),
    ],
    # North Atlantic / Faroe-Shetland UK EEZ shelf north & west of Hebrides/Shetland.
    "north_atlantic": [
        (-9.1167, 56.3583),
        (-12.2000, 56.5417),
        (-12.2000, 56.7000),
        (-14.3310, 56.5772),
        (-14.8601, 57.6170),
        (-14.7591, 58.6707),
        (-14.2145, 59.4616),
        (-13.2707, 60.1505),
        (-9.0110, 59.9408),
        (-4.7375, 60.4016),
        (-3.0554, 61.9872),
        (-0.4907, 63.8871),
        (0.4683, 63.0553),
        (0.0000, 61.1000),
        (-1.7000, 61.0000),
        (-7.0000, 59.0000),
        (-8.5000, 57.5000),
    ],
}

OSMIUM_EXPORT_CONFIG = {
    "attributes": {
        "type": True,
        "id": True,
        "version": False,
        "changeset": False,
        "timestamp": False,
        "uid": False,
        "user": False,
        "way_nodes": False,
    },
    "format_options": {},
    "linear_tags": [
        "power=line",
        "power=minor_line",
        "power=cable",
        "construction:power=line",
        "construction:power=minor_line",
        "construction:power=cable",
    ],
    "area_tags": [
        "power=substation",
        "power=plant",
        "power=generator",
        "construction:power=substation",
        "construction:power=plant",
        "construction:power=generator",
    ],
    "exclude_tags": [],
    "include_tags": [
        "power",
        "construction:power",
        "disused:power",
        "abandoned:power",
        "voltage",
        "voltage:primary",
        "frequency",
        "location",
        "tunnel",
        "seamark:type",
        "submarine",
        "line",
        "substation",
        "name",
        "name:en",
        "ref",
        "operator",
        "plant:source",
        "generator:source",
        "source",
        "plant:output:electricity",
        "generator:output:electricity",
    ],
}

_NUM_UNIT_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)\s*$")

# Match operational GB HVDC interconnectors in OSM (name / name:en / operator)
# to their canonical BMRS interconnector station codes (migration 0017).
INTERCONNECTOR_MATCHERS: list[tuple[str, re.Pattern[str]]] = [
    ("INTIFA2", re.compile(r"\bifa\s*2\b", re.IGNORECASE)),
    ("INTFR", re.compile(r"\bifa\s*(?:2000|1)\b|cross-channel", re.IGNORECASE)),
    ("INTELEC", re.compile(r"\beleclink\b", re.IGNORECASE)),
    ("INTNED", re.compile(r"\bbritned\b", re.IGNORECASE)),
    ("INTNEM", re.compile(r"\bnemo\s*link\b", re.IGNORECASE)),
    ("INTIRL", re.compile(r"\bmoyle\b", re.IGNORECASE)),
    ("INTEW", re.compile(r"\beast[\s-]+west\s+interconnector\b|\bewic\b", re.IGNORECASE)),
    ("INTGRNL", re.compile(r"\bgreenlink\b", re.IGNORECASE)),
    ("INTNSL", re.compile(r"\bnorth\s+sea\s+link\b", re.IGNORECASE)),
    ("INTVKL", re.compile(r"\bviking\s+link\b", re.IGNORECASE)),
]


def match_interconnector(
    tags: dict[str, Any],
    *,
    is_hvdc: bool,
    construction: bool,
    disused: bool,
) -> str | None:
    """Return canonical BMRS station code if an OSM line/cable is a GB interconnector."""
    if not is_hvdc or construction or disused:
        return None
    haystack = " ".join(
        str(tags.get(k) or "") for k in ("name", "name:en", "operator")
    ).strip()
    if not haystack:
        return None
    for code, pat in INTERCONNECTOR_MATCHERS:
        if pat.search(haystack):
            return code
    return None


def parse_voltages_kv(raw: str | None) -> list[float]:
    """Parse an OSM ``voltage`` tag into sorted descending kV values."""
    if not raw:
        return []
    found: list[float] = []
    for part in re.split(r"[;/,]", str(raw)):
        m = _NUM_UNIT_RE.match(part)
        if not m:
            continue
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "kv":
            kv = val
        elif unit == "mv":
            kv = val * 1000.0
        elif unit in ("v", ""):
            # Standard OSM voltage is in volts (e.g. 400000 -> 400 kV, 400 -> 0.4 kV).
            kv = val / 1000.0
        else:
            continue
        if kv > 0:
            found.append(round(kv, 3))
    return sorted(set(found), reverse=True)


def parse_output_mw(raw: str | None) -> float | None:
    """Parse an OSM ``*:output:electricity`` tag into MW."""
    if not raw:
        return None
    m = _NUM_UNIT_RE.match(str(raw).split(";")[0])
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "gw":
        mw = val * 1000.0
    elif unit in ("mw", ""):
        mw = val
    elif unit == "kw":
        mw = val / 1000.0
    elif unit == "w":
        mw = val / 1_000_000.0
    else:
        return None
    return round(mw, 3) if mw > 0 else None


def parse_frequency(raw: str | None) -> str | None:
    """Normalise an OSM ``frequency`` tag (preferring ``0`` for HVDC)."""
    if not raw:
        return None
    parts = [p.strip().lower().removesuffix("hz").strip() for p in re.split(r"[;/,]", str(raw))]
    parts = [p for p in parts if p]
    if not parts:
        return None
    if "0" in parts or "dc" in parts:
        return "0"
    return parts[0]


def ring_centroid_and_area_m2(ring: list[list[float]]) -> tuple[float, float, float]:
    """Return ``(lon, lat, area_m2)`` for an exterior GeoJSON linear ring."""
    if len(ring) < 3:
        lon, lat = ring[0][0], ring[0][1]
        return lon, lat, 0.0
    # Drop closing duplicate vertex if present.
    pts = ring[:-1] if ring[0] == ring[-1] and len(ring) > 3 else ring
    n = len(pts)
    avg_lon = sum(p[0] for p in pts) / n
    avg_lat = sum(p[1] for p in pts) / n

    # Equirectangular projection centred on polygon for signed area & centroid.
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = m_per_deg_lat * math.cos(math.radians(avg_lat))

    area2 = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(n):
        x0 = (pts[i][0] - avg_lon) * m_per_deg_lon
        y0 = (pts[i][1] - avg_lat) * m_per_deg_lat
        x1 = (pts[(i + 1) % n][0] - avg_lon) * m_per_deg_lon
        y1 = (pts[(i + 1) % n][1] - avg_lat) * m_per_deg_lat
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross

    area = abs(area2) * 0.5
    if abs(area2) > 1e-6:
        lon = avg_lon + (cx / (3.0 * area2)) / m_per_deg_lon
        lat = avg_lat + (cy / (3.0 * area2)) / m_per_deg_lat
        return lon, lat, area
    return avg_lon, avg_lat, area


def polygon_centroid_and_area(geometry: dict[str, Any]) -> tuple[float, float, float] | None:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if not coords:
        return None
    if gtype == "Polygon":
        return ring_centroid_and_area_m2(coords[0])
    if gtype == "MultiPolygon":
        best: tuple[float, float, float] | None = None
        total_area = 0.0
        for poly in coords:
            if not poly or not poly[0]:
                continue
            lon, lat, area = ring_centroid_and_area_m2(poly[0])
            total_area += area
            if best is None or area > best[2]:
                best = (lon, lat, area)
        if best is None:
            return None
        return best[0], best[1], total_area
    return None


def _line_minzoom(kv: float, is_hvdc: bool, is_subsea: bool, line_kind: str | None) -> int:
    if line_kind in ("bay", "busbar"):
        return 12
    if is_hvdc or kv >= 200:
        return 4
    if is_subsea and kv >= 30:
        return 5
    if kv >= 100:
        return 5
    if kv >= 50:
        return 6
    if kv >= 25:
        return 7
    if kv >= 10:
        return 9
    return 10


def _substation_minzoom(kv: float, substation_kind: str | None) -> int:
    if substation_kind == "transition":
        return 12
    if kv > 200:
        return 5
    if kv > 100:
        return 7
    if kv > 9:
        return 10
    return 11


def _plant_minzoom(output_mw: float | None) -> int:
    if output_mw is None:
        return 11
    if output_mw >= 500:
        return 5
    if output_mw >= 100:
        return 7
    if output_mw >= 10:
        return 9
    return 11


def _base_names(tags: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("name", "name:en", "ref"):
        val = tags.get(key)
        if val:
            out[key] = str(val)
    return out


def transform_feature(feat: dict[str, Any]) -> list[dict[str, Any]]:
    """Map one ``osmium export`` GeoJSON feature into 0..2 tippecanoe features."""
    geom = feat.get("geometry")
    tags = feat.get("properties") or {}
    if not geom or not tags:
        return []

    gtype = geom.get("type")
    power = tags.get("power")
    construction = False
    disused = False
    if (not power or power == "construction") and tags.get("construction:power"):
        power = tags["construction:power"]
        construction = True
    elif not power and (tags.get("disused:power") or tags.get("abandoned:power")):
        power = tags.get("disused:power") or tags.get("abandoned:power")
        disused = True

    if not power:
        return []

    voltages = parse_voltages_kv(tags.get("voltage") or tags.get("voltage:primary"))
    kv = voltages[0] if voltages else 0.0
    freq = parse_frequency(tags.get("frequency"))
    is_hvdc = freq == "0"

    def set_voltages(props: dict[str, Any]) -> None:
        if len(voltages) >= 1:
            props["voltage"] = voltages[0]
        if len(voltages) >= 2:
            props["voltage_2"] = voltages[1]
        if len(voltages) >= 3:
            props["voltage_3"] = voltages[2]
        if freq is not None:
            props["frequency"] = freq

    # --- Power lines & cables ---
    if power in ("line", "minor_line", "cable") and gtype in ("LineString", "MultiLineString"):
        props = _base_names(tags)
        props["type"] = power
        set_voltages(props)
        location = str(tags.get("location") or "")
        if not location and (
            tags.get("seamark:type") == "cable_submarine" or tags.get("submarine") == "yes"
        ):
            location = "underwater"
        if location:
            props["location"] = location
        if tags.get("tunnel") in ("yes", True):
            props["tunnel"] = True
        line_kind = tags.get("line")
        if line_kind:
            props["line"] = str(line_kind)
        if construction:
            props["construction"] = True
        if disused:
            props["disused"] = True
        ic = match_interconnector(
            tags, is_hvdc=is_hvdc, construction=construction, disused=disused
        )
        if ic:
            props["interconnector"] = ic
        is_subsea = location == "underwater"
        return [
            {
                "type": "Feature",
                "geometry": geom,
                "properties": props,
                "tippecanoe": {
                    "layer": "power_line",
                    "minzoom": _line_minzoom(kv, is_hvdc, is_subsea, line_kind),
                },
            }
        ]

    # --- Substations ---
    if power == "substation":
        props = _base_names(tags)
        set_voltages(props)
        sub_kind = tags.get("substation")
        if sub_kind:
            props["substation"] = str(sub_kind)
        if tags.get("location"):
            props["location"] = str(tags["location"])
        if construction:
            props["construction"] = True
        if disused:
            return []

        if gtype == "Point":
            props["area"] = 0
            return [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props,
                    "tippecanoe": {
                        "layer": "power_substation_point",
                        "minzoom": _substation_minzoom(kv, sub_kind),
                    },
                }
            ]
        if gtype in ("Polygon", "MultiPolygon"):
            out: list[dict[str, Any]] = [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props,
                    "tippecanoe": {"layer": "power_substation", "minzoom": 12},
                }
            ]
            centroid = polygon_centroid_and_area(geom)
            if centroid:
                lon, lat, area = centroid
                pt_props = dict(props)
                pt_props["area"] = round(area, 1)
                out.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [lon, lat]},
                        "properties": pt_props,
                        "tippecanoe": {
                            "layer": "power_substation_point",
                            "minzoom": _substation_minzoom(kv, sub_kind),
                        },
                    }
                )
            return out

    # --- Power plants ---
    if power == "plant":
        if disused:
            return []
        props = _base_names(tags)
        source = tags.get("plant:source") or tags.get("source")
        if source:
            props["source"] = str(source).split(";")[0].strip().lower()
        output_mw = parse_output_mw(tags.get("plant:output:electricity"))
        if output_mw is not None:
            props["output"] = output_mw
        if construction:
            props["construction"] = True

        if gtype == "Point":
            return [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props,
                    "tippecanoe": {
                        "layer": "power_plant_point",
                        "minzoom": _plant_minzoom(output_mw),
                    },
                }
            ]
        if gtype in ("Polygon", "MultiPolygon"):
            out = [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props,
                    "tippecanoe": {"layer": "power_plant", "minzoom": 5},
                }
            ]
            centroid = polygon_centroid_and_area(geom)
            if centroid:
                lon, lat, _area = centroid
                out.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [lon, lat]},
                        "properties": dict(props),
                        "tippecanoe": {
                            "layer": "power_plant_point",
                            "minzoom": _plant_minzoom(output_mw),
                        },
                    }
                )
            return out

    # --- Individual generators (wind turbines & solar arrays) ---
    if power == "generator" and not disused:
        source_raw = tags.get("generator:source") or tags.get("source")
        source = str(source_raw).split(";")[0].strip().lower() if source_raw else ""
        if source == "wind" and gtype == "Point":
            props = {"source": "wind"}
            if construction:
                props["construction"] = True
            return [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props,
                    "tippecanoe": {"layer": "power_generator", "minzoom": 9},
                }
            ]
        if source == "solar" and gtype in ("Polygon", "MultiPolygon"):
            return [
                {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": {"source": "solar"},
                    "tippecanoe": {"layer": "power_generator_area", "minzoom": 12},
                }
            ]

    return []


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"required tool not found on PATH: {name}")
    return path


def download_pbf(url: str, dest: Path) -> bool:
    """Download ``url`` to ``dest`` atomically using ``If-Modified-Since``.

    Writes to a sibling temp file and renames into place only after ``curl``
    completes cleanly, so an interrupted download can never leave a truncated
    file at ``dest`` with a fresh mtime that causes subsequent ``-z`` requests
    to receive ``304 Not Modified``. Returns True if ``dest`` was updated.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    for stale in dest.parent.glob(f".{dest.name}.tmp.*"):
        stale.unlink(missing_ok=True)

    had_file = dest.exists() and dest.stat().st_size > 0
    tmp_dest = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")

    cmd = [
        require_tool("curl"),
        "-fsSLR",
        "--retry",
        "3",
        "--retry-delay",
        "5",
        "-H",
        "User-Agent: gb-grid-power-tiles/1.0",
        "-o",
        str(tmp_dest),
        "-w",
        "%{http_code}",
    ]
    if had_file:
        cmd.extend(["-z", str(dest)])
    cmd.append(url)

    print(f"[power-tiles] fetching {url} -> {dest}", flush=True)
    try:
        res = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True)
        status = res.stdout.strip()
        if status == "304" and had_file:
            return False
        if not tmp_dest.exists() or tmp_dest.stat().st_size == 0:
            raise RuntimeError(
                f"curl succeeded (HTTP {status or 'unknown'}) without writing {tmp_dest}"
            )
        os.replace(tmp_dest, dest)
        return True
    finally:
        tmp_dest.unlink(missing_ok=True)


def build_overpass_eez_query(
    polygons: dict[str, list[tuple[float, float]]] = UK_EEZ_OFFSHORE_POLYGONS,
) -> str:
    """Build an Overpass QL query fetching complete offshore UK EEZ power features."""
    clauses: list[str] = []
    for pts in polygons.values():
        poly_str = " ".join(f"{lat:.4f} {lon:.4f}" for lon, lat in pts)
        clauses.append(
            f'  nwr["power"~"^(line|minor_line|cable|substation|plant|generator)$"]'
            f'(poly:"{poly_str}");'
        )
        clauses.append(
            f'  nwr["construction:power"~"^(line|minor_line|cable|substation|plant|generator)$"]'
            f'(poly:"{poly_str}");'
        )
    return "[out:xml][timeout:180];\n(\n" + "\n".join(clauses) + "\n);\n(._;>;);\nout body;\n"


def download_eez_osm(
    dest: Path,
    *,
    urls: tuple[str, ...] = DEFAULT_OVERPASS_URLS,
    max_age_days: float = DEFAULT_EEZ_MAX_AGE_DAYS,
    force: bool = False,
) -> bool:
    """Fetch offshore UK EEZ power features from Overpass into ``dest`` (OSM XML).

    Reuses a fresh cached file when younger than ``max_age_days``. If Overpass
    is temporarily unavailable and a cached copy already exists, warns and falls
    back to the cached copy. Returns True if ``dest`` was freshly downloaded.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not force and dest.exists() and dest.stat().st_size > 0:
        age_days = (time.time() - dest.stat().st_mtime) / 86400.0
        if age_days < max_age_days:
            print(
                f"[power-tiles] reusing cached UK EEZ offshore extract "
                f"({age_days:.1f}d old): {dest}",
                flush=True,
            )
            return False

    query = build_overpass_eez_query()
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
    last_err: Exception | None = None
    for url in urls:
        for attempt in range(1, 3):
            try:
                print(
                    f"[power-tiles] fetching UK EEZ offshore power features from {url} "
                    f"(attempt {attempt})...",
                    flush=True,
                )
                req = urllib.request.Request(
                    url,
                    data=payload,
                    headers={"User-Agent": "gb-grid-power-tiles/1.0"},
                )
                with urllib.request.urlopen(req, timeout=210) as resp:
                    raw = resp.read()
                if not raw.lstrip().startswith(b"<?xml") or b"<osm" not in raw[:512]:
                    raise RuntimeError("Overpass response was not valid OSM XML")
                tmp_dest = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
                try:
                    tmp_dest.write_bytes(raw)
                    os.replace(tmp_dest, dest)
                finally:
                    if tmp_dest.exists():
                        tmp_dest.unlink()
                print(
                    f"[power-tiles] wrote {dest} ({len(raw) / (1024 * 1024):.2f} MiB)",
                    flush=True,
                )
                return True
            except Exception as err:
                last_err = err
                print(f"[power-tiles] Overpass fetch failed ({url}): {err}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(5)

    if dest.exists() and dest.stat().st_size > 0:
        print(
            f"[power-tiles] warning: Overpass unavailable ({last_err}); "
            f"reusing existing cached {dest}",
            file=sys.stderr,
        )
        return False
    raise RuntimeError(f"failed to fetch UK EEZ offshore OSM data: {last_err}")


def stamp_path(output: Path) -> Path:
    return output.with_suffix(output.suffix + ".stamp")


def pbf_fingerprint(pbf: Path, eez_osm: Path | None = None) -> str:
    st = pbf.stat()
    h = hashlib.sha256()
    h.update(f"{pbf.name}:{st.st_size}:{int(st.st_mtime)}".encode())
    if eez_osm is not None and eez_osm.exists():
        est = eez_osm.stat()
        h.update(b"\0")
        h.update(f"{eez_osm.name}:{est.st_size}:{int(est.st_mtime)}".encode())
    h.update(b"\0")
    h.update(Path(__file__).read_bytes())
    return h.hexdigest()


def _osm_dedup_key(feat: dict[str, Any]) -> tuple[str, int, str] | None:
    """Stable deduplication key for ``osmium export`` features across merged sources."""
    props = feat.get("properties") or {}
    osm_type = props.get("@type")
    osm_id = props.get("@id")
    gtype = (feat.get("geometry") or {}).get("type")
    if osm_type is None or osm_id is None or gtype is None:
        return None
    # Closed ways can emit both LineString and Polygon in osmium export, so key on kind.
    kind = "area" if gtype in ("Polygon", "MultiPolygon") else gtype
    return (str(osm_type), int(osm_id), kind)


def _stream_osmium_export(
    osmium: str,
    export_cfg: Path,
    src: Path,
    out_f: Any,
    counts: dict[str, int],
    seen: set[tuple[str, int, str]],
) -> int:
    """Export one OSM source into ``out_f``, skipping OSM objects already in ``seen``."""
    added = 0
    exporter = subprocess.Popen(
        [
            osmium,
            "export",
            "-c",
            str(export_cfg),
            "-f",
            "geojsonseq",
            str(src),
        ],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert exporter.stdout is not None
    for raw_line in exporter.stdout:
        line = raw_line.lstrip("\x1e").strip()
        if not line:
            continue
        feat = json.loads(line)
        key = _osm_dedup_key(feat)
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        for out_feat in transform_feature(feat):
            layer = out_feat["tippecanoe"]["layer"]
            counts[layer] = counts.get(layer, 0) + 1
            added += 1
            out_f.write("\x1e" + json.dumps(out_feat, separators=(",", ":")) + "\n")
    ret = exporter.wait()
    if ret != 0:
        raise RuntimeError(f"osmium export failed for {src} with exit code {ret}")
    return added


def build_tiles(
    pbf: Path,
    output: Path,
    *,
    eez_osm: Path | None = None,
    min_zoom: int = 4,
    max_zoom: int = 14,
) -> dict[str, int]:
    """Filter PBF (+ optional UK EEZ offshore OSM) -> transform GeoJSONSeq -> pack hairy PMTiles."""
    osmium = require_tool("osmium")
    tippecanoe = require_tool("tippecanoe")

    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="gb-grid-tiles-") as tmp:
        tmp_dir = Path(tmp)
        filtered_pbf = tmp_dir / "power.osm.pbf"
        export_cfg = tmp_dir / "osmium-export.json"
        geojsonseq = tmp_dir / "power.geojsonseq"
        # Must end in `.pmtiles` so tippecanoe selects PMTiles output rather than MBTiles.
        tmp_pmtiles = output.with_name(f".{output.stem}.tmp.{os.getpid()}.pmtiles")

        export_cfg.write_text(json.dumps(OSMIUM_EXPORT_CONFIG), encoding="utf-8")

        # 1. Extract power objects with complete ways/relations (no geometric clip).
        print("[power-tiles] filtering power features with osmium...", flush=True)
        subprocess.run(
            [
                osmium,
                "tags-filter",
                "--overwrite",
                "-o",
                str(filtered_pbf),
                str(pbf),
                "w/power=line,minor_line,cable",
                "w/construction:power=line,minor_line,cable",
                "nwr/power=substation,plant,generator",
                "nwr/construction:power=substation,plant,generator",
            ],
            check=True,
        )

        # 2. Stream osmium export into OpenInfraMap-schema GeoJSONSeq.
        #    Export the UK EEZ offshore supplement first so cross-boundary offshore
        #    wind farms (e.g. Hornsea 1/2) keep their complete Overpass geometry
        #    before Geofabrik's clipped UK extract is merged in.
        print("[power-tiles] exporting & normalising GeoJSONSeq...", flush=True)
        counts: dict[str, int] = {}
        seen: set[tuple[str, int, str]] = set()
        with geojsonseq.open("w", encoding="utf-8") as out_f:
            if eez_osm is not None and eez_osm.exists():
                eez_n = _stream_osmium_export(osmium, export_cfg, eez_osm, out_f, counts, seen)
                print(
                    f"[power-tiles] added {eez_n:,} features from UK EEZ offshore extract",
                    flush=True,
                )
            _stream_osmium_export(osmium, export_cfg, filtered_pbf, out_f, counts, seen)

        total = sum(counts.values())
        print(f"[power-tiles] prepared {total:,} features: {counts}", flush=True)

        # 3. Build hairy PMTiles archive (no bbox clip so subsea cables extend cleanly).
        print(f"[power-tiles] running tippecanoe (z{min_zoom}..z{max_zoom})...", flush=True)
        tippecanoe_cmd = [
            tippecanoe,
            "-o",
            str(tmp_pmtiles),
            "--force",
            "--read-parallel",
            f"--minimum-zoom={min_zoom}",
            f"--maximum-zoom={max_zoom}",
            "--no-feature-limit",
            "--no-tile-size-limit",
            "--drop-rate=1",
            "--simplification=2",
            "--name=GB Power Infrastructure",
            f"--attribution={DEFAULT_ATTRIBUTION}",
        ]
        if not sys.stderr.isatty():
            tippecanoe_cmd.append("--quiet")
        tippecanoe_cmd.append(str(geojsonseq))
        try:
            subprocess.run(tippecanoe_cmd, check=True)
            os.chmod(tmp_pmtiles, 0o644)
            os.replace(tmp_pmtiles, output)
        finally:
            if tmp_pmtiles.exists():
                tmp_pmtiles.unlink()

    size_mb = output.stat().st_size / (1024 * 1024)
    print(f"[power-tiles] wrote {output} ({size_mb:.1f} MiB)", flush=True)
    return counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--output",
        "-o",
        type=Path,
        default=Path("web/static/tiles/power.pmtiles"),
        help="Output .pmtiles path (default: web/static/tiles/power.pmtiles).",
    )
    p.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(".cache/osm"),
        help="Directory for caching the downloaded Geofabrik PBF (default: .cache/osm).",
    )
    p.add_argument(
        "--pbf-url",
        default=DEFAULT_PBF_URL,
        help="Geofabrik OSM PBF URL (default: UK extract).",
    )
    p.add_argument(
        "--pbf",
        type=Path,
        default=None,
        help="Use an existing local .osm.pbf instead of downloading.",
    )
    p.add_argument(
        "--eez-osm",
        type=Path,
        default=None,
        help="Use an existing local UK EEZ offshore .osm XML file instead of querying Overpass.",
    )
    p.add_argument(
        "--no-eez",
        action="store_true",
        help="Skip the UK EEZ offshore Overpass supplement (use only the Geofabrik UK PBF).",
    )
    p.add_argument("--min-zoom", type=int, default=4, help="Minimum zoom (default: 4).")
    p.add_argument("--max-zoom", type=int, default=14, help="Maximum zoom (default: 14).")
    p.add_argument(
        "--force",
        action="store_true",
        help="Rebuild even if the cached inputs have not changed since the last build.",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.pbf is not None:
        pbf = args.pbf
        if not pbf.exists():
            print(f"error: PBF file not found: {pbf}", file=sys.stderr)
            return 1
    else:
        pbf = args.cache_dir / "united-kingdom-latest.osm.pbf"
        download_pbf(args.pbf_url, pbf)

    eez_osm: Path | None = None
    if not args.no_eez:
        if args.eez_osm is not None:
            eez_osm = args.eez_osm
            if not eez_osm.exists():
                print(f"error: EEZ OSM file not found: {eez_osm}", file=sys.stderr)
                return 1
        else:
            eez_osm = args.cache_dir / "uk-eez-offshore-power.osm"
            download_eez_osm(eez_osm, force=args.force)

    fp = pbf_fingerprint(pbf, eez_osm)
    sp = stamp_path(args.output)
    if (
        not args.force
        and args.output.exists()
        and sp.exists()
        and sp.read_text(encoding="utf-8").strip() == fp
    ):
        print(
            f"[power-tiles] {args.output} is already up to date with {pbf.name}; skipping.",
            flush=True,
        )
        return 0

    build_tiles(
        pbf,
        args.output,
        eez_osm=eez_osm,
        min_zoom=args.min_zoom,
        max_zoom=args.max_zoom,
    )
    sp.write_text(fp + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
