# Animation Department — implementation plan (Issue #22)

Companion to `docs/animation-department-audit.md`. Additive feature branch
`arena/bc36d525-faceless-creator`, based on PR #21 head `9518033` (the agreed
integration point). Nothing merges to `main`; PR #21 stays open.

## Ground rules

1. Core orchestrator stage graph untouched (`contracts.STAGES` = 16,
   documentary workflow = 14, existing tests unmodified).
2. No new agents: animation work is recorded against the existing
   `visual_agent` (Video Production department).
3. `$0` baseline: stdlib + repo-declared deps only; ffmpeg/ffprobe are the
   system dependency the repo already requires. External image/video APIs are
   optional, capability-reported adapters.
4. Every artifact carries provenance/license; every QA failure becomes a
   TaskStore rework task; accepted runs are immutable.
5. Nothing uploads; human approval stays mandatory; upload stays disabled.

## Package layout (new)

```
src/animation/
  __init__.py        package exports + ANIMATION_VERSION
  schemas.py         versioned storyboard/scene validation (stdlib, loud errors)
  formats.py         the five format profiles/skills
  continuity.py      style/character bible manifests + continuity checks
  storyboard.py      approved script + evidence -> storyboard/scene manifest
  assets.py          asset generation + provenance/license registry
  render.py          local ffmpeg renderer (capability-reported, no fake success)
  captions.py        narration + caption integration (reuses src/video.py)
  qa.py              visual/storyboard QA checks (coverage, alignment, ...)
  pipeline.py        AnimationPipeline: stages, TaskStore tasks, rework, review
  capabilities.py    honest capability report (ffmpeg/fonts/tts/adapters)
  sample.py          offline sample episode runner (python -m src.animation.sample)
schemas/storyboard.schema.json   JSON Schema (draft 2020-12) for the storyboard
```

Additive edits to existing files (small, tested):

- `src/orchestrator/main.py` — `animate` subcommand (+ `HANDLERS`, choices,
  `--format-profile`, `--allow-silent-narration`-free design: narration mode is
  declared, not bypassed) and `animate --capabilities`.
- `CHANGELOG.md`, `README.md` — short entries pointing at the docs above.

## Stage flow (recorded in the shared TaskStore)

```
storyboard -> style_bible -> animation_assets -> animation_render -> visual_qa
     ^                                                        |
     +------------- rework task (depends_on previous) --------+   (on QA fail)
visual_qa pass -> human review queue (project.add_approval/add_blocker)
               -> publish-prep stays the EXISTING dry-run, human-gated path
```

Task ids/deps: each stage task `depends_on` the previous stage's completed
task (same semantics as `TaskStore.ready()`); a QA failure records a **new**
`visual_qa` rework task with `depends_on=[failed task]` and findings in
instructions — the failed result is kept (`output_valid=False`), never
rewritten.

## Deliverables mapped to the issue

| Issue requirement | Where |
| --- | --- |
| Versioned scene/storyboard schema (scene id, script segment, duration, narration alignment, visual description, asset refs, camera/motion, style profile, evidence ids, uncertainty flag, captions, QA status) | `schemas.py` + `schemas/storyboard.schema.json` |
| Five format profiles/skills (documentary animation, stickman explainer, historical storytelling, educational explainer, character consistency) | `formats.py` |
| Project-level style/character continuity with reusable manifests | `continuity.py` (`style_bible.json` + `check_continuity`) |
| Asset generation/sourcing with provenance + license | `assets.py` (local PNG generation via stdlib raster, imported assets, optional adapters) |
| No-cost local render, optional external adapters, capability reporting, no silent fake success | `render.py`, `capabilities.py` |
| Configurable long-form / Shorts output | storyboard `output` block (width/height/fps) read from config (`long` 1920x1080, `short` 1080x1920) |
| Narration/music/captions integration | `captions.py` reuses `video.write_srt` / `video.make_ass` / `video.load_timings`; music from `assets/music/` |
| Checks: coverage, alignment, missing assets, continuity, duration, captions, audio, traceability | `qa.py` (10 named checks, each pass/fail + detail) |
| Failed QA → rework task; accepted outputs immutable | `pipeline.py` + TaskStore; `accepted.json` marker; versioned run dirs |
| Human approval mandatory; upload disabled | review queue entries in `project.add_approval`; animation package never imports `src.upload` |

## Test plan (`tests/test_animation_schemas.py` + `tests/test_animation_pipeline.py`)

1. **Schemas** — valid storyboard passes; every required field missing →
   specific error; unknown `schema_version` rejected; JSON Schema validates the
   same fixture (via `jsonschema`, already in requirements).
2. **Format profiles** — exactly the five issue profiles exist; each carries
   required attributes; unknown profile id rejected; character-consistency
   profile usable as the continuity rule source.
3. **Storyboard** — builds offline from an approved script fixture; every
   sentence covered; evidence ids resolved from the ledger fixture; uncertain
   claims → `illustrative` + on-screen label; no invented facts (scene text is
   a verbatim script segment).
4. **Continuity** — bible written once and reused; a scene with a foreign
   style profile or undeclared character fails `check_continuity`.
5. **Evidence traceability** — QA fails a scene claiming a fact with no ledger
   id; illustrative scenes without the reconstruction label fail.
6. **QA rejections** — missing scene, missing asset file, broken narration
   alignment (overlap / beyond duration / segment not in script), invalid
   output (truncated/no-ftyp MP4) each fail the named check.
7. **TaskStore / rework / immutability** — QA failure records a rework task
   with dependency edge; accepted run files are byte-identical after a rework
   attempt (new run dir); terminal tasks cannot be rewritten (existing rule
   still enforced for animation tasks).
8. **Offline/hermetic** — the full sample pipeline runs with sockets disabled
   (booby-trapped `socket.socket`/`connect`), zero network calls.
9. **Approval + upload locks** — QA pass enqueues a human approval and never
   auto-approves; `src.upload` refuses with `UPLOAD_ENABLED` unset (existing
   behavior asserted for the animation artifact); animation package source
   contains no `src.upload` import.
10. **Existing pipeline** — full pre-existing suite still passes unchanged.

## Sample episode

`python -m src.animation.sample` builds a clearly-labelled SAMPLE episode
(fixture evidence, no invented facts) fully offline:

`storyboard.json` + scene manifest → `style_bible.json` → generated PNG scene
assets (provenance recorded) → rendered MP4 (1080x1920 or config dims) →
SRT/ASS captions → music bed → `animation_qa.json` → review-queue entry.

Artifacts are written under `episodes/<sample-id>/animation/run-<n>/` and
reported in the PR (paths, sizes, QA summary).

## Verification commands

```bash
python -m unittest discover -s tests          # full suite (incl. new tests)
ruff check src tests                          # lint
python -m src.animation.sample                # offline sample episode
python -m src.orchestrator.main animate --capabilities
```

## Out of scope / explicit non-goals

- Merging PR #21 or anything into `main`; enabling uploads; paid APIs;
  editing `src/qa.py`, `src/video.py`, `src/upload.py`, the core stage graph,
  or existing tests.
