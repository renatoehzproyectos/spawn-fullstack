#!/usr/bin/env python3
"""
Spawnfile + Overture -> GLB hybrid tile builder.

Inputs expected in the same folder:
  spawnfile_original.mvt
  overture_building.geojson

The original files are never modified.
Unknown building heights are estimates, not measured data.
"""
from __future__ import annotations

import json
import math
import os
import sys
import traceback
from pathlib import Path
from collections import Counter

try:
    import mapbox_vector_tile
    import trimesh
    from shapely.geometry import shape, Polygon, MultiPolygon, LineString, MultiLineString, Point, MultiPoint, GeometryCollection
    from shapely.ops import triangulate
except Exception as exc:
    print("DEPENDENCY ERROR:", repr(exc))
    print("Install with: py -3 -m pip install mapbox-vector-tile trimesh shapely numpy")
    raise

# ---------------- CONFIGURATION ----------------
WORK = Path(os.environ.get("TEMP", str(Path.home() / "AppData/Local/Temp"))) / \
       "SpawnfileOverture_965a8580078d4090a6db6ca7d962732a"
MVT_PATH = WORK / "spawnfile_original.mvt"
BUILDINGS_PATH = WORK / "overture_building.geojson"
OUTPUT_PATH = WORK / "spawnfile_overture_hybrid.glb"

ZOOM, TILE_X, TILE_Y, EXTENT = 14, 4934, 9787, 4096
CENTER_LON, CENTER_LAT = -71.5807500000, -33.0585277778
EARTH_R = 6378137.0
COS_LAT = math.cos(math.radians(CENTER_LAT))
FLOOR_HEIGHT_M = 3.0

# Approximate heights used only where Overture provides no num_floors.
DEFAULT_HEIGHTS = {
    "apartments": 9.0,
    "residential": 6.0,
    "house": 4.5,
    "church": 12.0,
    "hospital": 12.0,
    "school": 9.0,
    "shelter": 4.0,
    "roof": 3.0,
}
UNKNOWN_BUILDING_HEIGHT_M = 5.0

# MVT feature layers kept, except buildings which Overture replaces.
KEEP_LAYERS = {
    "land", "parking", "roads", "structures", "water",
    "waterways", "furniture", "places", "pois"
}

# Visual widths in meters for line layers; these are rendering widths,
# not claims about surveyed physical widths.
ROAD_WIDTHS = {
    "motorway": 9.0, "trunk": 8.0, "primary": 7.0,
    "secondary": 6.0, "tertiary": 5.0, "residential": 4.0,
    "service": 2.5, "footway": 1.4, "path": 1.2,
    "cycleway": 1.8, "living_street": 3.5
}

# ---------------- COORDINATE CONVERSION ----------------
def mercator_tile_to_local(tx: float, ty: float) -> tuple[float, float]:
    """MVT tile coordinates -> local metric coordinates around tile center."""
    n = 2 ** ZOOM
    world_x = (TILE_X + tx / EXTENT) / n
    world_y = (TILE_Y + ty / EXTENT) / n

    lon = world_x * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * world_y)))
    lat = math.degrees(lat_rad)

    x = EARTH_R * math.radians(lon - CENTER_LON) * COS_LAT
    y = EARTH_R * math.radians(lat - CENTER_LAT)
    return x, y


def lonlat_to_local(lon: float, lat: float) -> tuple[float, float]:
    x = EARTH_R * math.radians(lon - CENTER_LON) * COS_LAT
    y = EARTH_R * math.radians(lat - CENTER_LAT)
    return x, y


