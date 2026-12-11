# Animation Department — pre-implementation audit (Issue #22)

Audit performed 2026-12-11 on branch `arena/bc36d525-faceless-creator`, which was
branched from `main` (`0bcf380`, PR #20) and then fast-forwarded onto PR #21's head
(`9518033`, branch `arena/b909cf5a-faceless-creator`) — the agreed integration point,
because Issue #22 requires reusing PR #21's TaskStore, departments and contracts.
**PR #21 was not merged; nothing was pushed to `main`.**

## 1. What exists and is reused (verified by reading the code)

### 1.1 Main pipeline (PR #20 / `main`)

| Capability | Module | Reuse by the Animation Department |
| --- | --- | --- |
| Episode package + evidence gate | `src/episode.py`, `schemas/episode.schema.json` | Storyboard consumes only **approved** script/evidence artifacts; the episode gate is unchanged. |
| Script builders (sourced, tiered) | `src/script.py` | Storyboard consumes `script` + `scenes` from the approved script; sentence/claim matching helpers are imported, not re-implemented. |
| Captions (SRT + karaoke ASS), narration alignment | `src/video.py::write_srt`, `make_ass`, `load_timings`, `align_narration` | The animation caption path calls these same functions — no second caption renderer. |
| Narration (locked Kokoro `bm_george`, fails loudly) | `src/narrate.py` | Narration integration reads `<audio>.timings.json` sidecars written here; no silent fallback voice. |
| Music bed (repo-owned, licensed) | `assets/music/deep-scan-bed.ogg` (+ `LICENSE`) | Sample episode may mix this bed; no third-party music. |
| QA gate (ffprobe/ffmpeg technical + accuracy) | `src/qa.py` | Existing `run_qa` stays the video gate for the documentary path; the animation adds its own **visual** QA module (below) rather than editing `qa.py`. |
| Upload lock (`UPLOAD_ENABLED`, approval file, dry-run) | `src/upload.py` | Unchanged and untouched: the animation path never imports `src.upload`; publish stays dry-run + human-gated. |
| Run-output manifest/retention | `src/run_outputs.py` | Sample/report artifacts follow the same manifest discipline. |

### 1.2 Orchestrator (PR #21 head `9518033`)

| Capability | Module | Reuse |
| --- | --- | --- |
| Persistent task store (10-field contract, dependencies, immutable history, `output_valid`) | `src/orchestrator/tasks.py::TaskStore` | Every animation stage task and every QA rework task is recorded here, in the project's own `task_store.json`. |
| Five departments, reporting lines, live registry roster | `src/orchestrator/departments.py` | Animation work is attributed to the **Video Production** department's `visual_agent` ("Visual & Animation Agent") — no new agent, no duplicate role. |
| Stage/task contracts | `src/orchestrator/contracts.py` | Animation tasks mirror the ten required fields; the stage ids are animation-specific (see §3). |
| Human gates, blockers, approvals list | `src/orchestrator/project.py` (`add_approval`, `add_blocker`), dashboard `HUMAN APPROVAL REQUIRED` | Animation review queue entries surface in the existing consolidated approval list. |
| Collaboration pattern (revision/rework = NEW task, never overwrite) | `src/orchestrator/collaboration.py` | The animation QA failure path mirrors `return_for_rework()` semantics for its own stages. |
| Capability reporting, no silent fake success | `src/orchestrator/providers.py::capability_report`, `RealAdapters` style | `src/animation/capabilities.py` reports ffmpeg/ffprobe/fonts/TTS/external adapters in the same honest `ok` / `needs_*` / `unavailable` vocabulary. |
| CLI surface (`faceless deepscan …`) | `src/orchestrator/main.py` (HANDLERS) | One additive subcommand `animate` (+ `--capabilities`), registered in the existing HANDLERS table. |

### 1.3 Test & CI environment (verified in this sandbox)

- Baseline **before any change**: `python -m unittest discover -s tests` →
  **426 tests, OK, 5 skips** once the free toolchain is present
  (ffmpeg + ffprobe + `requirements.txt` deps). The 5 visible skips are the
  4 Kokoro synthesis tests (model weights unreachable offline) and the opt-in
  live end-to-end test — same as PR #21 reports.
- The sandbox initially had **no** ffmpeg/ffprobe/Pillow/PyYAML/jsonschema; the
  provisioned toolchain is: ffmpeg 9.0.2 + ffprobe 4.0.2-static from free
  open-source static builds, `requirements.txt` from PyPI. **No paid dependency
  was added to the repository.**
- Render tests are gated `@requires_ffmpeg` (`shutil.which`) — the animation
  tests follow the same convention.

## 2. Gaps found for Issue #22

1. No scene/storyboard schema: scenes exist only as script-builder output dicts
   (`index`, `text`, `title`) with no duration, narration alignment, camera,
   evidence ids, uncertainty flag, asset refs, or QA status.
2. No format profiles: shot vocabulary is a fixed tuple (`SHOTS`) inside the
   Creative Director; nothing models documentary-animation / stickman /
   historical-storytelling / educational-explainer as reusable profiles.
3. No style/character bible: nothing enforces cross-scene visual continuity.
4. No asset provenance: the Visual Agent records `kind`/`source` but no
   license/origin record per generated asset, and no scene-level asset manifest.
5. No visual QA layer for storyboards (coverage, alignment, continuity,
   traceability of visuals to evidence) — QC today checks the finished MP4.
6. No animation renderer: `src/video.py` renders stock/gradient documentary
   scenes, not storyboard-driven animation frames.
7. No human review queue entry specific to an animation cut (the generic
   approval list exists but nothing enqueues into it from an animation QA).

## 3. Constraints discovered (and how they are honored)

- **`contracts.STAGES` must stay at 16 and `set(STAGE_SPECS) == set(STAGES)`**
  (`tests/test_orchestrator.py`), documentary workflow stays 14 stages,
  dashboard stage list stays 16. → Animation stages are **not** added to the
  core stage graph; they run in an additive pipeline module with their own
  stage ids (`storyboard`, `style_bible`, `animation_assets`,
  `animation_render`, `visual_qa`), recorded in the same TaskStore. Dashboard
  and `deepscan tasks` print unknown stage ids verbatim (verified in
  `dashboard._task_view` / `cmd_tasks`), so no core file needs editing for them.
- **No duplicate agents.** The five "formats" are profiles/skills data, not
  agents; animation tasks are attributed to the existing `visual_agent` in the
  Video Production department (roster/availability/dashboard pick this up
  automatically because they group by agent name).
- **No second renderer for the documentary path.** `src/video.py` is untouched;
  the animation renderer is a separate, additive module used only by the
  animation pipeline, and it shells out to the same ffmpeg binary.
- **No paid anything, no public upload.** `src/upload.py` is not imported by
  the animation package; upload tests (`UPLOAD_ENABLED` unset → refuse) keep
  applying. External image/video APIs are optional adapters that must be bound
  explicitly; when absent the capability report says `unavailable` and the
  local path is used — never a fake success.
- **Accepted outputs are immutable.** Each animation run writes a new,
  versioned run directory; an accepted run is recorded in
  `animation/accepted.json` and QA/rework never rewrites its files (mirrors
  TaskStore's terminal-task rule).

## 4. Environment blockers identified up front (reported honestly)

- **No TTS available offline in this sandbox**: Kokoro weights live on
  Hugging Face (blocked), edge-tts needs Microsoft endpoints (blocked),
  system TTS engines are absent. The sample episode therefore renders with
  captions + repo-licensed music bed and records `narration.mode =
  "tts_unavailable"` as an explicit, QA-visible warning with this exact
  reason; narration **integration** (audio file + timings sidecar → scene
  alignment + karaoke ASS) is implemented and covered by tests with a clearly
  labelled fixture track, following the existing SimulatedAdapters
  "labelled tone, never called narration" precedent.
- `ffprobe` used here is the static 4.0.2 build; `ffmpeg` is 9.0.2. Both are
  free, open-source, and provisioned outside the repository (nothing added to
  `requirements.txt`).
