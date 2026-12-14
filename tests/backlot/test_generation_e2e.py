"""Opt-in, real Backlot -> local model -> assets -> FFmpeg MP4 test.

Run with OPENMONTAGE_E2E=1 after installing the local model and starting Ollama.
This intentionally uses the real Wikipedia, Ollama, espeak-ng, and FFmpeg paths.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from backlot import server
from lib.checkpoint import get_completed_stages
from lib.ollama_local import model_status


@pytest.mark.live_api
@pytest.mark.skipif(os.getenv("OPENMONTAGE_E2E") != "1", reason="set OPENMONTAGE_E2E=1 for a real, networked local-model run")
def test_backlot_generation_creates_and_validates_real_mp4():
    status = model_status()
    assert status["available"], status.get("reason")
    assert shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("espeak-ng")
    with TestClient(server.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.post("/api/generations", json={"topic": "Su döngüsü ve yağmur nasıl oluşur?"})
        assert response.status_code == 202, response.text
        job = response.json()
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            current_response = client.get(f"/api/generations/{job['job_id']}")
            assert current_response.status_code == 200
            job = current_response.json()
            if job["status"] in {"completed", "failed"}:
                break
            time.sleep(1)

    assert job["status"] == "completed", job.get("error") or job
    completed = get_completed_stages(server.PROJECTS_DIR, job["project_id"], "animated-explainer")
    assert completed == ["research", "proposal", "script", "scene_plan", "assets", "edit", "compose"]
    output = server.PROJECTS_DIR / job["project_id"] / "renders" / "final.mp4"
    assert output.is_file() and output.stat().st_size > 1000
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
         "-of", "json", str(output)], capture_output=True, text=True, check=True,
    )
    assert {stream["codec_type"] for stream in __import__("json").loads(probe.stdout)["streams"]} == {"video", "audio"}
    assert job["video_url"].endswith("/renders/final.mp4")
