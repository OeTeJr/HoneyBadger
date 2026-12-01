import io
import os
import tarfile
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from backend.app.config import settings, PROJECT_ROOT

router = APIRouter(prefix="/releases", tags=["releases"])

@router.get("/latest")
async def get_latest_version():
    return {
        "version": settings.version,
        "linux_binary": "honeybadger-agent-linux",
        "windows_binary": "honeybadger-agent-windows.exe",
        "windows_tray": "honeybadger-tray.exe",
        "windows_icon": "icon.ico",
        "agent_bundle": "agent_bundle.tar.gz"
    }

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
}

@router.get("/{filename}")
async def download_release(filename: str):
    # Always generate agent_bundle.tar.gz dynamically in memory (works even if releases_dir is mounted :ro)
    if filename == "agent_bundle.tar.gz":
        agent_dir = PROJECT_ROOT / "agent"
        if not agent_dir.exists():
            agent_dir = Path("/app/agent")

        if agent_dir.exists():
            def _tar_filter(tarinfo):
                if "__pycache__" in tarinfo.name or tarinfo.name.endswith(".pyc"):
                    return None
                return tarinfo

            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                tar.add(str(agent_dir), arcname="agent", filter=_tar_filter)
            headers = {
                **NO_CACHE_HEADERS,
                "Content-Disposition": f'attachment; filename="{filename}"',
            }
            return Response(content=buf.getvalue(), media_type="application/gzip", headers=headers)

        fallback_path = settings.releases_dir / filename
        if fallback_path.exists() and fallback_path.is_file():
            return FileResponse(path=fallback_path, filename=filename, media_type="application/gzip", headers=NO_CACHE_HEADERS)
        raise HTTPException(status_code=404, detail="Agent-Quellcode für Linux-Bundle nicht gefunden.")

    # Secure path resolution to prevent directory traversal
    file_path = (settings.releases_dir / filename).resolve()
    base_dir = settings.releases_dir.resolve()
    if not str(file_path).startswith(str(base_dir)):
        raise HTTPException(status_code=403, detail="Zugriff verweigert.")

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail=f"Release-Datei '{filename}' nicht gefunden.")
    return FileResponse(path=file_path, filename=filename, media_type="application/octet-stream", headers=NO_CACHE_HEADERS)
