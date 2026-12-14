"""Backlot server — FastAPI app: board state API, SSE change feed, media.

The watcher observes ``projects/`` with watchfiles; on any change it bumps a
per-project version and wakes SSE subscribers, who tell the browser to
refetch state. The server never writes to project directories.
"""

from __future__ import annotations

import json
import asyncio
import os
import re
import shutil
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from lib.ollama_local import OLLAMA_MODEL, OllamaError, generate_explainer_script, model_status
from backlot.generation import run_generation
from backlot.state import (
    PROJECTS_DIR,
    REPO_ROOT,
    list_projects,
    load_board_state,
    series_from_disk,
    summarize_project,
)

UI_DIR = Path(__file__).resolve().parent / "ui"
THUMB_CACHE_DIR = REPO_ROOT / ".backlot" / "thumbs"
PROJECT_ARCHIVE_DIR = REPO_ROOT / ".backlot" / "project-archive"
THUMB_WIDTHS = (320, 640, 960)

# Paths inside a project whose changes are pure noise for the board.
_IGNORE_PARTS = {"node_modules", ".git", "__pycache__", ".cache"}

SSE_HEARTBEAT_SECONDS = 15


def _ui_html(name: str, assets: tuple[str, ...]) -> HTMLResponse:
    html = (UI_DIR / name).read_text(encoding="utf-8")
    for asset in assets:
        path = UI_DIR / asset
        if path.is_file():
            version = str(int(path.stat().st_mtime))
            html = html.replace(f"/ui/{asset}", f"/ui/{asset}?v={version}")
    return HTMLResponse(html)


class ChangeHub:
    """Fan-out of project-change notifications to SSE subscribers.

    Subscriptions are filtered: a board subscribed to one project only ever
    receives that project's ids, so unrelated-project bursts can't flood its
    queue and starve out the one notification it actually needs.
    """

    def __init__(self) -> None:
        self._subscribers: dict[asyncio.Queue, Optional[str]] = {}

    def subscribe(self, project_id: Optional[str] = None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subscribers[q] = project_id
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.pop(q, None)

    def publish(self, project_id: str) -> None:
        for q, only in list(self._subscribers.items()):
            if only is not None and only != project_id:
                continue
            try:
                q.put_nowait(project_id)
            except asyncio.QueueFull:
                # Queue holds only THIS subscriber's relevant ids, so a full
                # queue already guarantees a pending wake-up → safe to drop.
                pass


hub = ChangeHub()

# Library summaries are expensive to derive (full state parse per project);
# cache per project and invalidate from the watcher.
_summary_cache: dict[str, dict] = {}
_generation_jobs: dict[str, dict] = {}


def _generation_active() -> bool:
    return any(job.get("status") in {"queued", "running"} for job in _generation_jobs.values())


def _invalidate_summary(project_id: str) -> None:
    _summary_cache.pop(project_id, None)


class GenerationRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=400)
    title: str | None = Field(default=None, max_length=160)
    instructions: str = Field(default="", max_length=1500)
    duration_seconds: Literal[30, 60, 90] = 60
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    visual_style: Literal["clean-professional", "flat-motion-graphics", "minimalist-diagram"] = "clean-professional"
    voice: Literal["tr", "tr+f3", "tr+m3"] = "tr"
    subtitles: bool = True
    background_music: bool = True

    @field_validator("topic")
    @classmethod
    def normalize_topic(cls, value: str) -> str:
        value = "".join(char for char in value if char >= " " and char != "\x7f").strip()
        if len(value) < 3:
            raise ValueError("topic must contain at least 3 visible characters")
        return value

    @field_validator("title", "instructions")
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = "".join(char for char in value if char >= " " and char != "\x7f").strip()
        return value or None

    @model_validator(mode="after")
    def validate_format_duration(self):
        if self.aspect_ratio == "1:1" and self.duration_seconds > 60:
            raise ValueError("Kare videolar en fazla 60 saniye olabilir.")
        return self


class RenameProjectRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)

    @field_validator("title")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        value = "".join(char for char in value if char >= " " and char != "\x7f").strip()
        if not value:
            raise ValueError("Proje adı boş olamaz.")
        return value


class ScriptDraftRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=400)
    duration_seconds: int = Field(default=60, ge=15, le=180)
    research_brief: dict | None = None

    @field_validator("topic")
    @classmethod
    def normalize_topic(cls, value: str) -> str:
        value = "".join(char for char in value if char >= " " and char != "\x7f").strip()
        if len(value) < 3:
            raise ValueError("topic must contain at least 3 visible characters")
        return value

    @field_validator("research_brief")
    @classmethod
    def limit_research_brief(cls, value: dict | None) -> dict | None:
        if value is not None and len(json.dumps(value, ensure_ascii=False)) > 10_000:
            raise ValueError("research_brief must be 10 KB or smaller")
        return value


def _cached_summaries() -> list[dict]:
    if not PROJECTS_DIR.is_dir():
        return []
    summaries = []
    for entry in sorted(PROJECTS_DIR.iterdir()):
        if not entry.is_dir() or entry.name.startswith(("_", ".")):
            continue
        cached = _summary_cache.get(entry.name)
        if cached is None:
            try:
                cached = summarize_project(entry)
            except Exception:
                cached = {
                    "project_id": entry.name, "title": entry.name,
                    "series": series_from_disk(entry),
                    "pipeline_type": "unknown", "has_pipeline_state": False,
                    "poster": None, "live": False, "last_activity": 0,
                    "active_stage": None, "awaiting_human": False,
                    "stage_states": [], "completed_count": 0,
                    "render_count": 0, "scene_count": 0, "error": "unreadable",
                }
            _summary_cache[entry.name] = cached
        summaries.append(cached)
    summaries.sort(key=lambda s: (not s["live"], -(s["last_activity"] or 0)))
    return summaries


# Watch-loop hot path: pure string comparison, no per-path filesystem calls
# (change batches can be thousands of paths during a render).
import os as _os

_PROJECTS_ROOT_STR = _os.path.normcase(str(PROJECTS_DIR.resolve()))


def _project_of_change(path_str: str) -> Optional[str]:
    """Map a changed filesystem path to a project id (None = irrelevant)."""
    norm = _os.path.normcase(_os.path.normpath(path_str))
    if not norm.startswith(_PROJECTS_ROOT_STR):
        return None
    rel = norm[len(_PROJECTS_ROOT_STR):].lstrip("\\/")
    if not rel:
        return None
    parts = rel.replace("\\", "/").split("/")
    if _IGNORE_PARTS.intersection(parts):
        return None
    return parts[0]


