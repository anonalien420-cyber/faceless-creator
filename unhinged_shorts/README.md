# UNHINGED Shorts Automation

An AI-first production pipeline for original 30–60 second comedy Shorts: savage dialogue, absurd fictional plots, recurring characters, and punchline twists.

## What this starter does
- Generates original episode concepts and structured scripts using an OpenAI-compatible chat-completions API.
- Enforces a compact 30–60 second script format and stores scene-by-scene visual prompts.
- Produces narration with free Edge TTS and timed subtitle files.
- Renders a vertical 1080×1920 MP4 with a simple dark background and burned-in captions.
- Stores each episode as a reviewable artifact.
- Runs on a GitHub Actions schedule or manual dispatch.

## Important limitation
This is a working **script + narration + caption + basic video-render MVP**, not the finished AI animation factory. The MP4 currently uses a simple background; it does not yet generate bespoke character animation, scene footage, or music/SFX. Those require a selected image/video provider, provider-specific API credentials, and usually limited or paid credits. The storyboard prompts are saved so that visual generation can be added as a separate stage. There is no unlimited free AI video service hidden in this setup.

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
