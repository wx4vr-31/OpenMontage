from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from backlot import server as server_mod


def _client(monkeypatch, tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir()

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(projects.resolve()))
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    return projects, TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750")


def test_create_page_and_mobile_assets_are_served(monkeypatch, tmp_path):
    _, client = _client(monkeypatch, tmp_path)
    with client:
        page = client.get("/create")
        assert page.status_code == 200
        assert 'lang="tr"' in page.text
        assert 'id="topic-form"' in page.text
        assert "Video Oluştur" in page.text
        assert client.get("/ui/create.css").status_code == 200
        assert client.get("/ui/create.js").status_code == 200
        assert all(f'data-stage="{stage}"' in page.text for stage in (
            "research", "proposal", "script", "scene_plan", "assets", "edit", "compose"
        ))


def test_video_history_returns_only_project_relative_media(monkeypatch, tmp_path):
    projects, client = _client(monkeypatch, tmp_path)
    project = projects / "topic-video"
    (project / "renders").mkdir(parents=True)
    (project / "assets").mkdir()
    (project / "project.json").write_text(
        json.dumps({"title": "Yerel örnek"}), encoding="utf-8"
    )
    (project / "renders" / "final.mp4").write_bytes(b"test-video")
    (project / "assets" / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nMerhaba\n")

    with client:
        response = client.get("/api/videos")
        assert response.status_code == 200
        [item] = response.json()
        assert item["title"] == "Yerel örnek"
        assert item["video_url"] == "/media/topic-video/renders/final.mp4"
        assert item["subtitle_url"] == "/media/topic-video/assets/subtitles.srt"
        assert client.get(item["video_url"]).content == b"test-video"


def test_generation_api_rejects_cross_site_and_reports_missing_local_model(monkeypatch, tmp_path):
    _, client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(server_mod, "model_status", lambda: {
        "available": False, "model": "qwen3:1.7b-q4_K_M", "reason": "local model missing"
    })
    with client:
        blocked = client.post(
            "/api/generations",
            json={"topic": "Arılar çiçekleri nasıl bulur?"},
            headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert blocked.status_code == 403

        accepted_origin = client.post(
            "/api/generations",
            json={"topic": "Arılar çiçekleri nasıl bulur?"},
            headers={"Origin": "http://127.0.0.1:4750", "Sec-Fetch-Site": "same-origin"},
        )
        assert accepted_origin.status_code == 503
        assert accepted_origin.json()["detail"]["code"] == "local_pipeline_unavailable"


def test_generation_topic_is_length_limited(monkeypatch, tmp_path):
    _, client = _client(monkeypatch, tmp_path)
    with client:
        response = client.post("/api/generations", json={"topic": "x" * 401})
        assert response.status_code == 422


def test_generation_capability_reports_local_path_and_ui_ready_copy(monkeypatch, tmp_path):
    _, client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(server_mod.shutil, "which", lambda name: f"/mock/bin/{name}")
    monkeypatch.setattr(server_mod, "model_status", lambda: {
        "available": True, "model": "qwen3:1.7b-q4_K_M", "reason": None
    })
    with client:
        capability = client.get("/api/generation-capability")
        assert capability.status_code == 200
        body = capability.json()
        assert body["available"] is True
        assert body["paid_services"] is False
        assert body["local_tools"] == {"ffmpeg": True, "ffprobe": True, "espeak_ng": True}
        js = client.get("/ui/create.js").text
        assert "Hazır: ${capability.script_model}" in js
        assert 'if (capability.available)' in js


def test_generation_endpoint_keeps_cpu_jobs_serial(monkeypatch, tmp_path):
    _, client = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(server_mod, "model_status", lambda: {
        "available": True, "model": "qwen3:1.7b-q4_K_M", "reason": None
    })
    server_mod._generation_jobs.clear()
    server_mod._generation_jobs["already-running"] = {"status": "running"}
    try:
        with client:
            response = client.post("/api/generations", json={"topic": "Su döngüsü"})
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "generation_in_progress"
    finally:
        server_mod._generation_jobs.clear()


def test_codespaces_forwarded_host_is_exact_and_same_origin_posts_stay_protected(monkeypatch, tmp_path):
    projects = tmp_path / "projects"
    projects.mkdir()

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    monkeypatch.setattr(server_mod, "model_status", lambda: {
        "available": False, "model": "qwen3:1.7b-q4_K_M", "reason": "local model missing"
    })
    monkeypatch.setenv("CODESPACES", "true")
    monkeypatch.setenv("CODESPACE_NAME", "test-space")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    monkeypatch.setenv("BACKLOT_PORT", "4750")
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        allowed = client.get("/api/health", headers={"Host": "test-space-4750.app.github.dev"})
        blocked = client.get("/api/health", headers={"Host": "other-4750.app.github.dev"})
        same_origin = client.post("/api/generations", json={"topic": "Su döngüsü"}, headers={
            "Host": "test-space-4750.app.github.dev",
            "Origin": "https://test-space-4750.app.github.dev",
            "Sec-Fetch-Site": "same-origin",
        })
    assert allowed.status_code == 200
    assert blocked.status_code == 400
    assert same_origin.status_code == 503
    assert same_origin.json()["detail"]["code"] == "local_pipeline_unavailable"