async def _watch_projects() -> None:
    """Background task: watch projects/ and publish debounced changes."""
    try:
        from watchfiles import awatch
    except ImportError:
        return  # watcher unavailable → board still works via manual refresh
    if not PROJECTS_DIR.is_dir():
        return
    async for changes in awatch(PROJECTS_DIR, recursive=True, step=400):
        touched: set[str] = set()
        for _change, path_str in changes:
            pid = _project_of_change(path_str)
            if pid:
                touched.add(pid)
        for pid in touched:
            _invalidate_summary(pid)
            hub.publish(pid)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Own and cleanly stop the project watcher with FastAPI's lifespan API."""

    task = asyncio.create_task(_watch_projects())
    app.state.watch_task = task
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    app = FastAPI(title="Backlot", docs_url=None, redoc_url=None, lifespan=_lifespan)

    # ---- API ----------------------------------------------------------

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True, "app": "backlot"}

    @app.get("/api/generation-capability")
    async def generation_capability() -> dict:
        """Report readiness of the actual free, local animated-explainer path."""
        model = await asyncio.to_thread(model_status)
        local_tools = {"ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe")),
                       "espeak_ng": bool(shutil.which("espeak-ng"))}
        ready = bool(model["available"] and all(local_tools.values()))
        return {
            "pipeline": "animated-explainer",
            "available": ready,
            "script_available": model["available"],
            "script_model": OLLAMA_MODEL,
            "script_endpoint": "/api/script-draft",
            "local_tools": local_tools,
            "reason": None if ready else model["reason"] or "Gerekli yerel üretim araçlarından biri bulunamadı.",
            "paid_services": False,
            "music_source": "FFmpeg ile üretilen özgün yerel müzik yatağı",
        }

    @app.post("/api/script-draft")
    async def script_draft(payload: ScriptDraftRequest, request: Request) -> dict:
        """Draft one Turkish script through the loopback-only local Ollama model."""
        _require_same_origin(request)
        status = await asyncio.to_thread(model_status)
        if not status["available"]:
            raise HTTPException(status_code=503, detail=status["reason"])
        try:
            script = await asyncio.to_thread(
                generate_explainer_script,
                topic=payload.topic,
                duration_seconds=payload.duration_seconds,
                research_brief=payload.research_brief,
            )
        except OllamaError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "pipeline": "animated-explainer",
            "stage": "script",
            "model": OLLAMA_MODEL,
            "script": script,
            "paid_services": False,
        }

    @app.get("/api/videos")
    async def videos() -> list[dict]:
        return await asyncio.to_thread(_list_rendered_videos)

    @app.post("/api/generations", status_code=202)
    async def start_generation(payload: "GenerationRequest", request: Request) -> dict:
        _require_same_origin(request)
        status = await asyncio.to_thread(model_status)
        missing = [name for name, executable in (("ffmpeg", "ffmpeg"), ("ffprobe", "ffprobe"), ("espeak-ng", "espeak-ng"))
                   if not shutil.which(executable)]
        if not status["available"] or missing:
            reasons = [status["reason"]] if not status["available"] else []
            if missing:
                reasons.append("Eksik yerel araçlar: " + ", ".join(missing))
            raise HTTPException(status_code=503, detail={"code": "local_pipeline_unavailable", "message": " ".join(reasons)})
        if _generation_active():
            raise HTTPException(status_code=409, detail={"code": "generation_in_progress",
                                                         "message": "Bir video üretimi sürüyor. Bittiğinde yeniden deneyebilirsin."})
        project_id = f"explainer-{uuid.uuid4().hex[:12]}"
        options = payload.model_dump()
        job = {"job_id": project_id, "project_id": project_id, "status": "queued", "stage": "research",
               "message": "Üretim kuyruğa alındı", "created_at": time.time(), "paid_services": False,
               "settings": {key: value for key, value in options.items() if key != "instructions"}}
        _generation_jobs[project_id] = job
        asyncio.create_task(_run_generation_job(project_id, payload.topic, options))
        return dict(job)

    @app.get("/api/generations/{job_id}")
    async def generation_status(job_id: str) -> dict:
        job = _generation_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Üretim işi bulunamadı")
        return dict(job)

    @app.get("/api/projects")
    async def projects() -> list:
        return await asyncio.to_thread(_cached_summaries)

    @app.patch("/api/project/{project_id}")
    async def rename_project(project_id: str, payload: RenameProjectRequest, request: Request) -> dict:
        _require_same_origin(request)
        project_dir = _safe_project_dir(project_id)
        marker_path = project_dir / "project.json"
        if marker_path.is_symlink():
            raise HTTPException(status_code=400, detail="Proje bilgisi güvenli bir dosya değil.")
        marker = {}
        if marker_path.exists():
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise HTTPException(status_code=409, detail="Proje bilgisi okunamadı; dosya korunarak işlem durduruldu.")
            if not isinstance(marker, dict):
                raise HTTPException(status_code=409, detail="Proje bilgisi beklenen biçimde değil.")
        marker["project_id"] = project_id
        marker["title"] = payload.title
        marker.setdefault("created_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        temp_path = project_dir / f".project-{uuid.uuid4().hex[:8]}.tmp"
        try:
            temp_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp_path, marker_path)
        except OSError as exc:
            with suppress(OSError):
                temp_path.unlink()
            raise HTTPException(status_code=500, detail="Proje adı kaydedilemedi.") from exc
        _invalidate_summary(project_id)
        hub.publish(project_id)
        return {"project_id": project_id, "title": payload.title}

    @app.delete("/api/project/{project_id}", status_code=202)
    async def archive_project(project_id: str, request: Request) -> dict:
        """Soft-delete a project by moving its intact directory to a local archive."""
        _require_same_origin(request)
        project_dir = _safe_project_dir(project_id)
        try:
            root = PROJECTS_DIR.resolve()
            resolved = project_dir.resolve(strict=True)
            resolved.relative_to(root)
            if project_dir.is_symlink():
                raise ValueError("symlink projects cannot be archived")
            PROJECT_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
            archive_name = f"{project_id}-{int(time.time())}-{uuid.uuid4().hex[:8]}"
            archive_path = PROJECT_ARCHIVE_DIR / archive_name
            shutil.move(str(resolved), str(archive_path))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Proje arşivlenemedi; dosyalar değiştirilmedi.") from exc
        _invalidate_summary(project_id)
        hub.publish(project_id)
        return {"project_id": project_id, "archived": True, "archive_id": archive_name}

    @app.get("/api/project/{project_id}/state")
    async def project_state(project_id: str) -> dict:
        project_dir = _safe_project_dir(project_id)
        return await asyncio.to_thread(load_board_state, project_dir)

    @app.get("/api/project/{project_id}/events")
    async def project_events(project_id: str, request: Request) -> StreamingResponse:
        _safe_project_dir(project_id)  # 404 early for unknown projects

        async def stream():
            q = hub.subscribe(project_id)
            try:
                yield _sse({"type": "hello", "project_id": project_id})
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        await asyncio.wait_for(q.get(), timeout=SSE_HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        yield _sse({"type": "heartbeat", "ts": time.time()})
                        continue
                    # Coalesce bursts: drain anything else queued.
                    while not q.empty():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    yield _sse({"type": "change", "project_id": project_id})
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        })

    @app.get("/api/library/events")
    async def library_events(request: Request) -> StreamingResponse:
        async def stream():
            q = hub.subscribe()
            try:
                yield _sse({"type": "hello"})
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        changed = await asyncio.wait_for(q.get(), timeout=SSE_HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        yield _sse({"type": "heartbeat", "ts": time.time()})
                        continue
                    while not q.empty():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    yield _sse({"type": "change", "project_id": changed})
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        })

    # ---- Thumbnails (downscaled, cached on disk) ------------------------

    @app.get("/thumb/{project_id}/{file_path:path}")
    async def thumb(project_id: str, file_path: str, w: int = 640) -> FileResponse:
        project_dir = _safe_project_dir(project_id)
        target = (project_dir / file_path).resolve()
        try:
            target.relative_to(project_dir.resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="path escapes project")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="media not found")
        width = min(THUMB_WIDTHS, key=lambda x: abs(x - w))
        cached = await asyncio.to_thread(_thumbnail_for, target, width)
        if cached is None:
            # Never fall back to raw video bytes for an <img> consumer (F-03);
            # non-thumbable images are safe to serve as-is.
            if target.suffix.lower() in {".mp4", ".webm", ".mov"}:
                raise HTTPException(status_code=404, detail="no poster frame available")
            return FileResponse(target)
        return FileResponse(cached, media_type="image/jpeg")

    # ---- Media (range requests handled by FileResponse) ---------------

    @app.get("/media/{project_id}/{file_path:path}")
    async def media(project_id: str, file_path: str) -> FileResponse:
        project_dir = _safe_project_dir(project_id)
        target = (project_dir / file_path).resolve()
        try:
            target.relative_to(project_dir.resolve())
        except ValueError:
            raise HTTPException(status_code=403, detail="path escapes project")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="media not found")
        return FileResponse(target)

    # ---- UI ------------------------------------------------------------

    @app.get("/p/{project_id}")
    async def board_page(project_id: str) -> HTMLResponse:
        return _ui_html("board.html", ("board.css", "board.js"))

    @app.get("/create")
    async def create_page() -> HTMLResponse:
        return _ui_html("create.html", ("create.css", "create.js"))

    @app.get("/ui/create.css")
    async def create_css() -> Response:
        return Response((UI_DIR / "create.css").read_text(encoding="utf-8"), media_type="text/css")

    @app.get("/ui/create.js")
    async def create_js() -> Response:
        return Response((UI_DIR / "create.js").read_text(encoding="utf-8"), media_type="text/javascript")

    @app.get("/p/{project_path:path}")
    async def board_page_path(project_path: str) -> HTMLResponse:
        return _ui_html("board.html", ("board.css", "board.js"))

    @app.get("/")
    async def library_page() -> HTMLResponse:
        return _ui_html("index.html", ("board.css", "library.js"))

    if UI_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    # The board is a long-lived SPA: a tab keeps running whatever board.js it
    # loaded, and browsers heuristically cache /ui assets. no-cache forces a
    # conditional revalidation (cheap 304 via ETag) on every load so UI fixes
    # show up on a plain refresh. Media/thumb responses keep normal caching.
    @app.middleware("http")
    async def ui_no_cache(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/ui") or path.startswith("/p/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # Loopback binding alone does not prevent browser DNS-rebinding requests.
    allowed_hosts = ["127.0.0.1", "localhost"]
    if os.environ.get("CODESPACES", "").lower() == "true":
        code_name = os.environ.get("CODESPACE_NAME", "")
        port_domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "")
        port = os.environ.get("BACKLOT_PORT", "4750")
        if (re.fullmatch(r"[a-z0-9-]{1,80}", code_name)
                and re.fullmatch(r"[a-z0-9.-]{1,120}", port_domain)
                and port.isdigit() and 1 <= int(port) <= 65535):
            allowed_hosts.append(f"{code_name}-{port}.{port_domain}")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts, www_redirect=False)
    return app