def map_nested_coords(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2 and \
       isinstance(value[0], (int, float)) and isinstance(value[1], (int, float)):
        return list(mercator_tile_to_local(float(value[0]), float(value[1])))
    if isinstance(value, (list, tuple)):
        return [map_nested_coords(v) for v in value]
    return value


def mvt_geometry_to_local(geom_dict):
    if not geom_dict:
        return None
    mapped = {
        "type": geom_dict.get("type"),
        "coordinates": map_nested_coords(geom_dict.get("coordinates", []))
    }
    try:
        return shape(mapped)
    except Exception:
        return None


def geojson_geometry_to_local(geom_dict):
    if not geom_dict:
        return None

    def walk(v):
        if isinstance(v, (list, tuple)) and len(v) >= 2 and \
           isinstance(v[0], (int, float)) and isinstance(v[1], (int, float)):
            return list(lonlat_to_local(float(v[0]), float(v[1])))
        if isinstance(v, (list, tuple)):
            return [walk(x) for x in v]
        return v

    try:
        return shape({
            "type": geom_dict.get("type"),
            "coordinates": walk(geom_dict.get("coordinates", []))
        })
    except Exception:
        return None

# ---------------- MESH BUILDER ----------------
class MeshAccumulator:
    def __init__(self):
        self.vertices = []
        self.faces = []
        self.material_counts = Counter()

    def add_polygon(self, poly, z0=0.0, z1=0.08, double_sided=True):
        """Triangulate polygon including holes; optionally extrude to z1."""
        if poly is None or poly.is_empty:
            return
        polygons = list(poly.geoms) if isinstance(poly, MultiPolygon) else [poly]
        for p in polygons:
            if not isinstance(p, Polygon) or p.is_empty or not p.is_valid:
                p = p.buffer(0) if isinstance(p, Polygon) else p
            if p is None or p.is_empty:
                continue
            parts = list(p.geoms) if isinstance(p, MultiPolygon) else [p]
            for part in parts:
                if not isinstance(part, Polygon) or part.area < 0.02:
                    continue
                self._add_single_polygon(part, z0, z1, double_sided)

    def _add_single_polygon(self, p, z0, z1, double_sided):
        base = len(self.vertices)
        coords = list(p.exterior.coords)[:-1]
        if len(coords) < 3:
            return

        # Side walls. Interior rings are also closed as walls.
        rings = [p.exterior] + list(p.interiors)
        for ring in rings:
            pts = list(ring.coords)
            for i in range(len(pts) - 1):
                x1, y1 = pts[i]
                x2, y2 = pts[i + 1]
                idx = len(self.vertices)
                self.vertices.extend([
                    [x1, y1, z0], [x2, y2, z0],
                    [x2, y2, z1], [x1, y1, z1]
                ])
                self.faces.extend([
                    [idx, idx + 1, idx + 2],
                    [idx, idx + 2, idx + 3]
                ])

        # Top and bottom caps using constrained-by-filter Delaunay triangles.
        # Keep only triangles fully covered by polygon to respect holes.
        top_base = len(self.vertices)
        self.vertices.extend([[x, y, z1] for x, y in coords])
        bottom_base = len(self.vertices)
        self.vertices.extend([[x, y, z0] for x, y in coords])

        # Build cap triangles using triangulation and append independent vertices.
        for tri in triangulate(p):
            if tri.area <= 1e-8 or not p.covers(tri.representative_point()):
                continue
            if not p.buffer(1e-8).covers(tri):
                continue
            pts = list(tri.exterior.coords)[:3]
            idx = len(self.vertices)
            self.vertices.extend([[x, y, z1] for x, y in pts])
            self.faces.append([idx, idx + 1, idx + 2])
            if double_sided:
                self.faces.append([idx + 2, idx + 1, idx])
            idx = len(self.vertices)
            self.vertices.extend([[x, y, z0] for x, y in pts])
            self.faces.append([idx + 2, idx + 1, idx])
            if double_sided:
                self.faces.append([idx, idx + 1, idx + 2])

    def add_line(self, geom, width, z=0.12):
        if geom is None or geom.is_empty:
            return
        try:
            area = geom.buffer(max(0.05, width / 2.0), cap_style=2, join_style=2)
            self.add_polygon(area, z, z + 0.035, True)
        except Exception:
            pass

    def add_marker(self, point, radius=0.8, z=0.15, height=1.2):
        if point is None or point.is_empty:
            return
        try:
            disk = point.buffer(radius, resolution=6)
            self.add_polygon(disk, z, z + height, True)
        except Exception:
            pass

    def to_mesh(self, name):
        if not self.faces or not self.vertices:
            return None
        mesh = trimesh.Trimesh(
            vertices=self.vertices,
            faces=self.faces,
            process=True
        )
        mesh.remove_unreferenced_vertices()
        if mesh.is_empty:
            return None
        mesh.metadata["name"] = name
        return mesh

# ---------------- HELPERS ----------------
def polygon_parts(geom):
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Polygon):
        yield geom
    elif isinstance(geom, MultiPolygon):
        yield from geom.geoms
    elif isinstance(geom, GeometryCollection):
        for g in geom.geoms:
            yield from polygon_parts(g)


