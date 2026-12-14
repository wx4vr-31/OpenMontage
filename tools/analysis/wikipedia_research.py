"""Free Wikipedia search adapter for local animated-explainer research."""

from __future__ import annotations

from typing import Any

from tools.base_tool import BaseTool, Determinism, ExecutionMode, ResourceProfile, ToolResult, ToolRuntime, ToolStability, ToolTier
from backlot.generation import research_topic


class WikipediaResearch(BaseTool):
    name = "wikipedia_research"
    version = "0.1.0"
    tier = ToolTier.CORE
    capability = "web_search"
    provider = "wikipedia"
    stability = ToolStability.PRODUCTION
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API
    dependencies = ["network:https://en.wikipedia.org"]
    install_instructions = "No API key or payment; requires internet access to Wikipedia's public API."
    capabilities = ["free_research", "source_linked_results"]
    best_for = ["free source discovery for offline-scripted explainers"]
    input_schema = {"type": "object", "required": ["topic"], "properties": {"topic": {"type": "string"}}}
    resource_profile = ResourceProfile(cpu_cores=1, ram_mb=32, vram_mb=0, disk_mb=1, network_required=True)
    agent_skills: list[str] = []

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        try:
            result = research_topic(str(inputs.get("topic", "")).strip())
        except Exception as exc:
            return ToolResult(success=False, error=str(exc), cost_usd=0.0)
        return ToolResult(success=True, data={"research_brief": result, "paid_services": False}, cost_usd=0.0)