def _safe_project_dir(project_id: str) -> Path:
    # ':' rejects Windows drive-relative ids like "C:" (PROJECTS_DIR / "C:"
    # collapses back to PROJECTS_DIR itself).
    if any(c in project_id for c in "/\\:") or project_id in (".", ".."):
        raise HTTPException(status_code=400, detail="invalid project id")
    project_dir = PROJECTS_DIR / project_id
    if project_dir.is_symlink() or not project_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"unknown project: {project_id}")
    try:
        project_dir.resolve(strict=True).relative_to(PROJECTS_DIR.resolve())
    except (OSError, ValueError):
        raise HTTPException(status_code=403, detail="project path escapes project library")
    return project_dir


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _thumbnail_for(source: Path, width: int) -> Optional[Path]:
    """Downscale an image (or extract a video poster frame) to a cached JPEG."""
    suffix = source.suffix.lower()
    is_image = suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    is_video = suffix in {".mp4", ".webm", ".mov"}
    if not (is_image or is_video):
        return None
    try:
        import hashlib
        stat = source.stat()
        key = hashlib.sha1(
            f"{source}|{stat.st_mtime_ns}|{stat.st_size}|{width}".encode()
        ).hexdigest()[:20]
        cached = THUMB_CACHE_DIR / f"{key}.jpg"
        if cached.is_file():
            return cached
        THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        # Unique temp per request — concurrent misses for the same source
        # must not write (and replace from) the same temp file.
        import uuid
        tmp = THUMB_CACHE_DIR / f"{key}.{uuid.uuid4().hex[:8]}.tmp.jpg"
        if is_video:
            import subprocess
            result = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5",
                 "-i", str(source), "-frames:v", "1",
                 "-vf", f"scale={width}:-2", str(tmp)],
                capture_output=True, timeout=30,
            )
            if result.returncode != 0 or not tmp.is_file():
                return None
        else:
            from PIL import Image
            with Image.open(source) as img:
                img = img.convert("RGB")
                img.thumbnail((width, width * 3))
                img.save(tmp, "JPEG", quality=82)
        tmp.replace(cached)
        return cached
    except Exception:
        return None


