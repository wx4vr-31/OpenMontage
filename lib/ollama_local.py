"""Small, loopback-only client for the local Ollama model used by scripts."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any


OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_MODEL = "qwen3:1.7b-q4_K_M"
MAX_CONTEXT = 4096
MAX_OUTPUT_TOKENS = 1600
_START_LOCK = threading.Lock()


class OllamaError(RuntimeError):
    """Ollama is unavailable or returned an invalid response."""


def _request(path: str, payload: dict[str, Any] | None = None, timeout: int = 600) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{OLLAMA_URL}{path}",
        data=data,
        headers={"Accept": "application/json", **({"Content-Type": "application/json"} if data else {})},
        method="POST" if data else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OllamaError(f"Yerel Ollama servisine ulaşılamadı: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OllamaError("Ollama geçerli JSON yanıtı vermedi.") from exc
    if not isinstance(result, dict):
        raise OllamaError("Ollama beklenmeyen yanıt biçimi döndürdü.")
    return result


def model_status() -> dict[str, Any]:
    """Check the selected local model, starting Ollama when its service is stopped.

    This only starts the already-installed local daemon. It never downloads a
    model or calls a hosted inference service.
    """
    try:
        tags = _request("/api/tags", timeout=3)
    except OllamaError as exc:
        executable = shutil.which("ollama")
        if not executable:
            return {"available": False, "model": OLLAMA_MODEL, "reason": str(exc)}
        with _START_LOCK:
            try:
                tags = _request("/api/tags", timeout=1)
            except OllamaError:
                try:
                    subprocess.Popen(
                        [executable, "serve"], stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=(os.name != "nt"),
                        creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0),
                    )
                except OSError as start_error:
                    return {"available": False, "model": OLLAMA_MODEL,
                            "reason": f"Yerel Ollama servisi başlatılamadı: {start_error}"}
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        tags = _request("/api/tags", timeout=1)
                        break
                    except OllamaError:
                        time.sleep(0.2)
                else:
                    return {"available": False, "model": OLLAMA_MODEL,
                            "reason": "Yerel Ollama servisi 10 saniye içinde hazır olmadı."}
    names = {item.get("name") for item in tags.get("models", []) if isinstance(item, dict)}
    return {
        "available": OLLAMA_MODEL in names,
        "model": OLLAMA_MODEL,
        "reason": None if OLLAMA_MODEL in names else "Seçilen model henüz yerelde bulunamadı.",
    }


def generate_explainer_script(
    *,
    topic: str,
    duration_seconds: int = 60,
    audience: str = "genel izleyici",
    tone: str = "açık ve merak uyandırıcı",
    key_points: list[str] | None = None,
    research_brief: dict[str, Any] | None = None,
    instructions: str = "",
) -> dict[str, Any]:
    """Generate a schema-shaped Turkish script with a short, bounded context."""
    facts = research_brief or {}
    facts_json = json.dumps(facts, ensure_ascii=False)
    if len(facts_json) > 10_000:
        raise ValueError("research_brief must be 10 KB or smaller for this local model")
    prompt_data = {
        "topic": topic,
        "duration_seconds": max(15, min(int(duration_seconds), 180)),
        "audience": audience[:120],
        "tone": tone[:120],
        "instructions": str(instructions or "").strip()[:1500],
        "key_points": (key_points or [])[:8],
        "research_brief": facts,
    }
    section_limit = max(2, min(8, math.ceil(prompt_data["duration_seconds"] / 10)))
    # Short CPU-generated scripts still need enough room to close every JSON
    # string/object. A 420-token ceiling proved too tight for Qwen's occasional
    # verbose Turkish labels and visuals.
    output_limit = min(MAX_OUTPUT_TOKENS, max(700, prompt_data["duration_seconds"] * 10))
    system = (
        "Sen OpenMontage animated-explainer için Türkçe senaryo yazarsın. "
        "Sadece geçerli JSON üret; markdown yazma. JSON biçimi: "
        "{title:string,sections:[{label:string,text:string,visual:string}]}. "
        f"En fazla {section_limit} bölüm kullan. Her bölüm en fazla iki kısa cümle ve 25 Türkçe kelime olsun. "
        "JSON'u eksiksiz kapat; açıklama veya ek alan üretme. "
        "Seslendirilecek metin Türkçe olsun. Her olgusal iddiayı yalnızca "
        "verilen research_brief içindeki kaynaklara dayandır; kaynak yoksa istatistik veya "
        "güncel iddia uydurma, genel ve temkinli anlat. İlk bölüm merak uyandırsın, "
        "son bölüm ana fikri netleştirsin. Kaynaklarda bulunmayan duyusal ayrıntı, neden-sonuç "
        "veya davranış uydurma; yalnızca araştırma notlarının desteklediği olguları anlat. "
        "Kullanıcı yönergeleri: " + (prompt_data["instructions"] or "Ek yönerge yok.") + " " +
        "visual alanını kısa bir hareketli sahne yönergesi yap."
    )
    payload = {
            "model": OLLAMA_MODEL,
            "stream": False,
            "think": False,
            "format": "json",
            "keep_alive": 0,
            "options": {
                "temperature": 0.35,
                "num_ctx": MAX_CONTEXT,
                "num_predict": output_limit,
                "num_thread": 2,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(prompt_data, ensure_ascii=False)},
            ],
        }
    result = _request("/api/chat", payload)
    message = result.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise OllamaError("Model boş senaryo yanıtı verdi.")
    try:
        draft = _decode_script_json(content)
    except OllamaError:
        # One concise corrective retry keeps Qwen as the script writer while
        # handling stochastic malformed JSON without turning a failed run into
        # a success or switching to a hosted provider.
        retry_payload = {**payload, "options": {**payload["options"], "temperature": 0.1,
                                                  "num_predict": MAX_OUTPUT_TOKENS},
                         "messages": [
                             {"role": "system", "content": system +
                              " Yanıtı yalnızca eksiksiz bir JSON nesnesi olarak ver; tüm anahtar ve metin değerlerini çift tırnakla kapat."},
                             payload["messages"][1],
                         ]}
        result = _request("/api/chat", retry_payload)
        message = result.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaError("Model düzeltme denemesinde boş senaryo yanıtı verdi.")
        draft = _decode_script_json(content)
    if not isinstance(draft, dict):
        raise OllamaError("Model senaryoyu JSON nesnesi olarak üretmedi.")
    draft_sections = draft.get("sections") or draft.get("scenes") or draft.get("chapters")
    if isinstance(draft_sections, list):
        normalized = []
        for index, section in enumerate(draft_sections):
            if isinstance(section, str):
                section = {"text": section}
            if not isinstance(section, dict):
                continue
            text = next((section.get(key) for key in ("text", "narration", "voiceover", "script", "dialogue")
                         if isinstance(section.get(key), str) and section[key].strip()), None)
            if not text:
                continue
            visual = next((section.get(key) for key in ("visual", "visual_prompt", "visual_direction", "image_prompt")
                           if isinstance(section.get(key), str) and section[key].strip()), None)
            normalized.append({
                "label": next((section.get(key) for key in ("label", "title", "heading")
                               if isinstance(section.get(key), str)), f"Bölüm {index + 1}"),
                "text": text,
                "visual": visual or f"{prompt_data['topic']} konusunu temsil eden sade, hareketli bilgi grafiği",
            })
        draft_sections = normalized
    if (
        not isinstance(draft.get("title"), str)
        or not isinstance(draft_sections, list)
        or not draft_sections
        or any(
            not isinstance(section, dict)
            or not isinstance(section.get("text"), str)
            or not section["text"].strip()
            or not isinstance(section.get("visual"), str)
            for section in draft_sections
        )
    ):
        raise OllamaError("Modelin senaryo taslağı beklenen kısa JSON biçimine uymadı.")

    # Keep the model output compact for CPU-only machines, then materialize it
    # into the full explainer artifact contract consumed by downstream stages.
    count = len(draft_sections)
    duration = prompt_data["duration_seconds"]
    sections = []
    for index, item in enumerate(draft_sections):
        start = round(duration * index / count, 2)
        end = round(duration * (index + 1) / count, 2)
        label = str(item.get("label") or f"Bölüm {index + 1}")[:80]
        text = item["text"].strip()
        sections.append({
            "id": f"s{index + 1}",
            "label": label,
            "text": text,
            "start_seconds": start,
            "end_seconds": end,
            "speaker_directions": "Merak uyandıran, anlaşılır ve doğal Türkçe anlatım.",
            "delivery_cues": {
                "pace": "conversational",
                "energy": "curious" if index == 0 else "warm",
                "emphasis_words": [],
                "delivery_note": "Cümleleri net söyle; bölüm sonunda kısa bir nefes arası bırak.",
                "provider_text": text,
            },
            "enhancement_cues": [{
                "type": "animation",
                "description": item["visual"].strip()[:500],
                "timestamp_seconds": start,
            }],
            "pronunciation_guides": [],
        })
        data_points = facts.get("data_points", []) if isinstance(facts, dict) else []
        sources = facts.get("sources", []) if isinstance(facts, dict) else []
        source_url = next(
            (point.get("source_url") for point in data_points
             if isinstance(point, dict) and isinstance(point.get("source_url"), str)),
            None,
        )
        if source_url is None:
            source_url = next(
                (source.get("url") for source in sources
                 if isinstance(source, dict) and isinstance(source.get("url"), str)),
                None,
            )
        if source_url:
            sections[-1]["source_ref"] = source_url
    script = {
        "version": "1.0",
        "title": draft["title"].strip()[:160] or topic,
        "total_duration_seconds": duration,
        "voice_performance": {
            "performance_intent": "Konuyu merak uyandıran, açık ve doğal Türkçe ile anlat.",
            "pacing_profile": "conversational",
            "energy_curve": "Başlangıçta meraklı, açıklamada dengeli, finalde sıcak ve net.",
            "pause_policy": "Ana fikirlerden sonra kısa duraklama kullan.",
            "sample_section_id": sections[0]["id"],
            "provider_notes": {"provider": "Yerel Ollama Qwen3 1.7B"},
        },
        "sections": sections,
        "metadata": {
            "model": OLLAMA_MODEL,
            "research_grounded": bool(facts),
        },
    }
    return script


def _decode_script_json(content: str) -> dict[str, Any]:
    """Accept a JSON object even when the local model adds a wrapper/preamble."""
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        draft = json.loads(cleaned)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        draft = None
        for offset, character in enumerate(cleaned):
            if character != "{":
                continue
            try:
                candidate, _ = decoder.raw_decode(cleaned[offset:])
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict) and any(key in candidate for key in ("sections", "scenes", "chapters")):
                draft = candidate
                break
        if draft is None:
            raise OllamaError("Model JSON biçiminde senaryo üretemedi.")
    if not isinstance(draft, dict):
        raise OllamaError("Model senaryoyu JSON nesnesi olarak üretmedi.")
    return draft
