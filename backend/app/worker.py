from __future__ import annotations
import math, json, subprocess, sys, traceback
from pathlib import Path
from typing import Callable
import requests
import duckdb
import numpy as np
from PIL import Image
import trimesh

EARTH_R = 6378137.0
OVERTURE_RELEASE = "2026-12-16.0"
SPAWNFILE_INDEX = "https://maps.spawnfile.io/osm/latest.json"
TERRARIUM = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"

def xyz(lon: float, lat: float, z: int):
    lat = max(-85.05112878, min(85.05112878, lat))
    n = 2 ** z
    x = int((lon + 180.0) / 360.0 * n)
    latr = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(latr)) / math.pi) / 2.0 * n)
    return max(0, min(n-1, x)), max(0, min(n-1, y))

def tile_bounds(x, y, z):
    n = 2 ** z
    west = x / n * 360.0 - 180.0
    east = (x+1) / n * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2*y/n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2*(y+1)/n))))
    return west, south, east, north

def fetch(url: str, path: Path, timeout=90):
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "SpawnfileOvertureBuilder/0.1"})
    r.raise_for_status()
    if not r.content:
        raise RuntimeError(f"Respuesta vacía: {url}")
    path.write_bytes(r.content)

def get_overture_geojson(bounds, out_path: Path, progress):
    west, south, east, north = bounds
    progress(20, "Consultando edificios Overture")
    # DuckDB realiza el filtro espacial directamente sobre GeoParquet remoto.
    con = duckdb.connect(database=":memory:")
    try:
        con.execute("INSTALL httpfs; LOAD httpfs;")
        con.execute("INSTALL spatial; LOAD spatial;")
        con.execute("SET s3_region='us-west-2';")
        parquet_glob = (
            f"s3://overturemaps-us-west-2/release/{OVERTURE_RELEASE}/"
            "theme=buildings/type=building/*"
        )
        query = f"""
          SELECT
            ST_AsGeoJSON(geometry) AS geom,
            class,
            num_floors,
            height
          FROM read_parquet('{parquet_glob}', filename=true, hive_partitioning=true)
          WHERE bbox.xmin <= {east} AND bbox.xmax >= {west}
            AND bbox.ymin <= {north} AND bbox.ymax >= {south}
        """
        rows = con.execute(query).fetchall()
        features = []
        for geom, cls, floors, height in rows:
            if not geom:
                continue
            try:
                geometry = json.loads(geom)
            except Exception:
                continue
            features.append({
                "type": "Feature",
                "properties": {"class": cls, "num_floors": floors, "height": height},
                "geometry": geometry
            })
        out_path.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
        if not features:
            raise RuntimeError("Overture no devolvió edificios en el tile. Comprueba la release y el área.")
    finally:
        con.close()

def terrarium_height(rgb):
    r, g, b = [int(v) for v in rgb]
    return (r * 256.0 + g + b / 256.0) - 32768.0