app = create_app()


async def _run_generation_job(project_id: str, topic: str, options: dict) -> None:
    job = _generation_jobs[project_id]
    job["status"] = "running"

    def update(stage: str, message: str) -> None:
        job.update(stage=stage, message=message, updated_at=time.time())

    try:
        result = await asyncio.to_thread(run_generation, project_id, topic, update, **{
            "title": options.get("title"), "instructions": options.get("instructions", ""),
            "duration_seconds": options.get("duration_seconds", 60),
            "aspect_ratio": options.get("aspect_ratio", "16:9"),
            "visual_style": options.get("visual_style", "clean-professional"),
            "voice": options.get("voice", "tr"), "subtitles": options.get("subtitles", True),
            "background_music": options.get("background_music", True),
        })
        job.update(result, status="completed", stage="complete", message="MP4 üretildi ve doğrulandı", updated_at=time.time())
    except Exception as exc:
        error = str(exc)[:1200]
        try:
            from lib.checkpoint import write_checkpoint
            write_checkpoint(PROJECTS_DIR, project_id, job.get("stage", "research"), "failed", {},
                             pipeline_type="animated-explainer", style_playbook="clean-professional",
                             checkpoint_policy="guided", error=error,
                             metadata={"source": "backlot_local_generation"})
        except Exception:
            pass
        job.update(status="failed", error=error, message="Üretim başarısız oldu", updated_at=time.time())


