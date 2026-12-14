"""Offline Turkish speech synthesis using the system espeak-ng executable."""

from __future__ import annotations

import re
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

from tools.base_tool import (
    BaseTool, Determinism, ExecutionMode, ResourceProfile, RetryPolicy,
    ToolResult, ToolRuntime, ToolStability, ToolStatus, ToolTier,
)


class EspeakNgTTS(BaseTool):
    name = "espeak_ng_tts"
    version = "0.1.0"
    tier = ToolTier.VOICE
    capability = "tts"
    provider = "espeak-ng"
    stability = ToolStability.PRODUCTION
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.DETERMINISTIC
    runtime = ToolRuntime.LOCAL
    dependencies = ["cmd:espeak-ng"]
    install_instructions = "Install espeak-ng with your operating system package manager. Turkish voice support is checked at runtime."
    capabilities = ["text_to_speech", "offline_generation", "word_timestamps"]
    supports = {"offline": True, "multilingual": True, "language_codes": ["tr"], "timestamps": "estimated"}
    best_for = ["offline Turkish narration", "zero-cost explainer voiceover", "private local-only production"]
    not_good_for = ["expressive studio narration", "exact word-level forced alignment"]
    input_schema = {
        "type": "object", "required": ["text"], "properties": {
            "text": {"type": "string"}, "voice": {"type": "string", "default": "tr"},
            "language_code": {"type": "string", "default": "tr-TR"},
            "speed_wpm": {"type": "integer", "default": 150, "minimum": 80, "maximum": 300},
            "pitch": {"type": "integer", "default": 50, "minimum": 0, "maximum": 99},
            "amplitude": {"type": "integer", "default": 170, "minimum": 0, "maximum": 200},
            "output_path": {"type": "string"},
        },
    }
    resource_profile = ResourceProfile(cpu_cores=1, ram_mb=128, vram_mb=0, disk_mb=25, network_required=False)
    retry_policy = RetryPolicy(max_retries=0, retryable_errors=[])
    idempotency_key_fields = ["text", "voice", "speed_wpm", "pitch", "amplitude"]
    side_effects = ["writes a WAV file to output_path"]
    user_visible_verification = ["Check the WAV duration and listen for Turkish intelligibility"]

    def get_status(self) -> ToolStatus:
        executable = shutil.which("espeak-ng")
        if not executable:
            return ToolStatus.UNAVAILABLE
        try:
            result = subprocess.run([executable, "--voices=tr"], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=5)
            return ToolStatus.AVAILABLE if result.returncode == 0 and "tr" in result.stdout else ToolStatus.UNAVAILABLE
        except (OSError, subprocess.TimeoutExpired):
            return ToolStatus.UNAVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        text = str(inputs.get("text", "")).strip()
        if not text:
            return ToolResult(success=False, error="text must not be empty")
        if self.get_status() != ToolStatus.AVAILABLE:
            return ToolResult(success=False, error="espeak-ng with a Turkish voice is unavailable")
        output = Path(inputs.get("output_path", "narration.wav"))
        output.parent.mkdir(parents=True, exist_ok=True)
        voice = str(inputs.get("voice") or "tr")
        speed = int(inputs.get("speed_wpm", 150))
        pitch = int(inputs.get("pitch", 50))
        amplitude = int(inputs.get("amplitude", 170))
        started = time.time()
        try:
            proc = subprocess.run(
                [shutil.which("espeak-ng") or "espeak-ng", "-v", voice, "-s", str(speed),
                 "-p", str(pitch), "-a", str(amplitude), "-w", str(output)],
                input=text, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            )
            if proc.returncode != 0:
                return ToolResult(success=False, error=f"espeak-ng failed: {proc.stderr.strip()}")
            if not output.is_file() or output.stat().st_size < 44:
                return ToolResult(success=False, error="espeak-ng produced no usable WAV file")
            with wave.open(str(output), "rb") as wav:
                duration = wav.getnframes() / float(wav.getframerate())
        except (OSError, subprocess.TimeoutExpired, wave.Error) as exc:
            return ToolResult(success=False, error=f"Local Turkish TTS failed: {exc}")

        words = re.findall(r"\S+", text)
        # espeak-ng does not expose word times; these syllable-weighted
        # estimates keep phrase subtitles close to speech without claiming forced alignment.
        vowels = re.compile(r"[aeıioöuüAEIİOÖUÜ]")
        weights = []
        for word in words:
            syllables = max(1, len(vowels.findall(word)))
            pause = 0.20 if word.endswith((".", "!", "?", ":", ";")) else 0.06 if word.endswith(",") else 0
            weights.append(syllables + pause * speed / 2.5)
        total = sum(weights) or 1.0
        cursor = 0.0
        timed_words = []
        for word, weight in zip(words, weights):
            span = duration * weight / total
            timed_words.append({"word": word, "start": round(cursor, 3), "end": round(min(duration, cursor + span), 3)})
            cursor += span
        return ToolResult(success=True, data={
            "provider": self.provider, "selected_tool": self.name, "voice": voice,
            "language": "tr-TR", "output": str(output), "format": "wav",
            "duration_seconds": round(duration, 3), "audio_duration_seconds": round(duration, 3),
            "word_timestamps": timed_words, "timestamp_accuracy": "syllable-weighted estimate", "cost_usd": 0.0,
        }, artifacts=[str(output)], cost_usd=0.0, duration_seconds=round(time.time() - started, 2))
