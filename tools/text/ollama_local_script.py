"""Turkish animated-explainer script drafts from the local Ollama model."""

from __future__ import annotations

from typing import Any

from lib.ollama_local import OLLAMA_MODEL, OllamaError, generate_explainer_script
from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolTier,
)


class OllamaLocalScript(BaseTool):
    name = "ollama_local_script"
    version = "1.0.0"
    tier = ToolTier.CORE
    capability = "text_generation"
    provider = "ollama-local"
    stability = ToolStability.PRODUCTION
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.LOCAL
    dependencies = ["cmd:ollama"]
    install_instructions = "Install Ollama and pull qwen3:1.7b-q4_K_M."
    agent_skills: list[str] = []
    capabilities = ["turkish_script", "json_script_artifact"]
    best_for = ["free, local Turkish explainer script drafts"]
    not_good_for = ["fact checking without a research_brief", "long-context generation"]
    resource_profile = ResourceProfile(
        cpu_cores=2, ram_mb=4096, vram_mb=0, disk_mb=1500, network_required=False,
    )
    input_schema = {
        "type": "object",
        "required": ["topic"],
        "properties": {
            "topic": {"type": "string", "minLength": 3, "maxLength": 400},
            "duration_seconds": {"type": "integer", "minimum": 15, "maximum": 180, "default": 60},
            "audience": {"type": "string", "maxLength": 120, "default": "genel izleyici"},
            "tone": {"type": "string", "maxLength": 120, "default": "açık ve merak uyandırıcı"},
            "key_points": {"type": "array", "items": {"type": "string", "maxLength": 240}, "maxItems": 8},
            "research_brief": {"type": "object"},
            "instructions": {"type": "string", "maxLength": 1500},
        },
    }
    output_schema = {"type": "object", "properties": {"script": {"type": "object"}}}
    user_visible_verification = ["The generated script is returned in Turkish as a JSON artifact."]

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        topic = str(inputs.get("topic", "")).strip()
        if len(topic) < 3 or len(topic) > 400:
            return ToolResult(success=False, error="topic must be 3-400 characters", model=OLLAMA_MODEL)
        try:
            script = generate_explainer_script(
                topic=topic,
                duration_seconds=inputs.get("duration_seconds", 60),
                audience=inputs.get("audience", "genel izleyici"),
                tone=inputs.get("tone", "açık ve merak uyandırıcı"),
                key_points=inputs.get("key_points"),
                research_brief=inputs.get("research_brief"),
                instructions=inputs.get("instructions", ""),
            )
        except (OllamaError, TypeError, ValueError) as exc:
            return ToolResult(success=False, error=str(exc), model=OLLAMA_MODEL)
        return ToolResult(
            success=True,
            data={"script": script, "model": OLLAMA_MODEL, "paid_services": False},
            model=OLLAMA_MODEL,
            cost_usd=0.0,
        )
