# Operations

## Daily run
```bash
faceless run                                   # locked niche, dry-run upload
faceless run --niche "personal finance"        # override the niche lock for one run
faceless run --in-process                      # one process, faster (no per-stage startup)
faceless run --publish-at-peak                 # private + publishAt next peak window
faceless run --upload                          # actually upload (needs UPLOAD_ENABLED=true)
```
Default cadence: 1 long-form + 2 Shorts per day. Override with
`--long-count` / `--short-count` (0 disables a format). Raising the
defaults risks spam and a quality drop.

## Scheduling
`scheduler.py` picks per-format peak windows in `channel_timezone`
(Shorts: midday + evening; long-form: evening). Two Shorts in one run are
staggered to distinct windows. `--publish-at-peak` uploads private with a
`publishAt` time; nothing is public unless `--auto-public` is passed.

## Human review (safety net)
Every run writes `data/review_queue.md`: title, both thumbnail variants,
script summary, SEO, QA result, scheduled peak, and (for history videos)
the claim tiers + sources to verify. **Review it before the peak window.**
QA catches technical mistakes only; factual/taste mistakes need human eyes.

## Episode handoff
Two ways to render an approved package. Both write `episode.json` back in
place and leave `qa` untouched (the Orchestrator owns QA). Production
fields written back are `status`, `mp4_path`, `thumbnail_path`, `run_url`,
and `artifact_name`, plus a history entry.

Local, on the operator's machine (the episode does not have to be in git):

```bash
python -m src.run --episode /absolute/path/to/episode_dir
```

Actions: put the package at `episodes/<id>/` on a non-main branch and
dispatch the daily workflow with input `episode` set to that path, for
example `episodes/giza-pyramid-short`. The workflow checks that branch
out, renders, and uploads the updated `episode.json` and `data/credits.md`
with the videos. `run_url` is filled from `GITHUB_SERVER_URL`,
`GITHUB_REPOSITORY`, and `GITHUB_RUN_ID`.

The run refuses unless `audit.research_approved` and `audit.script_approved`
are both true, and unless cited claims pass the evidence gate (no
`lead_only` claim, no unresolved `flagged_claims`, no unknown id, and a
KNOWN claim needs a non-lead source). Schema: `schemas/episode.schema.json`.
Upload still needs `<episode dir>/approval.json` with `approved`,
`episode_id`, and `mp4_sha256` of that exact MP4. There is no fallback to
`data/approval.json` for an episode upload.

## Weekly self-review
```bash
faceless review --stats data/video_stats.json
```
Learns from the channel's own last 7 days (manual Studio export, or the
YouTube Data API when OAuth is connected). Applies only safe-bounded
config corrections (niche demand bonus, hook style, length, music profile,
peak shift ≤60 min). Bigger changes are recommendations, never auto-applied.
The views-weighted hook-style winner feeds the next run's hook selection.

The Sunday workflow does not push `main` (that branch is protected). It
commits the review onto the unprotected branch `state` and uploads
`data/weekly_review.md` as an artifact. Do not protect `state`. Merge
`state` into `main` when the safe adjustments should affect the next
daily run.

## Feedback loop + trust (Tier 1)
- **Retention analytics.** Set `analytics_enabled: true` and provide a token
  with the `youtube-analytics.readonly` scope. The weekly review then pulls
  average view duration / percentage from the Analytics API, so hook/length
  corrections are driven by watch time. Without it, manual/Data-API stats
  are used (no breakage).
- **Upload verification.** Real uploads poll YouTube until processing
  finishes and record the `video_id` + status to `data/upload_feedback.json`
  and the run manifest. A failed/rejected upload is never logged as
  published. Disable with `verify_upload: false`.
- **On-screen citations.** History videos show verified sources on screen
  (`show_citations: true`). Only real, non-placeholder sources are shown —
  verify them in the review queue before publishing.

## Reach + learning (Tier 2)
- **Semantic topic dedupe.** Topic memory skips paraphrases of recent
  topics, not just exact repeats (`topic_similarity_threshold`, default
  0.6; 1.0 = exact-only). Stdlib/offline; precision-leaning so a distinct
  story is never silently dropped.
- **Multi-language.** Set `language` (e.g. `es-MX`) to narrate in that
  language's free neural voice and tag the upload's audio/metadata
  language. `localization_tier: api` (needs `LLM_API_KEY`) additionally
  translates title/description into YouTube `localizations`; the default
  `template` tier never machine-translates. Review translated metadata.