def _require_same_origin(request: Request) -> None:
    """Reject cross-site browser writes; the app intentionally has no CORS."""
    fetch_site = request.headers.get("sec-fetch-site", "").lower()
    if fetch_site in {"cross-site", "same-site"}:
        raise HTTPException(status_code=403, detail="cross-origin request rejected")
    origin = request.headers.get("origin")
    if origin:
        parsed = urlsplit(origin)
        expected_host = request.headers.get("host", "").lower()
        if parsed.netloc.lower() != expected_host or parsed.scheme not in {"http", "https"}:
            raise HTTPException(status_code=403, detail="cross-origin request rejected")


def _list_rendered_videos() -> list[dict]:
    """List project renders without following paths from project artifacts."""
    if not PROJECTS_DIR.is_dir():
        return []
    records: list[dict] = []
    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir() or project_dir.name.startswith(("_", ".")):
            continue
        try:
            safe_dir = project_dir.resolve()
            candidates = list((project_dir / "renders").glob("*.mp4"))
            if not candidates:
                candidates = list((project_dir / "exports" / "video").glob("*.mp4"))
            project = {}
            try:
                project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
            for video in candidates:
                resolved = video.resolve()
                resolved.relative_to(safe_dir)
                if not resolved.is_file():
                    continue
                relative = resolved.relative_to(safe_dir).as_posix()
                subtitle = next((p for p in (
                    project_dir / "assets" / "subtitles.srt",
                    project_dir / "exports" / "video" / "subtitles.srt",
                ) if p.is_file() and p.resolve().is_relative_to(safe_dir)), None)
                records.append({
                    "project_id": project_dir.name,
                    "title": str(project.get("title") or project_dir.name)[:160],
                    "path": relative,
                    "video_url": f"/media/{quote(project_dir.name, safe='')}/{quote(relative, safe='/')}",
                    "subtitle_url": (
                        f"/media/{quote(project_dir.name, safe='')}/{quote(subtitle.resolve().relative_to(safe_dir).as_posix(), safe='/')}"
                        if subtitle else None
                    ),
                    "updated_at": resolved.stat().st_mtime,
                    "size_bytes": resolved.stat().st_size,
                })
        except (OSError, ValueError):
            continue
    records.sort(key=lambda item: item["updated_at"], reverse=True)
    return records
