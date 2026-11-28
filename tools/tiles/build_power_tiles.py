#!/usr/bin/env python3
"""Build a self-hosted PMTiles vector tileset of UK/GB power infrastructure from OSM.

Pipeline:
  1. Download (or reuse cached via HTTP If-Modified-Since) Geofabrik's
     ``united-kingdom-latest.osm.pbf`` extract, which Geofabrik cuts with
     complete ways so cables crossing the UK boundary remain intact.
  2. Filter to power infrastructure only with ``osmium tags-filter`` (preserving
     complete ways/relations — no geometric clipping).
  3. Stream ``osmium export -f geojsonseq`` through Python into OpenInfraMap-
     compatible vector layers (``power_line``, ``power_substation``,
     ``power_substation_point``, ``power_plant``, ``power_plant_point``,
     ``power_generator``, ``power_generator_area``) with per-feature minzoom
     hints so low zooms stay compact while retaining every high-voltage line
     and subsea cable.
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
from pathlib import Path
from typing import Any

DEFAULT_PBF_URL = "https://download.geofabrik.de/europe/united-kingdom-latest.osm.pbf"
DEFAULT_ATTRIBUTION = (
    '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
)

OSMIUM_EXPORT_CONFIG = {
    "attributes": {
        "type": False,
        "id": False,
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
    if not power and tags.get("construction:power"):
        power = tags["construction:power"]
        construction = True
    elif power == "construction" and tags.get("construction:power"):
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
    """Download ``url`` to ``dest`` using ``If-Modified-Since``. Returns True if updated."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    had_file = dest.exists()
    prev_mtime = dest.stat().st_mtime if had_file else None
    prev_size = dest.stat().st_size if had_file else None

    cmd = [
        require_tool("curl"),
        "-fsSL",
        "--retry",
        "3",
        "--retry-delay",
        "5",
        "-H",
        "User-Agent: gb-grid-power-tiles/1.0",
        "-o",
        str(dest),
    ]
    if had_file:
        cmd.extend(["-z", str(dest)])
    cmd.append(url)

    print(f"[power-tiles] fetching {url} -> {dest}", flush=True)
    subprocess.run(cmd, check=True)

    if not had_file:
        return True
    stat = dest.stat()
    return stat.st_mtime != prev_mtime or stat.st_size != prev_size


def stamp_path(output: Path) -> Path:
    return output.with_suffix(output.suffix + ".stamp")


def pbf_fingerprint(pbf: Path) -> str:
    st = pbf.stat()
    h = hashlib.sha256()
    h.update(f"{pbf.name}:{st.st_size}:{int(st.st_mtime)}".encode())
    return h.hexdigest()


def build_tiles(
    pbf: Path,
    output: Path,
    *,
    min_zoom: int = 4,
    max_zoom: int = 14,
) -> dict[str, int]:
    """Filter PBF -> transform GeoJSONSeq -> pack hairy PMTiles archive."""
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
        print("[power-tiles] exporting & normalising GeoJSONSeq...", flush=True)
        counts: dict[str, int] = {}
        exporter = subprocess.Popen(
            [
                osmium,
                "export",
                "-c",
                str(export_cfg),
                "-f",
                "geojsonseq",
                str(filtered_pbf),
            ],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        assert exporter.stdout is not None
        with geojsonseq.open("w", encoding="utf-8") as out_f:
            for raw_line in exporter.stdout:
                line = raw_line.lstrip("\x1e").strip()
                if not line:
                    continue
                feat = json.loads(line)
                for out_feat in transform_feature(feat):
                    layer = out_feat["tippecanoe"]["layer"]
                    counts[layer] = counts.get(layer, 0) + 1
                    out_f.write("\x1e" + json.dumps(out_feat, separators=(",", ":")) + "\n")
        ret = exporter.wait()
        if ret != 0:
            raise RuntimeError(f"osmium export failed with exit code {ret}")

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
    p.add_argument("--min-zoom", type=int, default=4, help="Minimum zoom (default: 4).")
    p.add_argument("--max-zoom", type=int, default=14, help="Maximum zoom (default: 14).")
    p.add_argument(
        "--force",
        action="store_true",
        help="Rebuild even if the cached PBF has not changed since the last build.",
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

    fp = pbf_fingerprint(pbf)
    sp = stamp_path(args.output)
    if (
        not args.force
        and args.output.exists()
        and sp.exists()
        and sp.read_text(encoding="utf-8").strip() == fp
    ):
        print(f"[power-tiles] {args.output} is already up to date with {pbf.name}; skipping.", flush=True)
        return 0

    build_tiles(pbf, args.output, min_zoom=args.min_zoom, max_zoom=args.max_zoom)
    sp.write_text(fp + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
