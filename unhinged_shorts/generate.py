#!/usr/bin/env python3
"""Generate an original UNHINGED comedy Short package."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import requests
import edge_tts

SYSTEM = """You are the head writer for UNHINGED, an original adult animated comedy Shorts channel.
Write original fictional comedy only. Do not imitate living creators or existing shows.
Use savage wit, absurd escalation, sharp character conflict and a surprising final twist.
Avoid slurs, hateful targeting, graphic violence, sexual content involving minors, and real-person defamation.
Return ONLY valid JSON with keys: title, logline, characters (array of {name, description, voice}), scenes
(array of {duration, visual, dialogue, narrator}), description, hashtags.
Make 5-8 scenes, total runtime 30-60 seconds. Dialogue must be punchy and speakable.
Include a hook in the first 2 seconds and a clear twist/punchline in the final scene.
Keep character descriptions consistent and reusable across episodes.
"""

def ask_model() -> dict:
    base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    key = os.getenv("LLM_API_KEY", "")
    model = os.getenv("LLM_MODEL", "")
    if not (base and key and model):
        raise SystemExit("Set LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL.")
    prompt = """Create one fresh UNHINGED episode. Rotate among outrageous neighbors,
terrible professionals, supernatural workplace problems, petty rivalries, and bizarre schemes.
Avoid repeating these sample premises: neighbor is a supervillain; world's worst therapist;
accidentally hired a demon; ex joined a cult; Karen challenged Death.
Make the premise instantly understandable and the ending genuinely surprising."""
    response = requests.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": model, "temperature": 0.95, "response_format": {"type": "json_object"},
              "messages": [{"role": "system", "content": SYSTEM},
                           {"role": "user", "content": prompt}]},
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()["choices"][0]["message"]["content"]
    episode = json.loads(data)
    validate(episode)
    return episode

def validate(ep: dict) -> None:
    required = {"title", "logline", "characters", "scenes", "description", "hashtags"}
    if not required.issubset(ep):
        raise ValueError(f"Missing keys: {sorted(required - set(ep))}")
    if not isinstance(ep["scenes"], list) or not 5 <= len(ep["scenes"]) <= 8:
        raise ValueError("Episode must contain 5–8 scenes.")
    seconds = sum(int(s.get("duration", 0)) for s in ep["scenes"])
    if not 30 <= seconds <= 60:
        raise ValueError(f"Runtime must be 30–60 seconds; model returned {seconds}.")
    for scene in ep["scenes"]:
        if not scene.get("visual") or not (scene.get("dialogue") or scene.get("narrator")):
            raise ValueError("Every scene needs a visual description and spoken text.")

def spoken_text(ep: dict) -> str:
    lines = []
    for scene in ep["scenes"]:
        line = scene.get("dialogue") or scene.get("narrator") or ""
        lines.append(re.sub(r"\s+", " ", line).strip())
    return " ".join(lines)

def make_srt(ep: dict, path: Path) -> None:
    def stamp(seconds: int) -> str:
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02}:{m:02}:{s:02},000"
    cursor, blocks = 0, []
    for i, scene in enumerate(ep["scenes"], 1):
        duration = int(scene["duration"])
        caption = scene.get("dialogue") or scene.get("narrator") or ""
        blocks.append(f"{i}\n{stamp(cursor)} --> {stamp(cursor + duration)}\n{caption}\n")
        cursor += duration
    path.write_text("\n".join(blocks), encoding="utf-8")

async def make_voice(text: str, path: Path) -> None:
    voice = os.getenv("TTS_VOICE", "en-US-GuyNeural")
    await edge_tts.Communicate(text, voice).save(str(path))

def render(ep: dict, audio: Path, srt: Path, output: Path) -> None:
    duration = sum(int(s["duration"]) for s in ep["scenes"])
    # Original animated typography cards are used until a licensed AI-video provider is configured.
    title = ep["title"].replace("'", "’")[:70]
    vf = ("scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
          "drawbox=x=0:y=0:w=iw:h=ih:color=black@0.28:t=fill,"
          "subtitles=" + str(srt.resolve()).replace("\\", "/") +
          ":force_style='FontName=DejaVu Sans,FontSize=18,PrimaryColour=&H00FFFFFF,"
          "OutlineColour=&H00000000,BorderStyle=1,Outline=3,Alignment=2,MarginV=230'")
    cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i",
           f"color=c=0x181329:s=1080x1920:r=30:d={duration}",
           "-i", str(audio), "-vf", vf, "-t", str(duration), "-shortest",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-b:a", "192k", "-movflags", "+faststart", str(output)]
    subprocess.run(cmd, check=True, capture_output=True, text=True)

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="output")
    parser.add_argument("--count", type=int, default=1)
    args = parser.parse_args()
    root = Path(args.output)
    root.mkdir(parents=True, exist_ok=True)
    for n in range(args.count):
        ep = ask_model()
        slug = re.sub(r"[^a-z0-9]+", "-", ep["title"].lower()).strip("-")[:48] or f"episode-{n+1}"
        folder = root / slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "episode.json").write_text(json.dumps(ep, indent=2), encoding="utf-8")
        (folder / "storyboard.md").write_text(
            "\n".join(f"## Scene {i}\nDuration: {s['duration']}s\nVisual: {s['visual']}\n"
                      f"Audio: {s.get('dialogue') or s.get('narrator','')}\n"
                      for i, s in enumerate(ep["scenes"], 1)), encoding="utf-8")
        audio, srt = folder / "narration.mp3", folder / "captions.srt"
        asyncio.run(make_voice(spoken_text(ep), audio))
        make_srt(ep, srt)
        render(ep, audio, srt, folder / "short.mp4")
        print(f"Created review package: {folder}")

if __name__ == "__main__":
    main()
