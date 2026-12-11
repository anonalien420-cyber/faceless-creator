# Setup

## Requirements
- Python 3.11+
- `ffmpeg` and `ffprobe` on PATH (renders + probes). The pipeline fails
  loudly if either is missing.
- DejaVu fonts (`fonts-dejavu-core`) for captions, cards, and thumbnails.

## Install (local)
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt        # or: pip install -r requirements.lock
pip install -e .                       # provides the `faceless` CLI
```
PyYAML is recommended (full YAML config). Without it, a stdlib fallback
parser still handles `config.yaml`, including the `brand:` block.

## Install (Docker — reproducible renders)
```bash
docker build -t faceless-creator .
docker run --rm -v "$PWD/data:/app/data" faceless-creator run --niche "history mysteries"
```
The image ships ffmpeg + DejaVu + deps so font metrics and filters are
identical across machines. Pass API keys as env vars at run time.

## Quick start (no keys, $0)
```bash
faceless trends --manual-only --input data/trends_input.example.json --output data/top5.json
faceless script --input data/top5.json --format short --count 2 --style history_mystery
faceless run --niche "history mysteries investigated with modern tech"   # dry-run upload
```
`faceless run` orchestrates trends → scripts → narrate → music → video →
QA → upload. Uploads are **dry-run by default**; nothing is posted unless
you pass `--upload`, set `UPLOAD_ENABLED=true`, and provide `approval.json`.

## Optional API keys (env vars, never in config.yaml)
| Key | Enables | Default without it |
| --- | --- | --- |
| `PEXELS_API_KEY` / `PIXABAY_API_KEY` | optional HD stock video | Wikimedia Commons, Internet Archive, Library of Congress (no key) |
| `ELEVENLABS_API_KEY` | paid narrator tier | Kokoro `bm_george` (shipped) or Edge TTS. Paid; not required |
| `LLM_API_KEY` / `OPENAI_API_KEY` | research LLM api tier | template tier (no key) |
| `YT_TOKEN` | channel owner's YouTube OAuth token JSON (refresh token). Required only to upload. No browser flow in CI | dry-run |
| `YT_CLIENT_SECRETS` | local first-time OAuth consent only | not used in CI |
| `UPLOAD_ENABLED` | must be the string `true` or upload stays off | unset; this repo does not enable uploads |
| `YT_API_KEY` | YouTube trend search | manual trend input / Reddit public JSON |

Uploads also need a human `approval.json` (`{"approved": true}`) in the
episode directory, or `data/approval.json` for an auto-trend run. The
daily workflow does not pass `--upload` and does not set `UPLOAD_ENABLED`.

Optional local tool, not a secret: `faster-whisper` (CPU) for caption
word timestamps when Kokoro/Edge did not write a timings file. Without it,
captions use the TTS timings or even chunks.

No paid service is required. ElevenLabs and Pexels are optional. The free
path is Kokoro, Wikimedia/Internet Archive/Library of Congress, the bundled
CC0 music bed, and a dry-run upload.

## Voice tiers
- `free`: Edge TTS neural voices + rate/punctuation pacing.
- `local` (shipped config): Kokoro open-weight (`pip install -e .[local]`
  or `pip install kokoro soundfile`). The channel's locked narrator
  (2026-11-03) is `bm_george` — British male storyteller, speed 0.9 —
  for all narration, long-form and Shorts. Fails loudly if Kokoro cannot
  load: never a silent Edge TTS fallback. GitHub Actions installs Kokoro
  (CPU-only torch) and caches the `hexgrad/Kokoro-82M` download.
- `paid`: ElevenLabs (`pip install -e .[paid]`); fails loudly if the key
  is missing rather than silently downgrading.

## Dev tooling
```bash
pip install -e .[dev]
pre-commit install
ruff check src scripts        # lint gate
python -m unittest discover -s tests
```
