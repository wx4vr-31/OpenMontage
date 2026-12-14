"""Generate a topic-specific SVG explainer visual with no network or dependencies."""

from __future__ import annotations

import html
import re
import time
from pathlib import Path
from typing import Any

from tools.base_tool import BaseTool, Determinism, ExecutionMode, ResourceProfile, ToolResult, ToolRuntime, ToolStability, ToolStatus, ToolTier


class LocalVectorVisual(BaseTool):
    name = "local_vector_visual"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "image_generation"
    provider = "local-vector"
    stability = ToolStability.PRODUCTION
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.DETERMINISTIC
    runtime = ToolRuntime.LOCAL
    dependencies = []
    install_instructions = "No dependencies; creates SVG files with the Python standard library."
    capabilities = ["text_to_image", "offline_generation", "vector_illustration"]
    supports = {"offline": True, "network_required": False, "editable_vector": True}
    best_for = ["free local explainer illustrations", "consistent diagrams and visual metaphors", "offline SVG assets"]
    input_schema = {"type": "object", "required": ["prompt"], "properties": {
        "prompt": {"type": "string"}, "title": {"type": "string"}, "subtitle": {"type": "string"},
        "labels": {"type": "array", "items": {"type": "string"}},
        "accent_color": {"type": "string", "default": "#65E6C2"}, "output_path": {"type": "string"},
    }}
    resource_profile = ResourceProfile(cpu_cores=1, ram_mb=32, vram_mb=0, disk_mb=5, network_required=False)
    agent_skills = ["remotion-best-practices"]
    idempotency_key_fields = ["prompt", "title", "subtitle", "labels", "accent_color"]
    side_effects = ["writes SVG file to output_path"]
    user_visible_verification = ["Open the SVG or view it inside the rendered MP4"]

    @staticmethod
    def _safe_color(value: str) -> str:
        return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value or "") else "#65E6C2"

    def get_status(self) -> ToolStatus:
        return ToolStatus.AVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        prompt = str(inputs.get("prompt", "")).strip()
        if not prompt:
            return ToolResult(success=False, error="prompt must not be empty")
        title = html.escape(str(inputs.get("title") or prompt.split(".", 1)[0])[:100])
        subtitle = html.escape(str(inputs.get("subtitle") or "BİLGİYİ HAREKETE DÖNÜŞTÜR")[:120])
        labels = [str(x)[:24] for x in (inputs.get("labels") or [])[:4]] or ["FİKİR", "SÜREÇ", "SONUÇ"]
        accent = self._safe_color(str(inputs.get("accent_color", "#65E6C2")))
        coords = [300 + i * (1320 / max(1, len(labels) - 1)) for i in range(len(labels))] if len(labels) > 1 else [960]
        nodes = []
        for x, label in zip(coords, labels):
            nodes.append(f'<g><circle cx="{x:.1f}" cy="590" r="62" fill="#102B3C" stroke="{accent}" stroke-width="4"/><circle cx="{x:.1f}" cy="590" r="12" fill="{accent}"/><text x="{x:.1f}" y="705" text-anchor="middle" class="label">{html.escape(label)}</text></g>')
        output = Path(inputs.get("output_path", "visual.svg"))
        output.parent.mkdir(parents=True, exist_ok=True)
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080" viewBox="0 0 1920 1080">
<defs><linearGradient id="bg" x2="1" y2="1"><stop stop-color="#081622"/><stop offset="1" stop-color="#132D3D"/></linearGradient><radialGradient id="glow"><stop stop-color="{accent}" stop-opacity=".26"/><stop offset="1" stop-color="{accent}" stop-opacity="0"/></radialGradient><style>text{{font-family:Arial,sans-serif}}.title{{font-size:68px;font-weight:700;fill:#F5F8FC}}.sub{{font-size:23px;letter-spacing:7px;fill:{accent}}}.label{{font-size:25px;font-weight:600;fill:#D5E5EE}}</style></defs>
<rect width="1920" height="1080" fill="url(#bg)"/><circle cx="960" cy="550" r="570" fill="url(#glow)"/><text x="160" y="180" class="sub">{subtitle}</text><text x="160" y="290" class="title">{title}</text>
<path d="{' '.join(f'M {x:.1f} 590' if i == 0 else f'L {x:.1f} 590' for i,x in enumerate(coords))}" fill="none" stroke="{accent}" stroke-opacity=".45" stroke-width="5" stroke-dasharray="10 20"/>{''.join(nodes)}<text x="160" y="960" class="sub">OPENMONTAGE · YEREL VE ÜCRETSİZ</text></svg>'''
        started = time.time()
        output.write_text(svg, encoding="utf-8")
        return ToolResult(success=True, data={"provider": self.provider, "output": str(output), "format": "svg", "width": 1920, "height": 1080, "labels": labels, "cost_usd": 0.0}, artifacts=[str(output)], cost_usd=0.0, duration_seconds=round(time.time() - started, 2))
