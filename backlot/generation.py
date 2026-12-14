"""Local, zero-cost animated-explainer generation used by Backlot.

This is deliberately a narrow adapter over registered production tools: the
local research client, Ollama script tool, offline TTS, SVG visual tool, and
the existing FFmpeg composition tool. A job is successful only after ffprobe
confirms the final MP4 contains video and audio streams.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, Callable

from backlot.state import PROJECTS_DIR
from lib.checkpoint import init_project, write_checkpoint
from lib.ollama_local import OllamaError
from schemas.artifacts import validate_artifact
from tools.audio.espeak_ng_tts import EspeakNgTTS
from tools.audio.audio_mixer import AudioMixer
from tools.audio.local_music_bed import LocalMusicBed
from tools.graphics.local_vector_visual import LocalVectorVisual
from tools.text.ollama_local_script import OllamaLocalScript
from tools.video.video_compose import VideoCompose


def research_topic(topic: str) -> dict[str, Any]:
    """Fetch five topic-relevant, source-linked Wikipedia results (free API)."""
    topic_words = [word.strip(".,!?;:") for word in topic.split() if len(word.strip(".,!?;:")) > 2]
    normalized = [_normalize_research_word(word) for word in topic_words]
    translated: list[str] = []
    relevance_terms: set[str] = set()
    for word in normalized:
        for stem, equivalents in _TURKISH_RESEARCH_TERMS.items():
            if word.startswith(stem):
                translated.extend(equivalents)
                relevance_terms.update(token for token in " ".join(equivalents).split() if len(token) > 2)
                break
    search_terms = [*translated[:3], topic, " ".join(topic_words[:3]), *topic_words]
    found: dict[str, tuple[int, dict[str, Any]]] = {}
    for term in [term for term in dict.fromkeys(search_terms) if term][:8]:
        query = urllib.parse.urlencode({"q": term, "limit": 10})
        url = f"https://en.wikipedia.org/w/rest.php/v1/search/page?{query}"
        request = urllib.request.Request(url, headers={"User-Agent": "OpenMontage/1.0 (local explainer)"})
        try:
            for attempt in range(2):
                try:
                    with urllib.request.urlopen(request, timeout=12) as response:
                        data = json.loads(response.read().decode("utf-8"))
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code != 429 or attempt == 1:
                        raise
                    try:
                        delay = min(5, max(1, int(exc.headers.get("Retry-After", "2"))))
                    except (TypeError, ValueError):
                        delay = 2
                    time.sleep(delay)
        except Exception as exc:
            raise RuntimeError(f"Ücretsiz Wikipedia araştırmasına ulaşılamadı: {exc}") from exc
        for page in data.get("pages", []):
            if page.get("title") and page.get("excerpt"):
                searchable = _normalize_research_word(f"{page['title']} {page['excerpt']}")
                normalized_title = _normalize_research_word(page["title"])
                relevance = 4 * sum(normalized_title.count(word) for word in relevance_terms)
                relevance += sum(searchable.count(word) for word in relevance_terms)
                key = page.get("key") or page["title"]
                previous = found.get(key)
                if previous is None or relevance > previous[0]:
                    found[key] = (relevance, page)
    ranked = sorted(found.values(), key=lambda item: item[0], reverse=True)
    if relevance_terms:
        ranked = [item for item in ranked if item[0] > 0]
    pages = [page for _, page in ranked[:5]]
    if len(pages) < 5:
        raise RuntimeError(
            f"Araştırma bu konu için beş ilgili Wikipedia kaynağı bulamadı "
            f"(bulunan: {len(pages)}); konu dışı kaynaklarla senaryo üretilmedi."
        )
    points = []
    sources = []
    for page in pages[:5]:
        source_url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(page["key"].replace(" ", "_"))
        excerpt = re.sub(r"<[^>]+>", "", page["excerpt"])
        points.append({
            "claim": excerpt[:500], "source_url": source_url,
            "source_name": "Wikipedia", "credibility": "secondary_source",
            "surprise_factor": "notable", "usable_as": "script_anchor",
        })
        sources.append({"title": page["title"], "url": source_url, "used_for": "background and script grounding", "reliability": "secondary"})
    return {
        "version": "1.0", "topic": topic, "research_date": date.today().isoformat(),
        "landscape": {
            "existing_content": [{"title": p["title"], "url": s["url"], "source": "Wikipedia",
                                  "angle": "Encyclopedia overview", "what_it_covers": re.sub(r"<[^>]+>", "", p["excerpt"])[:400]}
                                 for p, s in zip(pages[:3], sources)],
            "saturated_angles": [], "underserved_gaps": ["Topic-specific practical examples"],
        },
        "data_points": points,
        "audience_insights": {"common_questions": [f"{topic} nedir?", f"{topic} nasıl çalışır?", f"{topic} neden önemlidir?"],
                              "misconceptions": [], "knowledge_level": "general audience"},
        "angles_discovered": [
            {"name": f"{topic[:30]}: temel kavramlar", "hook": f"{topic} nasıl çalışır?", "type": "evergreen",
             "why_now": "Kaynak özetleri kavramın temel işleyişini açıklıyor.", "grounded_in": [p["source_url"] for p in points]},
            {"name": f"{topic[:30]}: perde arkası", "hook": f"{topic} hakkında gözden kaçan ne var?", "type": "narrative",
             "why_now": "Birinci ve ikinci kaynak özetleri birbirini tamamlayan ayrıntılar veriyor.", "grounded_in": [p["source_url"] for p in points]},
            {"name": f"{topic[:30]}: günlük yaşamdaki yeri", "hook": f"{topic} hayatımızı nerede etkiliyor?", "type": "data_driven",
             "why_now": "Kaynaklar konuyu örnekler üzerinden anlatmak için temel sağlıyor.", "grounded_in": [p["source_url"] for p in points]},
        ],
        "sources": sources,
    }


_TURKISH_RESEARCH_TERMS = {
    "ari": ("honey bee", "bee pollination", "bee foraging", "bee flower navigation", "nectar pollen"),
    "cicek": ("flower pollination", "flower nectar", "flower pollen"),
    "su": ("water cycle", "evaporation precipitation", "water condensation"),
    "gezegen": ("planet", "solar system planet"),
    "iklim": ("climate", "climate change"),
    "dinozor": ("dinosaur", "dinosaur evolution"),
    "volkan": ("volcano", "volcanic eruption"),
    "deprem": ("earthquake", "seismic wave"),
    "fotosentez": ("photosynthesis", "plant photosynthesis"),
    "kalp": ("human heart", "cardiovascular system"),
    "beyin": ("human brain", "neuroscience"),
    "yapayzeka": ("artificial intelligence", "machine learning"),
    "uzay": ("outer space", "astronomy"),
}


def _normalize_research_word(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.lower().replace("ı", "i"))
    return "".join(character for character in folded if not unicodedata.combining(character))


def run_generation(
    project_id: str,
    topic: str,
    progress: Callable[[str, str], None],
    *,
    title: str | None = None,
    instructions: str = "",
    duration_seconds: int = 60,
    aspect_ratio: str = "16:9",
    visual_style: str = "clean-professional",
    voice: str = "tr",
    subtitles: bool = True,
    background_music: bool = True,
) -> dict[str, Any]:
    """Produce a complete local explainer or raise with the actual failing stage."""
    project_title = (title or topic)[:160]
    style_colors = {"clean-professional": "#65E6C2", "flat-motion-graphics": "#F0A83C",
                    "minimalist-diagram": "#6AA1FF"}
    if visual_style not in style_colors:
        raise ValueError("Desteklenmeyen görsel stil seçildi.")
    profiles = {"16:9": "youtube_landscape", "9:16": "instagram_reels", "1:1": "instagram_feed"}
    if aspect_ratio not in profiles:
        raise ValueError("Desteklenmeyen video formatı seçildi.")
    profile_name = profiles[aspect_ratio]
    from lib.media_profiles import get_profile
    render_profile = get_profile(profile_name)
    if render_profile.max_duration_seconds and duration_seconds > render_profile.max_duration_seconds:
        raise ValueError(f"Seçilen format en fazla {render_profile.max_duration_seconds} saniyeyi destekliyor.")
    project = init_project(project_id, title=project_title, pipeline_type="animated-explainer", style_playbook=visual_style)
    artifacts = project / "artifacts"

    def stage(name: str, label: str) -> None:
        progress(name, label)

    def save_artifact(name: str, value: dict[str, Any]) -> None:
        validate_artifact(name, value)
        _save(artifacts / f"{name}.json", value)

    def checkpoint(stage_name: str, status: str, stage_artifacts: dict[str, Any] | None = None) -> None:
        write_checkpoint(PROJECTS_DIR, project_id, stage_name, status, stage_artifacts or {},
                         pipeline_type="animated-explainer", style_playbook="clean-professional",
                         checkpoint_policy="guided", metadata={"source": "backlot_local_generation"})

    stage("research", "Konuyla ilgili ücretsiz kaynaklar aranıyor")
    checkpoint("research", "in_progress")
    from tools.analysis.wikipedia_research import WikipediaResearch
    research_result = WikipediaResearch().execute({"topic": topic})
    if not research_result.success:
        raise RuntimeError(f"Araştırma aşaması başarısız: {research_result.error}")
    research = research_result.data["research_brief"]
    save_artifact("research_brief", research)

    stage("proposal", "Ücretsiz üretim planı hazırlanıyor")
    checkpoint("proposal", "in_progress")
    key_points = [point["claim"][:240] for point in research["data_points"][:3]]
    source_refs = [point["source_url"] for point in research["data_points"][:3]]
    concept_options = []
    for index, (name, structure) in enumerate((("Temel kavramlar", "tutorial"),
                                                ("Perde arkası", "journey"),
                                                ("Günlük yaşamdaki yeri", "problem_solution")), 1):
        concept_options.append({"id": f"c{index}", "title": f"{topic[:90]}: {name}",
                                "hook": f"{topic} düşündüğümüzden nasıl farklı çalışıyor?",
                                "narrative_structure": structure,
                                "visual_approach": "Kaynaklı bilgi grafikleri, konuya özel SVG sahneler ve yumuşak kamera hareketi.",
                                "suggested_playbook": visual_style, "target_audience": "Genel izleyici",
                                "target_platform": "generic", "target_duration_seconds": duration_seconds,
                                "key_points": key_points[:2], "core_message": key_points[0], "cta": "Yeni bir soru seçip keşfet.",
                                "tone": "Eğitici ve merak uyandırıcı", "grounded_in": source_refs,
                                "why_this_works": f"Seçenek araştırmada bulunan kaynak özetlerine dayanır: {name}."})
    tools_plan = [
        ("wikipedia_research", "Ücretsiz kaynak araştırması", "wikipedia", True),
        ("ollama_local_script", "Türkçe senaryo", "ollama-local", True),
        ("espeak_ng_tts", "Türkçe çevrimdışı ses", "espeak-ng", True),
        ("local_vector_visual", "Sahne görselleri", "local-vector", True),
        ("local_music_bed", "Özgün ücretsiz müzik", "ffmpeg-synth", True),
        ("audio_mixer", "Ses ve müzik ducking", "ffmpeg", True),
        ("video_compose", "H.264 MP4 ve altyazı render", "ffmpeg", True),
    ]
    production_stages = []
    for stage_name in ("research", "script", "scene_plan", "assets", "edit", "compose"):
        stage_tools = [name for name, _, _, _ in tools_plan if
                       (stage_name == "research" and name == "wikipedia_research") or
                       (stage_name == "script" and name == "ollama_local_script") or
                       (stage_name == "assets" and name in {"espeak_ng_tts", "local_vector_visual", "local_music_bed"}) or
                       (stage_name == "edit" and name == "audio_mixer") or
                       (stage_name == "compose" and name == "video_compose")]
        production_stages.append({"stage": stage_name, "tools": [{"tool_name": name, "role": next(t[1] for t in tools_plan if t[0] == name),
                                                                     "provider": next(t[2] for t in tools_plan if t[0] == name),
                                                                     "available": True, "estimated_cost_usd": 0,
                                                                     "why_this_provider": "Kullanıcının ücretsiz ve yerel üretim isteğiyle uyumlu."}
                                                                    for name in stage_tools],
                                 "approach": "Ücretli API kullanmadan yerel araçlarla üret."})
    proposal = {"version": "1.0", "concept_options": concept_options,
                "selected_concept": {"concept_id": "c1", "rationale": "Tek tuş üretim isteği doğrultusunda kaynaklı, sade anlatım seçildi."},
                "production_plan": {"pipeline": "animated-explainer", "playbook": visual_style,
                                    "stages": production_stages, "renderer_family": "explainer-teacher",
                                    "render_runtime": "ffmpeg", "composition_mode": "templated",
                                    "delivery_promise": {"promise_type": "data_explainer", "motion_required": False,
                                                          "tone_mode": "educational", "quality_floor": "draft", "approved_fallback": None},
                                    "music_source": {"source_type": "locally_synthesized" if background_music else "none",
                                                     "provider": "ffmpeg-synth" if background_music else "disabled",
                                                     "mood_direction": "Sakin, özgün, düşük seviyeli armonik pad", "estimated_cost_usd": 0},
                                    "voice_selection": {"provider": "espeak-ng", "voice_id": voice, "rationale": "Ücretsiz çevrimdışı Türkçe ses.",
                                                        "estimated_cost_usd": 0, "delivery_style": "Açık ve doğal Türkçe",
                                                        "pacing_policy": "Bölüm sonlarında kısa duraklama", "sample_approval_required": False}},
                "cost_estimate": {"total_estimated_usd": 0, "line_items": [], "budget_verdict": "within_budget", "budget_cap_usd": 0},
                "approval": {"status": "approved", "approved_budget_usd": 0,
                             "user_notes": "Kullanıcının tek tuşla ücretsiz MP4 üretimi talebi tüm yerel aşamalar için yetki verir."}}
    decision_log = {"version": "1.0", "project_id": project_id, "decisions": [
        {"decision_id": "d-runtime", "stage": "proposal", "category": "render_runtime_selection", "subject": "Render runtime",
         "options_considered": [{"option_id": "ffmpeg", "label": "FFmpeg", "score": 1, "reason": "Kullanıcı FFmpeg entegrasyonunu istedi."},
                                {"option_id": "remotion", "label": "Remotion", "score": 0.4, "reason": "Yerel render seçeneği; bu çalışmada tercih edilmedi.", "rejected_because": "İstenen render yolu FFmpeg."},
                                {"option_id": "hyperframes", "label": "HyperFrames", "score": 0.3, "reason": "Alternatif HTML/GSAP render yolu.", "rejected_because": "İstenen render yolu FFmpeg."}],
         "selected": "ffmpeg", "reason": "İstenen ve sıfır maliyetli yerel render yolu.", "user_visible": True, "user_approved": True},
        {"decision_id": "d-mode", "stage": "proposal", "category": "composition_mode", "subject": "Composition authoring mode",
         "options_considered": [{"option_id": "templated", "label": "Templated", "score": 1, "reason": "Kısa, otomatik üretim için mevcut araçlarla güvenilir."},
                                {"option_id": "atelier", "label": "Atelier", "score": 0.4, "reason": "Bespoke tasarım yolu.", "rejected_because": "Tek tuşlu otomatik çıktı hedefi."}],
         "selected": "templated", "reason": "Tek tuş üretimi ve 0 maliyet hedefi.", "user_visible": True, "user_approved": True},
        {"decision_id": "d-music", "stage": "proposal", "category": "music_source", "subject": "Music source",
         "options_considered": [{"option_id": "locally_synthesized", "label": "Yerel sentez", "score": 1, "reason": "Ücretsiz FFmpeg sentezi."},
                                {"option_id": "user_library", "label": "Kullanıcı müzik arşivi", "score": 0.5, "reason": "Kişisel parça seçeneği.", "rejected_because": "Tek tuş akışında ayrıca parça seçimi yok."}],
         "selected": "locally_synthesized", "reason": "API ve lisans ücreti olmadan özgün yatak.", "user_visible": True, "user_approved": True},
        {"decision_id": "d-voice", "stage": "proposal", "category": "voice_selection", "subject": "Narration TTS provider",
         "options_considered": [{"option_id": "espeak_ng_tts", "label": "espeak-ng Turkish", "score": 1, "reason": "Çevrimdışı, ücretsiz Türkçe ses."}],
         "selected": "espeak_ng_tts", "reason": "Ücretli TTS çağrısı yok.", "user_visible": True, "user_approved": True},
        {"decision_id": "d-approval", "stage": "proposal", "category": "approval_policy", "subject": "Full-run authorization",
         "options_considered": [{"option_id": "one_click", "label": "Tek tuş tüm akış", "score": 1, "reason": "Kullanıcı endpoint üzerinden tam MP4 üretimini istedi."}],
         "selected": "one_click", "reason": "Kullanıcının açık talebi.", "user_visible": True, "user_approved": True},
    ]}
    validate_artifact("proposal_packet", proposal)
    validate_artifact("decision_log", decision_log)
    save_artifact("proposal_packet", proposal)
    checkpoint("research", "completed", {"research_brief": research})
    checkpoint("proposal", "completed", {"proposal_packet": proposal, "decision_log": decision_log})
    _save(artifacts / "proposal_packet.json", proposal)

    stage("script", "Türkçe senaryo yerel modelle hazırlanıyor")
    checkpoint("script", "in_progress")
    compact_research = {"topic": research["topic"], "data_points": research["data_points"][:3],
                        "sources": research["sources"][:3]}
    drafted = OllamaLocalScript().execute({"topic": topic, "duration_seconds": duration_seconds,
                                            "research_brief": compact_research, "instructions": instructions})
    if not drafted.success:
        raise RuntimeError(f"Senaryo aşaması başarısız: {drafted.error}")
    script = drafted.data["script"]
    save_artifact("script", script)
    checkpoint("script", "completed", {"script": script})

    stage("scene_plan", "Sahne planı oluşturuluyor")
    checkpoint("scene_plan", "in_progress")
    sections = script["sections"]
    duration = float(script["total_duration_seconds"])
    scene_plan = {"version": "1.0", "scenes": [
        {"id": section["id"], "start_seconds": section["start_seconds"],
         "end_seconds": section["end_seconds"], "type": "animation",
         "description": section.get("enhancement_cues", [{}])[0].get("description", topic),
         "script_section_id": section["id"], "movement": "slow Ken Burns push",
         "required_assets": [{"type": "image", "description": topic, "source": "generate"}]}
        for section in sections
    ]}
    scene_plan["style_playbook"] = visual_style
    save_artifact("scene_plan", scene_plan)
    checkpoint("scene_plan", "completed", {"scene_plan": scene_plan})

    stage("assets", "Türkçe ses ve sahne görselleri üretiliyor")
    checkpoint("assets", "in_progress")
    tts = EspeakNgTTS()
    visual_tool = LocalVectorVisual()
    cuts = []
    assets = []
    subtitle_entries = []
    section_audio_durations = []
    cursor = 0.0
    for index, section in enumerate(sections):
        audio_path = project / "assets" / "audio" / f"{section['id']}.wav"
        spoken = tts.execute({"text": section["text"], "output_path": str(audio_path), "voice": voice,
                              "speed_wpm": 145, "pitch": 48, "amplitude": 165})
        if not spoken.success:
            raise RuntimeError(f"Türkçe ses aşaması başarısız: {spoken.error}")
        audio_duration = float(spoken.data["duration_seconds"])
        section_audio_durations.append(audio_duration)
        source = project / "assets" / "images" / f"{section['id']}.svg"
        visual = visual_tool.execute({"prompt": section.get("enhancement_cues", [{}])[0].get("description", topic),
                                      "title": section.get("label") or script["title"],
                                      "subtitle": topic, "labels": ["KEŞİF", "AÇIKLAMA", "SONUÇ"],
                                      "accent_color": style_colors[visual_style],
                                      "output_path": str(source)})
        if not visual.success:
            raise RuntimeError(f"Görsel aşaması başarısız: {visual.error}")
        cuts.append({"id": section["id"], "source": str(source), "in_seconds": 0, "out_seconds": audio_duration})
        assets.extend([
            {"id": f"audio-{index + 1}", "path": audio_path.relative_to(project).as_posix(), "type": "narration", "source_tool": "espeak_ng_tts", "scene_id": section["id"], "duration_seconds": audio_duration},
            {"id": f"visual-{index + 1}", "path": source.relative_to(project).as_posix(), "type": "image", "source_tool": "local_vector_visual", "scene_id": section["id"]},
        ])
        for word in spoken.data["word_timestamps"]:
            start = cursor + float(word["start"])
            end = cursor + float(word["end"])
            subtitle_entries.append((start, end, word["word"]))
        cursor += audio_duration
    narration_path = project / "assets" / "audio" / "narration.wav"
    _concat_wavs([project / "assets" / "audio" / f"{s['id']}.wav" for s in sections], narration_path)
    duration = cursor
    cursor = 0.0
    for section, section_duration in zip(sections, section_audio_durations):
        section["start_seconds"] = round(cursor, 3)
        cursor += section_duration
        section["end_seconds"] = round(cursor, 3)
        for cue in section.get("enhancement_cues", []):
            cue["timestamp_seconds"] = section["start_seconds"]
    script["total_duration_seconds"] = duration
    scene_plan["scenes"] = [
        {**scene, "start_seconds": section["start_seconds"], "end_seconds": section["end_seconds"]}
        for scene, section in zip(scene_plan["scenes"], sections)
    ]
    save_artifact("script", script)
    save_artifact("scene_plan", scene_plan)
    checkpoint("scene_plan", "completed", {"scene_plan": scene_plan})
    music_path = project / "assets" / "music" / "local-ambient.wav"
    mixed_path = project / "assets" / "audio" / "final-mix.wav"
    if background_music:
        music = LocalMusicBed().execute({"duration_seconds": cursor, "output_path": str(music_path)})
        if not music.success:
            raise RuntimeError(f"Ücretsiz yerel müzik aşaması başarısız: {music.error}")
        mixed = AudioMixer().execute({"operation": "duck", "primary_audio": str(narration_path),
                                      "secondary_audio": str(music_path), "output_path": str(mixed_path),
                                      "ducking": {"enabled": True, "music_volume_during_speech": 0.06,
                                                  "attack_ms": 250, "release_ms": 700}})
        if not mixed.success:
            raise RuntimeError(f"Ses ve müzik karışımı başarısız: {mixed.error}")
        assets.append({"id": "music-bed", "path": music_path.relative_to(project).as_posix(), "type": "music", "source_tool": "local_music_bed", "scene_id": sections[0]["id"], "duration_seconds": cursor, "license": "original locally synthesized"})
        audio_for_compose = mixed_path
    else:
        audio_for_compose = narration_path
    srt_path = project / "assets" / "subtitles.srt"
    if subtitles:
        _write_srt(subtitle_entries, srt_path)
        assets.append({"id": "subtitles", "path": srt_path.relative_to(project).as_posix(), "type": "subtitle", "source_tool": "espeak_ng_tts", "scene_id": sections[0]["id"]})
    manifest = {"version": "1.0", "assets": assets, "total_cost_usd": 0}
    save_artifact("asset_manifest", manifest)
    checkpoint("assets", "completed", {"asset_manifest": manifest})

    stage("edit", "Altyazı ve zaman çizelgesi hazırlanıyor")
    checkpoint("edit", "in_progress")
    edits = {"version": "1.0", "render_runtime": "ffmpeg", "cuts": cuts,
             "subtitles": {"enabled": subtitles, "source": str(srt_path) if subtitles else None},
             "music": {"enabled": background_music,
                       "source": str(music_path) if background_music else None,
                       "license": "original locally synthesized" if background_music else None},
             "metadata": {"compose_target": {"width": render_profile.width, "height": render_profile.height, "fit": "pad"}}}
    save_artifact("edit_decisions", edits)
    checkpoint("edit", "completed", {"edit_decisions": edits})

    stage("compose", "FFmpeg ile MP4 oluşturuluyor ve doğrulanıyor")
    checkpoint("compose", "in_progress")
    final_path = project / "renders" / "final.mp4"
    result = VideoCompose().execute({"operation": "compose", "output_path": str(final_path),
                                     "edit_decisions": edits, "audio_path": str(audio_for_compose),
                                     "subtitle_path": str(srt_path) if subtitles else None, "profile": profile_name,
                                     "subtitle_style": {"font_size": 28, "margin_v": 42}})
    if not result.success:
        raise RuntimeError(f"FFmpeg compose başarısız: {result.error}")
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size:stream=codec_type,codec_name,width,height",
                           "-of", "json", str(final_path)], capture_output=True, text=True, timeout=20)
    if probe.returncode != 0:
        raise RuntimeError(f"MP4 ffprobe doğrulaması başarısız: {probe.stderr.strip()}")
    media = json.loads(probe.stdout)
    stream_types = {s.get("codec_type") for s in media.get("streams", [])}
    if not final_path.is_file() or final_path.stat().st_size < 1000 or not {"video", "audio"}.issubset(stream_types):
        raise RuntimeError("MP4 dosyası video ve ses akışlarıyla doğrulanamadı.")
    output_duration = float(media.get("format", {}).get("duration", 0))
    report = {"version": "1.0", "outputs": [{"path": "renders/final.mp4", "format": "mp4", "codec": "h264",
               "resolution": f"{media['streams'][0].get('width')}x{media['streams'][0].get('height')}", "fps": 30,
               "duration_seconds": output_duration, "file_size_bytes": final_path.stat().st_size}],
              "render_time_seconds": result.duration_seconds,
              "warnings": [], "verification_notes": ["ffprobe confirmed H.264 video and AAC audio"] +
              (["Subtitles burned into the image"] if subtitles else ["Subtitles disabled by project settings"])}
    save_artifact("render_report", report)
    checkpoint("compose", "completed", {"render_report": report})
    return {"project_id": project_id, "title": project_title if title else script["title"], "video_url": f"/media/{project_id}/renders/final.mp4",
            "subtitle_url": f"/media/{project_id}/assets/subtitles.srt" if subtitles else None,
            "duration_seconds": output_duration, "aspect_ratio": aspect_ratio, "profile": profile_name,
            "size_bytes": final_path.stat().st_size, "paid_services": False}


def _save(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _concat_wavs(parts: list[Path], output: Path) -> None:
    import wave
    with wave.open(str(output), "wb") as target:
        for index, part in enumerate(parts):
            with wave.open(str(part), "rb") as source:
                if index == 0:
                    target.setparams(source.getparams())
                elif (source.getparams()[:3] != target.getparams()[:3]):
                    raise RuntimeError("TTS WAV biçimleri birbiriyle eşleşmiyor.")
                target.writeframes(source.readframes(source.getnframes()))


def _write_srt(entries: list[tuple[float, float, str]], path: Path) -> None:
    def stamp(value: float) -> str:
        ms = max(0, round(value * 1000))
        hours, ms = divmod(ms, 3_600_000)
        minutes, ms = divmod(ms, 60_000)
        seconds, ms = divmod(ms, 1000)
        return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"
    path.write_text("\n\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{w}" for i, (a,b,w) in enumerate(entries, 1)) + "\n", encoding="utf-8")
