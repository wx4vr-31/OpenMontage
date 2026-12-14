"""One real mobile-browser creation run through Backlot's topic form.

Run deliberately with OPENMONTAGE_E2E=1 and OPENMONTAGE_ALLOW_NETWORK=1. It
uses the installed local Qwen model, free Wikipedia search, and FFmpeg only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from backlot.state import PROJECTS_DIR
from lib.ollama_local import model_status


@pytest.mark.live_api
@pytest.mark.skipif(os.getenv("OPENMONTAGE_E2E") != "1", reason="requires one deliberate real generation")
def test_phone_sized_panel_creates_playable_video_downloads_and_history(tmp_path):
    assert model_status()["available"], "installed Qwen3 local service/model must be available"
    assert all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "espeak-ng"))
    port = 4898
    env = dict(os.environ)
    env["BACKLOT_PORT"] = str(port)
    server = subprocess.Popen(
        [sys.executable, "-m", "backlot", "serve", "--port", str(port)],
        cwd=PROJECTS_DIR.parent, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{base_url}/api/health", timeout=1) as response:
                    assert response.status == 200
                break
            except Exception:
                if server.poll() is not None:
                    raise AssertionError("Backlot server exited before becoming healthy")
                time.sleep(0.2)
        else:
            raise AssertionError("Backlot server did not become healthy")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 390, "height": 844}, device_scale_factor=3,
                is_mobile=True, has_touch=True,
                user_agent="Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
            )
            page = context.new_page()
            try:
                page.goto(f"{base_url}/create", wait_until="networkidle", timeout=30_000)
                assert page.locator("#runtime-note").inner_text().startswith("Hazır:")
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                page.locator("#topic").fill("Arılar çiçekleri nasıl bulur?")
                page.get_by_role("button", name="Video Oluştur").click()
                page.wait_for_function(
                    "!document.querySelector('#create-button').disabled",
                    timeout=900_000,
                )
                final_message = page.locator("#form-message").inner_text()
                assert final_message.startswith("Video hazır:"), final_message
                assert page.locator("#stage-list li.is-done").count() == 7
                video = page.locator("#video-player")
                assert video.is_visible()
                metadata = video.evaluate("""video => new Promise(resolve => {
                    if (video.readyState >= 2) return resolve({readyState: video.readyState, duration: video.duration});
                    const timer = setTimeout(() => resolve({error: 'media load timed out', readyState: video.readyState}), 30000);
                    video.addEventListener('canplay', () => { clearTimeout(timer); resolve({readyState: video.readyState, duration: video.duration}); }, {once: true});
                    video.addEventListener('error', () => { clearTimeout(timer); resolve({error: video.error?.message || 'video decode error'}); }, {once: true});
                })""")
                assert metadata.get("readyState", 0) >= 2 and metadata.get("duration", 0) > 0, metadata

                video_url = page.locator("#mp4-download").get_attribute("href")
                project_id = video_url.split("/media/", 1)[1].split("/", 1)[0]
                with page.expect_download(timeout=30_000) as download_info:
                    page.locator("#mp4-download").click()
                mp4 = download_info.value
                mp4_path = tmp_path / "panel-video.mp4"
                mp4.save_as(mp4_path)
                assert mp4_path.stat().st_size > 1000

                with page.expect_download(timeout=30_000) as subtitle_info:
                    page.locator("#srt-download").click()
                subtitle = subtitle_info.value
                srt_path = tmp_path / "panel-subtitles.srt"
                subtitle.save_as(srt_path)
                assert "-->" in srt_path.read_text(encoding="utf-8")

                cards = page.locator("#history-grid .history-card")
                assert cards.count() >= 1
                assert cards.first.get_attribute("data-project-id") == project_id
                cards.first.click()
                assert page.locator("#video-player").get_attribute("src").endswith("/renders/final.mp4")
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")

                videos = page.request.get(f"{base_url}/api/videos").json()
                assert any(item["project_id"] == project_id and item["subtitle_url"] for item in videos)
            finally:
                context.close()
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