def add_dem_and_drape(glb_path: Path, dem_path: Path, bounds, center_lon, center_lat, zoom, tx, ty):
    image = Image.open(dem_path).convert("RGB")
    pixels = np.asarray(image, dtype=np.uint8)
    h, w, _ = pixels.shape
    west, south, east, north = bounds
    cos_lat = math.cos(math.radians(center_lat))

    def local_to_pixel(lx, ly):
        lon = center_lon + math.degrees(lx / (EARTH_R * cos_lat))
        lat = center_lat + math.degrees(ly / EARTH_R)
        px = ((lon + 180.0) / 360.0 * (2**zoom) - tx) * w
        lat_rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
        world_y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2**zoom)
        py = (world_y - ty) * h
        return int(np.clip(round(px), 0, w-1)), int(np.clip(round(py), 0, h-1))

    def sample(lx, ly):
        px, py = local_to_pixel(lx, ly)
        return terrarium_height(pixels[py, px]) - reference

    reference = terrarium_height(pixels[h//2, w//2])
    scene = trimesh.load(glb_path, force="scene")
    if not isinstance(scene, trimesh.Scene):
        raise RuntimeError("No se pudo abrir el GLB antes de aplicar DEM")

    # Ajusta todas las geometrías a la elevación real del terreno en XY.
    for geom in scene.geometry.values():
        verts = np.asarray(geom.vertices, dtype=float).copy()
        if len(verts):
            for i in range(len(verts)):
                verts[i, 2] += sample(float(verts[i, 0]), float(verts[i, 1]))
            geom.vertices = verts

    # Malla de terreno con muestras de la imagen DEM.
    steps = 48
    xs = np.linspace(0, w-1, steps+1)
    ys = np.linspace(0, h-1, steps+1)
    vertices = []
    for py in ys:
        for px in xs:
            lon = (tx + px / w) / (2**zoom) * 360.0 - 180.0
            world_y = (ty + py / h) / (2**zoom)
            lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2*world_y))))
            lx = EARTH_R * math.radians(lon-center_lon) * cos_lat
            ly = EARTH_R * math.radians(lat-center_lat)
            ix, iy = int(round(px)), int(round(py))
            z = terrarium_height(pixels[iy, ix]) - reference
            vertices.append([lx, ly, z])
    faces = []
    stride = steps + 1
    for row in range(steps):
        for col in range(steps):
            a = row*stride+col
            b, c, d = a+1, a+stride, a+stride+1
            faces.extend([[a, c, b], [b, c, d]])
    terrain = trimesh.Trimesh(vertices=np.asarray(vertices), faces=np.asarray(faces), process=False)
    terrain.visual.face_colors = [110, 125, 105, 255]
    scene.add_geometry(terrain, node_name="Terrarium_Terrain", geom_name="Terrarium_Terrain")
    tmp = glb_path.with_suffix(".terrain.tmp.glb")
    scene.export(tmp, file_type="glb")
    check = trimesh.load(tmp, force="scene")
    if not isinstance(check, trimesh.Scene) or not check.geometry:
        raise RuntimeError("Validación posterior al DEM falló")
    tmp.replace(glb_path)

def build_glb(latitude, longitude, zoom, work: Path, progress: Callable):
    tx, ty = xyz(longitude, latitude, zoom)
    bounds = tile_bounds(tx, ty, zoom)
    center_lon = (bounds[0] + bounds[2]) / 2
    center_lat = (bounds[1] + bounds[3]) / 2
    progress(5, f"Tile XYZ {zoom}/{tx}/{ty}: descargando Spawnfile")
    index = requests.get(SPAWNFILE_INDEX, timeout=30)
    index.raise_for_status()
    metadata = index.json()
    build = metadata.get("build") or metadata.get("version") or "latest"
    # El formato documentado por el índice puede cambiar; permite detectar error de URL.
    mvt_url = f"https://maps.spawnfile.io/osm/{build}/{zoom}/{tx}/{ty}.mvt"
    mvt_path = work / "spawnfile_original.mvt"
    fetch(mvt_url, mvt_path)
    if mvt_path.stat().st_size < 20:
        raise RuntimeError("El MVT de Spawnfile parece vacío o inválido")

    geojson_path = work / "overture_building.geojson"
    get_overture_geojson(bounds, geojson_path, progress)

    progress(60, "Descargando modelo global de elevación Terrarium")
    dem_path = work / "terrain.png"
    fetch(TERRARIUM.format(z=zoom, x=tx, y=ty), dem_path)

    progress(70, "Construyendo geometría híbrida")
    # El builder probado previamente se incluye como módulo independiente.
    builder_path = Path(__file__).with_name("hybrid_builder.py")
    spec = __import__("importlib.util").util.spec_from_file_location("hybrid_builder", builder_path)
    module = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.WORK = work
    module.MVT_PATH = mvt_path
    module.BUILDINGS_PATH = geojson_path
    module.OUTPUT_PATH = work / "spawnfile_overture_hybrid.glb"
    module.ZOOM, module.TILE_X, module.TILE_Y = zoom, tx, ty
    module.CENTER_LON, module.CENTER_LAT = center_lon, center_lat
    module.COS_LAT = math.cos(math.radians(center_lat))
    module.main()

    progress(90, "Aplicando elevación al terreno y a las geometrías")
    add_dem_and_drape(module.OUTPUT_PATH, dem_path, bounds, center_lon, center_lat, zoom, tx, ty)
    progress(98, "Validando archivo GLB")
    final = trimesh.load(module.OUTPUT_PATH, force="scene")
    if not isinstance(final, trimesh.Scene) or not final.geometry:
        raise RuntimeError("El GLB final no pasó la validación")
    return module.OUTPUT_PATH