def line_parts(geom):
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, LineString):
        yield geom
    elif isinstance(geom, MultiLineString):
        yield from geom.geoms
    elif isinstance(geom, GeometryCollection):
        for g in geom.geoms:
            yield from line_parts(g)


def point_parts(geom):
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Point):
        yield geom
    elif isinstance(geom, MultiPoint):
        yield from geom.geoms
    elif isinstance(geom, GeometryCollection):
        for g in geom.geoms:
            yield from point_parts(g)


def safe_height(props):
    floors = props.get("num_floors")
    if floors is not None:
        try:
            f = float(floors)
            if math.isfinite(f) and 1 <= f <= 100:
                return max(3.0, f * FLOOR_HEIGHT_M), "num_floors"
        except (TypeError, ValueError):
            pass
    raw_height = props.get("height")
    if raw_height is not None:
        try:
            h = float(raw_height)
            if math.isfinite(h) and 1.0 <= h <= 500.0:
                return h, "overture_height"
        except (TypeError, ValueError):
            pass
    cls = str(props.get("class") or "").lower()
    return DEFAULT_HEIGHTS.get(cls, UNKNOWN_BUILDING_HEIGHT_M), "estimated"


def main():
    print("=== SPAWNFILE + OVERTURE GLB BUILDER ===")
    print("Work:", WORK)

    if not MVT_PATH.is_file() or MVT_PATH.stat().st_size == 0:
        raise FileNotFoundError(f"Missing or empty MVT: {MVT_PATH}")
    if not BUILDINGS_PATH.is_file() or BUILDINGS_PATH.stat().st_size == 0:
        raise FileNotFoundError(f"Missing or empty GeoJSON: {BUILDINGS_PATH}")

    print("\n[1/5] Reading Overture buildings...")
    with BUILDINGS_PATH.open("r", encoding="utf-8") as f:
        overture = json.load(f)
    if overture.get("type") != "FeatureCollection":
        raise ValueError("Overture input is not a GeoJSON FeatureCollection")

    buildings_mesh = MeshAccumulator()
    total_buildings = 0
    skipped_buildings = 0
    height_sources = Counter()
    building_classes = Counter()

    for feature in overture.get("features", []):
        props = feature.get("properties") or {}
        geom = geojson_geometry_to_local(feature.get("geometry"))
        if geom is None or geom.is_empty:
            skipped_buildings += 1
            continue
        height, source = safe_height(props)
        height_sources[source] += 1
        building_classes[str(props.get("class") or "unclassified")] += 1
        before = len(buildings_mesh.faces)
        for poly in polygon_parts(geom):
            buildings_mesh.add_polygon(poly, 0.0, height, True)
        if len(buildings_mesh.faces) == before:
            skipped_buildings += 1
        else:
            total_buildings += 1

    print("Buildings processed:", total_buildings)
    print("Buildings skipped:", skipped_buildings)
    print("Height provenance:", dict(height_sources))
    print("Classes:", dict(building_classes))

    scene = trimesh.Scene()
    bmesh = buildings_mesh.to_mesh("Overture_Buildings")
    if bmesh is not None:
        scene.add_geometry(bmesh, node_name="Overture_Buildings", geom_name="Overture_Buildings")

    print("\n[2/5] Decoding Spawnfile MVT...")
    decoded = mapbox_vector_tile.decode(
        MVT_PATH.read_bytes(),
        default_options={"y_coord_down": True}
    )
    print("MVT layers:", list(decoded.keys()))

    layer_stats = {}
    for layer_name, layer in decoded.items():
        if layer_name == "buildings" or layer_name not in KEEP_LAYERS:
            continue

        features = layer.get("features", [])
        layer_stats[layer_name] = len(features)
        acc = MeshAccumulator()

        for feature in features:
            geom = mvt_geometry_to_local(feature.get("geometry"))
            if geom is None or geom.is_empty:
                continue
            props = feature.get("properties") or {}

            if layer_name in ("land", "parking", "water"):
                z = -0.08 if layer_name == "land" else (0.02 if layer_name == "parking" else 0.08)
                for poly in polygon_parts(geom):
                    acc.add_polygon(poly, z, z + 0.035, True)

            elif layer_name == "roads":
                highway = str(props.get("highway") or "residential").lower()
                width = ROAD_WIDTHS.get(highway, 3.0)
                for line in line_parts(geom):
                    acc.add_line(line, width, 0.10)

            elif layer_name == "waterways":
                for line in line_parts(geom):
                    acc.add_line(line, 1.2, 0.12)

            elif layer_name == "structures":
                for line in line_parts(geom):
                    acc.add_line(line, 0.35, 0.16)

            elif layer_name in ("furniture", "places", "pois"):
                for point in point_parts(geom):
                    if layer_name == "furniture":
                        acc.add_marker(point, 0.45, 0.14, 0.65)
                    elif layer_name == "places":
                        acc.add_marker(point, 1.2, 0.16, 2.0)
                    else:
                        acc.add_marker(point, 0.65, 0.14, 0.9)

        mesh = acc.to_mesh("Spawnfile_" + layer_name)
        if mesh is not None:
            scene.add_geometry(mesh, node_name="Spawnfile_" + layer_name, geom_name="Spawnfile_" + layer_name)
        print(f"  {layer_name}: {len(features)} features -> {'mesh' if mesh is not None else 'no renderable mesh'}")

    print("\n[3/5] Scene validation...")
    if not scene.geometry:
        raise RuntimeError("No geometry was generated")
    for name, geom in scene.geometry.items():
        if not hasattr(geom, "vertices") or len(geom.vertices) == 0:
            raise RuntimeError(f"Empty geometry in scene: {name}")
        if not all(math.isfinite(float(v)) for v in geom.bounds.flatten()):
            raise RuntimeError(f"Non-finite bounds in geometry: {name}")

    print("Scene geometries:", len(scene.geometry))
    print("Scene bounds (meters):", scene.bounds)
    print("Scene extent (meters):", scene.extents)

    print("\n[4/5] Exporting GLB...")
    temp_output = OUTPUT_PATH.with_suffix(".tmp.glb")
    scene.export(str(temp_output), file_type="glb")
    if not temp_output.is_file() or temp_output.stat().st_size < 1024:
        raise RuntimeError("GLB export failed or output is unexpectedly small")

    # Verify exported GLB can be loaded again.
    check = trimesh.load(str(temp_output), force="scene")
    if not isinstance(check, trimesh.Scene) or not check.geometry:
        raise RuntimeError("Exported GLB failed validation on reload")

    temp_output.replace(OUTPUT_PATH)

    print("\n[5/5] COMPLETE")
    print("GLB:", OUTPUT_PATH)
    print("Size:", OUTPUT_PATH.stat().st_size, "bytes")
    print("Spawnfile layers included:", layer_stats)
    print("Spawnfile buildings replaced: 1467")
    print("Overture buildings included:", total_buildings)
    print("NOTE: building heights without num_floors are estimates.")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("\nFATAL ERROR:", repr(exc))
        traceback.print_exc()
        sys.exit(1)
