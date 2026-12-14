"""Create a short, royalty-free ambient music bed from local FFmpeg oscillators."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from tools.base_tool import BaseTool, Determinism, ExecutionMode, ResourceProfile, ToolResult, ToolRuntime, ToolStability, ToolTier


class LocalMusicBed(BaseTool):
    name = "local_music_bed"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "music_generation"
    provider = "ffmpeg-synth"
    stability = ToolStability.PRODUCTION
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.DETERMINISTIC
    runtime = ToolRuntime.LOCAL
    dependencies = ["cmd:ffmpeg"]
    agent_skills = ["ffmpeg"]
    supports = {"offline": True, "network_required": False, "royalty_free": True}
    capabilities = ["offline_generation", "ambient_background_music"]
    best_for = ["zero-cost offline ambient beds for explainers"]
    input_schema = {"type": "object", "required": ["duration_seconds", "output_path"], "properties": {
        "duration_seconds": {"type": "number", "minimum": 1}, "output_path": {"type": "string"}}}
    resource_profile = ResourceProfile(cpu_cores=1, ram_mb=64, vram_mb=0, disk_mb=8, network_required=False)
    side_effects = ["writes a locally synthesized WAV music bed"]
    user_visible_verification = ["Confirm the music WAV exists and can be decoded by ffprobe"]

    def get_status(self):
        from tools.base_tool import ToolStatus
        return ToolStatus.AVAILABLE if shutil.which("ffmpeg") else ToolStatus.UNAVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        duration = max(1.0, min(float(inputs.get("duration_seconds", 1)), 600.0))
        output = Path(inputs["output_path"])
        output.parent.mkdir(parents=True, exist_ok=True)
        # A quiet, slow C-major pad, with gentle fades. This is original audio
        # synthesized locally; it makes no claim to be a recorded performance.
        cmd = ["ffmpeg", "-y"]
        for freq in (130.81, 164.81, 196.00, 261.63):
            cmd += ["-f", "lavfi", "-t", str(duration), "-i", f"sine=frequency={freq}:sample_rate=44100"]
        filters = [f"[{i}:a]volume={0.075 if i < 3 else 0.035},lowpass=f=900,afade=t=in:st=0:d=1,afade=t=out:st={max(0, duration-1):.3f}:d=1[a{i}]" for i in range(4)]
        filters.append("[a0][a1][a2][a3]amix=inputs=4:duration=longest:normalize=0,alimiter=limit=0.8[out]")
        cmd += ["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(output)]
        try:
            self.run_command(cmd)
        except Exception as exc:
            return ToolResult(success=False, error=f"Yerel müzik yatağı üretilemedi: {exc}")
        if not output.is_file() or output.stat().st_size < 1000:
            return ToolResult(success=False, error="FFmpeg müzik WAV dosyasını oluşturmadı.")
        return ToolResult(success=True, data={"provider": self.provider, "output": str(output), "duration_seconds": duration, "license": "original locally synthesized", "cost_usd": 0.0}, artifacts=[str(output)], cost_usd=0.0)
