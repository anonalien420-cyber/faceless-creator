# UNHINGED build roadmap

## v1: script-to-review-package
- [x] Generate original JSON episodes through an OpenAI-compatible LLM endpoint.
- [x] Validate scene count and target runtime.
- [x] Save scene-by-scene visual prompts/storyboard.
- [x] Generate narration and timed captions.
- [x] Render a basic vertical MP4 with burned-in captions.
- [x] Scheduled/manual GitHub Actions artifact generation.
- [ ] Unit tests and retry/repair loop for malformed model output.
- [ ] Persistent character bible and episode similarity checks.

## v2: AI visual production
- Add a provider adapter for a selected AI image/video API.
- Generate character reference sheets and scene clips from storyboard prompts.
- Enforce recurring-character visual consistency using reference images.
- Add music/SFX with documented commercial-use rights.
- Add FFmpeg assembly, loudness normalization, subtitle burn-in, and technical QA.

## v3: YouTube operations
- Add YouTube OAuth upload as private/unlisted only.
- Add an explicit approval file before any upload.
- Add analytics ingestion and weekly performance reports.
- Tune hooks, pacing, runtime, and recurring characters from real retention data.

## Non-negotiable gates
- Never publish if render QA fails.
- Never publish automatically until the user explicitly enables it.
- Never fabricate analytics or claim virality.
- Never use unlicensed music, clips, or character IP.
- Keep API keys in GitHub Secrets, never in the repository.