- **Learned publish hour.** Set `publish_learning: true`. The weekly review
  writes the best views-weighted publish hour per niche to
  `data/publish_hours.json`; the scheduler uses it only inside an existing
  peak window and only after `publish_learning_min_samples` (default 5)
  scored videos. It never invents new windows.

## Quality + operations (Tier 3)
- **Readiness check.** Run `faceless doctor` before a first run or after an
  environment change. Required failures (ffmpeg/ffprobe, config) exit 1;
  optional deps/keys are warnings that only disable their own features.
- **Speech-rate gate.** QA warns (non-blocking) when narration is outside
  ~1.5–5.5 words/sec, surfacing robotic/rushed reads in the QA report.
- **Loop ending + cover frame.** Shorts fade the first frame back in over
  the last 0.4s for a clean auto-replay (`loop_ending`), and a cover JPEG
  is written beside each video (`cover_frame`). Both best-effort.
- **Engagement drafts.** After a run, `data/engagement_drafts.json` + `.md`
  hold end-screen plans and community/pinned-comment drafts. DRAFTS ONLY —
  review and paste them in YouTube Studio (no public API for those).
- **State backup/restore.** `auto_backup` snapshots state to
  `data/backups/*.tar.gz` before each run (`backup_keep` retained). Restore
  with `faceless ops restore --archive data/backups/<file>.tar.gz` (only
  allowlisted state files are extracted).
- **Quota tracking.** Counted YouTube/stock API calls increment
  `data/api_usage.json` (daily reset). `faceless ops quota --service youtube`
  shows usage; the pipeline warns at 80% of the daily budget and falls back
  to manual/gradient visuals rather than dying on a 403.

## Caching + resume
`cache.json` skips re-TTS/re-render when script + voice + visuals are
unchanged, so a re-run after a failure resumes cheaply. Disable with
`cache_enabled: false`. Delete `data/cache.json` to force a full rebuild.

## Metrics
`data/run_manifest.json` records per-run render time, QA pass rate,
upload status, and the narration voice/engine ACTUALLY used (the
`narration` block, plus `narration_voice` / `narration_engine` on each
upload) — one glanceable production summary. The channel's locked
narrator is Kokoro `bm_george` (2026-11-03); if a run ever shows a
different voice there, it did not ship as locked.

## Topic memory
`data/topic_history.json` records covered topics; the script stage skips
topics covered within `topic_memory_days` (default 30) so the channel does
not repeat itself. Disable with `topic_memory: false`.

## GitHub Actions
- `daily.yml` — the daily run (env-passed inputs, secrets → files).
  Installs the locked narrator (Kokoro `bm_george`: CPU-only torch +
  `kokoro` + `soundfile`), caches the `hexgrad/Kokoro-82M` Hugging Face
  download, and smoke-tests `python -m src.narrate` against the shipped
  config before the pipeline runs — a run that cannot narrate with the
  locked voice fails there, loudly.
- `weekly-review.yml` — the weekly self-review.
- `crosspost.yml` — optional cross-posting.
- `tests.yml` — ruff lint gate, advisory mypy, unit + render tests,
  coverage. The test job installs Kokoro exactly like `daily.yml` (same
  model cache) so the narration tests prove the daily environment really
  synthesizes with `bm_george`.

## Troubleshooting
- **No thumbnails:** install Pillow (`pip install -r requirements.txt`).
- **Gradient backgrounds:** the render tries Wikimedia Commons, Internet
  Archive, and the Library of Congress with no API key before the gradient.
  Pexels is used only when `PEXELS_API_KEY` is set. A gradient means those
  searches returned nothing that cleared the 1080px and license filters.
- **QA failed:** read `data/qa_report_*.json`; fix the render and re-run.
  Accuracy failures (history videos) are not auto-fixable — supply verified
  sources and a sourced shock hook.

## Daily posting

1. Render and watch the video: `python -m src.explainer episodes/<id> --out data/explainer/<id>`.
2. Store that exact file as approved:
   `python scripts/daily_queue.py approve --episode episodes/<id> --out data/explainer/<id> --approved-by "<name>"`.
   Commit the new `approval.json` and add the id to `episodes/queue.txt`.
3. The daily run posts the next approved episode once, as private and scheduled for the
   next peak window, then marks it on its `episode-<id>` release. Posted ids can stay queued.

Needs the `YT_TOKEN` secret (`scripts/setup_youtube_token.py`) and the repository variable
`UPLOAD_ENABLED=true`. Set the Google consent screen to **In production**: logins made in
Testing expire after 7 days. If a run dies mid-upload the episode is not retried; check
YouTube, then delete `posting.json` from its release only if the video is not there.
