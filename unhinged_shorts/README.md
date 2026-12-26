# UNHINGED Shorts Automation

An AI-first production pipeline for original 30–60 second animated comedy Shorts: savage dialogue, absurd fictional plots, recurring characters, and punchline twists.

## What this starter does
- Generates original episode concepts and structured scripts using an OpenAI-compatible chat-completions API.
- Enforces a compact 30–60 second script format, recurring-character continuity, and originality constraints.
- Produces narration with free Edge TTS and subtitle files.
- Renders a vertical 1080×1920 MP4 with animated scene cards and captions using FFmpeg.
- Stores each episode as a reviewable artifact.
- Runs on a GitHub Actions schedule or manual dispatch.

## Important limitation
This first version renders animated typography/story cards. It does **not** yet generate bespoke character animation or call a commercial AI-video service. Those services require provider-specific API credentials, quotas, and often paid credits. The pipeline is structured so a video provider can be added without rewriting the story engine. It does not claim to provide unlimited free AI video.

## Quick start
1. Copy `.env.example` values into your environment or GitHub Actions Secrets.
2. Install Python 3.11+, FFmpeg, and requirements.
3. Run:

```bash
pip install -r unhinged_shorts/requirements.txt
python unhinged_shorts/generate.py --output output --count 1
```

Required environment:
- `LLM_BASE_URL`: OpenAI-compatible base URL, e.g. `https://api.openai.com/v1`
- `LLM_API_KEY`
- `LLM_MODEL`: model name supported by that endpoint

Optional:
- `TTS_VOICE`: Edge TTS voice (default `en-US-GuyNeural`)
- `CHANNEL_NAME`: default `UNHINGED`

## GitHub Actions
Add repository secrets `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`. Run **UNHINGED Shorts** manually to test. The workflow saves MP4, script JSON, narration, and captions as an artifact. It does not publish automatically.

## Safety and publishing
Publishing is intentionally disabled in v1. Review the episode for joke quality, originality, platform suitability, and audio/video defects before uploading. A later YouTube uploader should require explicit approval and OAuth secrets.

## Project direction
The first 30 episodes should test distinct hooks and recurring characters. Track viewed-vs-swiped, average view duration, completion, rewatches, shares, and subscribers gained in YouTube Studio. Do not optimize from views alone.
