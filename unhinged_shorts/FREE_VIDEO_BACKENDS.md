# Free AI video backend research for UNHINGED

Checked 2026-12-26.

## Best current candidate: Agnes Video Generator

- Browser app: https://video.lichuanyang.top/en
- Source: https://github.com/uglylee/free-video-generator
- The browser app says it needs no local GPU or installation and can create multi-scene narrated/subtitled videos using Agnes free cloud models.
- The web app itself says no signup is needed on that site, but you must supply a free Agnes AI API key in its workspace.
- The project is MIT-licensed. Review the upstream license and the Agnes model/service terms before commercial use.
- The site describes the free service as having no credits/no per-user cap, but it also clearly warns that the inference backend is a shared queue and may return HTTP 503 queue-full errors at busy times. The upstream API is rate-limited. Treat this as best-effort free capacity, not guaranteed unlimited throughput or uptime.
- Upstream docs also mention model availability and pricing can change. Confirm the selected model is on the free tier before generating; do not select paid models or add a payment method.

### iPhone-first manual test
1. Open https://video.lichuanyang.top/en in Safari.
2. Create a free Agnes AI account/API key through the official platform link in the app.
3. Paste the key only into the Agnes app's own key field. Never commit it to GitHub or paste it into a chat.
4. Choose Creative Video, vertical 9:16, and a short 30–45 second UNHINGED fictional comedy story.
5. Use a consistent character reference image if available.
6. If the shared queue is full, retry later. Do not create multiple accounts or rotate keys to evade service limits.
7. Download the result and inspect it before publishing.

## Why this is not wired into GitHub Actions yet

The upstream app provides a full browser workflow and its own task server. This repository currently does not have a verified, stable public API contract for submitting jobs to the online browser service, receiving completed MP4s, and handling its current free-model selection. Do not scrape the web UI or guess undocumented endpoints. A proper adapter should be added only after the official API contract and commercial-use terms are verified.

## Other free options

### Hugging Face ZeroGPU demos
Public demos are free to try, but free account GPU time is quota-limited (currently documented as about 5 minutes/day), with queues. Useful for experiments, not daily automated production.

### Local open-weight models (ComfyUI + Wan / LTX)
Software and weights may be free under their licenses, and generation can be uncapped by a hosted service. But it requires a compatible GPU and substantial RAM/storage. The user's reported Windows laptop (Intel Celeron N4120, about 4 GB RAM) is not suitable for local video generation.

## Honest conclusion

Agnes is the best no-GPU, $0 candidate found in this research, but it is a shared free service, not a guaranteed unlimited production API. Keep the UNHINGED workflow provider-agnostic, test a few clips manually first, and only automate it after the official integration path is confirmed.
