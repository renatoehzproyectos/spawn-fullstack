from __future__ import annotations
import os, uuid, threading, traceback
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from .worker import build_glb

DATA = Path(os.environ.get("DATA_DIR", "/tmp/spawnfile-jobs"))
DATA.mkdir(parents=True, exist_ok=True)
JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()

app = FastAPI(title="Spawnfile Overture GLB API", version="0.1.0")
origins = [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",") if x.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if origins == ["*"] else origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

class BuildRequest(BaseModel):
    latitude: float = Field(ge=-85.05112878, le=85.05112878)
    longitude: float = Field(ge=-180, le=180)
    zoom: int = Field(default=14, ge=10, le=17)

@app.get("/health")
def health():
    return {"status": "ok", "version": app.version}

@app.post("/api/jobs", status_code=202)
def create_job(payload: BuildRequest, background: BackgroundTasks):
    job_id = uuid.uuid4().hex
    out_dir = DATA / job_id
    out_dir.mkdir(parents=True, exist_ok=False)
    with LOCK:
        JOBS[job_id] = {"id": job_id, "status": "queued", "progress": 0, "message": "En cola"}
    background.add_task(run_job, job_id, payload.model_dump(), out_dir)
    return {"id": job_id, "status": "queued"}

def run_job(job_id: str, params: dict, out_dir: Path):
    def update(status=None, progress=None, message=None):
        with LOCK:
            job = JOBS.get(job_id)
            if not job:
                return
            if status is not None: job["status"] = status
            if progress is not None: job["progress"] = progress
            if message is not None: job["message"] = message
    try:
        update("running", 2, "Preparando datos geográficos")
        output = build_glb(params["latitude"], params["longitude"], params["zoom"], out_dir,
                           progress=lambda p, m: update(progress=p, message=m))
        update("completed", 100, "GLB generado y validado")
        with LOCK:
            JOBS[job_id]["filename"] = output.name
            JOBS[job_id]["size"] = output.stat().st_size
    except Exception as exc:
        traceback.print_exc()
        update("failed", 100, f"{type(exc).__name__}: {str(exc)[:500]}")

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado o instancia reiniciada")
        return dict(job)

@app.get("/api/jobs/{job_id}/download")
def download(job_id: str):
    with LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("status") != "completed":
            raise HTTPException(409, "El GLB todavía no está disponible")
        path = DATA / job_id / job.get("filename", "")
    if not path.is_file():
        raise HTTPException(404, "El archivo temporal ya no existe; vuelve a generarlo")
    return FileResponse(path, media_type="model/gltf-binary", filename="spawnfile_overture_terrain.glb")
