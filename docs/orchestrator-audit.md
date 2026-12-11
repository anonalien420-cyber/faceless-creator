# Deep Scan Master Orchestrator — pre-implementation audit

Audit performed 2026-12-09 on `ba103d1` before any change. Purpose: identify
what already exists, what is reusable, what is missing, and the implementation
plan. The orchestrator is **additive**: no existing module, workflow, config
key, ledger, or classification is removed or re-derived.

## 1. What exists (verified by reading the code)

| Existing capability | Module | How the orchestrator uses it |
| --- | --- | --- |
| Daily pipeline (trends → scripts → narrate → music → video → QA → upload) | `src/run.py` | **Left untouched** as the daily path. The orchestrator reuses the same stage modules it calls, not a fork of it. |
| Free research (Wikipedia REST + Wikidata, entity resolution) | `src/research.py` | Research Agent calls `research_topic()`. Not edited. |
| Sourced narrative script builder (facts verbatim, `facts_used` with sources, `needs_research`) | `src/script.py` (`build_narrative_script`, `build_history_*`, `drop_unverified`) | Scriptwriter Agent calls the builders; every `facts_used` entry becomes a ledger claim reference. |
| KNOWN / DEBATED / UNKNOWN tiers | `src/script.py`, `src/qa.py::check_accuracy`, `docs/content-policy.md` | Preserved verbatim; the ledger stores the same three tier names and never renames them. |
| Evidence/source model | `src/models.py::Source`, `script.normalize_sources`, `qa.sources_filled` / `_url_looks_valid` / `_normalized_description_sources` | Source normalisation and URL-shape checks are imported and reused rather than reimplemented. |
| Kokoro `bm_george` narration (locked, fails loudly) | `src/narrate.py` | Narration Agent calls `narrate.main()` on a per-project script file, so the locked voice + timings sidecar are unchanged. |
| Mellow history music bed + ducking + loudness | `src/music.py` | Edit/Sound Agent calls `music.main()` per clip. |
| Render, captions (karaoke `.ass`), citations, chapter cards | `src/video.py` | Edit/Sound Agent calls `build_video()`; caption timings come from `video.load_timings()`. |
| QA gate (ffprobe/ffmpeg checks, auto-fix, accuracy checklist, speech-rate) | `src/qa.py` | QC Agent calls `qa.run_qa()` and adds orchestrator-only checks (claim traceability, disclosure, caption sync). `qa.py` is not edited. |
| Thumbnails (truth-checked A/B) | `src/thumbnail.py` | Packaging Agent calls `generate_variants()`. |
| SEO/metadata | `src/seo.py` | Packaging Agent calls `build_entry()`. |
| Peak scheduling | `src/scheduler.py` | Publish-prep records the next peak window for the human. |
| Upload safety (`UPLOAD_ENABLED`, unlisted default, dry-run) | `src/upload.py` | Publish-prep only builds **dry-run plans**. The orchestrator never uploads. |
| Readiness report | `src/doctor.py` | The orchestrator reuses the same introspection style for capability checks. |
| State backup/quota | `src/ops.py` | Available to the orchestrator; not required. |
| Typed models | `src/models.py` | `Source`, `Script`, `Scene`, `Brand` reused where shapes match. |
| Unified CLI | `src/cli.py` | New `deepscan` subcommand registered here. |

## 2. Missing functionality (what this change adds)

1. **No central coordinator.** `run.py` is a linear script, not an agent
   system: no task assignment, no per-agent status, no retries beyond a
   single QA auto-fix, no pause/resume/cancel, no shared project context.
2. **No claim-level evidence ledger.** Sources exist per script, but there is
   no record per *claim* with tier, verification method, disputed state,
   human approval, or "where is this claim used".
3. **No human approval workflow for disputed claims.** QA blocks some accuracy
   shapes, but nothing tracks "this DEBATED claim needs an explicit human yes".
4. **No production status/dashboard.** `run_log.json` and
   `run_manifest.json` are per-run logs, not a live multi-project control
   panel, and there is no start/pause/resume/cancel control surface.
5. **No archive/timeline agents.** No source registry with provenance and
   access time, and no chronology/conflict detection across dated claims.
6. **No disclosure or caption-sync gate in code.** AI-history imagery
   disclosure and caption/narration sync are documented expectations, not
   checked artefacts.
7. **No pronunciation check.** Kokoro pronunciation is trusted as-is.

## 3. Reuse decision (no duplication)

Every stage adapter calls the existing public functions/entry points listed in
§1. The orchestrator adds *coordination, durable state, evidence gating, and a
control panel* — it does not re-implement research, scripting, narration,
music, rendering, QA, thumbnails, or upload planning.

## 4. Implementation plan (executed incrementally)

1. `src/orchestrator/contracts.py` — structured task/result/error/handoff
   contracts + validation (so a broken handoff fails loudly).
2. `src/orchestrator/bus.py` — append-only JSONL message bus (project context,
   errors, progress, approvals).
3. `src/orchestrator/project.py` — durable project store (atomic writes,
   status per stage, blockers, approvals, artefacts, resume-safe).
4. `src/orchestrator/ledger.py` — claim-level evidence ledger with
   KNOWN/DEBATED/UNKNOWN preserved, verification methods, dispute handling,
   human decisions, Markdown render.
5. `src/orchestrator/stages.py` — the 13-stage graph + per-stage output
   contracts + agent mapping.
6. `src/orchestrator/agents/*` — the 11 specialized agents.
7. `src/orchestrator/defaults.py` — adapters binding agents to the existing
   pipeline, plus a clearly-labelled simulation harness for tests/demos.
8. `src/orchestrator/orchestrator.py` — master orchestrator: assignment,
   retries, pause/resume/cancel, error reporting, no-fabrication guard.
9. `src/orchestrator/dashboard.py` + `dashboard.html` + `server.py` — control
   panel (stdlib HTTP server, 0.0.0.0, embeddable, no external assets).
10. `src/orchestrator/main.py` + `src/cli.py` — `faceless deepscan`.
11. Tests, docs, changelog.

## 5. Centralized collaboration layer (audit first, then additive)

Audited before writing: `registry` already registered agents and workflows,
`orchestrator._run_stage` already routed tasks and retried recoverable
failures, `bus` already logged messages, and `dashboard.py` already rendered
status. What was genuinely missing:

| Requirement | Before | Now |
| --- | --- | --- |
| Departments | none | `departments.py`: 5 departments; roster read from the live registry, so an agent can never be claimed unless registered; `unassigned_agents()` surfaces gaps |
| Reporting lines | none | `reporting_line()`: every agent reports to the Executive Orchestrator; department leads are named for in-department revisions |
| Structured task message | 6 fields (id/stage/agent/project/attempt/payload) | all 10 required fields: task id, sender, recipient, project id, instructions, required input, expected output, priority, status, result — validated by `validate_task` |
| Persistent task tracking | stage-level only | `tasks.py` `TaskStore`: JSON store, status lifecycle, immutable history per task, completed tasks cannot be rewritten |
| Dependencies | implicit stage order only | explicit `depends_on` edges + `ready()`; fresh tasks depend only on completed work; `dependencies()` feeds the dashboard |
| Availability | none | `availability()` derived from real active/blocked task load, not a guess |
| Output validation | `validate_result` (shape) | plus `output_valid` per task; a rejected output is recorded, never deleted |
| Script revision | none | `collaboration.request_script_revision()` (Creative Director only) creates a NEW task that the next run adopts; the old script is never overwritten |
| QC rework | none | `collaboration.return_for_rework()` resets the named stage and queues a rework task carrying the findings |
| Analytics feedback | none | `collaboration.send_analytics_feedback()` writes a `feedback` bus message; it never approves a topic or edits a score |
| Dashboard | agents, stages, ledger | + departments, per-agent availability, task table, dependency graph, communication history, one list of human approvals; same data in `render_text` and the HTML panel |
| CLI | start/status/approve/dashboard | + `departments`, `tasks`, `revise`, `rework`, `feedback`, `produce` |

Workflow mapping (brief → code): Topic Hunter owns stage `trend_scout` (the
older Trend Scout agent is superseded and not registered); the Evidence Auditor
owns two separate stages (`evidence`, `script_review`) so nothing loops back
into a finished stage; Quality Control returns work rather than re-rendering;
Publishing Team = the Packaging/SEO agent plus the human approval gate. The
handoff graph stays acyclic (`hand_to` always points forward) and a test
enforces it.

Not changed: `run.py`, the daily pipeline, the renderer, research, QA, SEO,
upload. The collaboration layer coordinates; it does not re-implement.

Known constraints (unchanged): this sandbox blocks outbound HTTPS except
GitHub/PyPI, so live research/topic collection cannot be demonstrated here —
the Research Agent reports "no sourced facts" honestly rather than inventing
any. `YT_API_KEY` is optional (free) for live YouTube trends.

## 6. Stabilization audit (2026-12-09) — what was wrong, what was fixed

This section records defects found **after** the collaboration layer shipped,
because they were real and a reviewer must be able to see them.

### 6.1 Simulation was not isolated (real bug)

The claim "simulation mode never touches the network" was **false**. The
Research Agent imported `src.orchestrator.providers` and called `collect()`
itself; the Topic Hunter called `src.trends.collect_for_niche` and opened RSS
sockets directly. `SimulatedAdapters` only replaced the *first* layer
(Wikipedia), so a "simulated" run still reached live APIs.

**Fix.** Every network path now goes through the bound adapter —
`collect_providers`, `collect_trends`, `collect_news`, `niche_list`.
`RealAdapters` owns the live calls; `SimulatedAdapters` answers offline.
`src/orchestrator/agents/trend_scout_agent.py` (superseded, unregistered) was
deleted because it kept a direct `src.trends` import.

**Proof.** `tests/test_simulation_isolation.py` (9 tests) booby-traps
`providers.fetch_json` and `urllib.request.urlopen` to raise, then requires a
full documentary run and a full discovery run to complete; and statically
forbids the agent package from importing `urllib.request`, `requests`,
`http.client`, `socket`, `src.orchestrator.providers`, `src.research` or
`src.trends`.

### 6.2 Three providers were silently broken

| Provider | Observed | Was reported as | Now |
| --- | --- | --- | --- |
| `met_museum` | HTTP 410 Gone | "0 records" | `disabled` with reason, out of `DEFAULT_PROVIDERS`; re-enable with `FACELESS_ENABLE_MET_API=1` |
| `europeana` | HTTP 401 | "0 records" | raises `ProviderUnavailable` naming `EUROPEANA_API_KEY` + the 401 |
| `smithsonian` | auth error | "0 records" (sent `api_key=` empty) | raises `ProviderUnavailable` naming `SI_API_KEY` / `DATA_GOV_API_KEY` |

`providers.capability_report()` classifies every provider `ok` / `needs_key` /
`disabled`; `python -m src.orchestrator.main providers` prints it. A failing
provider lands in `unavailable` with its reason and is **never** counted as a
successful zero. `tests/test_provider_capabilities.py` (13 tests) covers this.

### 6.3 The direct-topic double entry

Because the simulated collector returned no entries, a latent bug was hidden:
a human-supplied direct topic was added by `discover(pin=...)` *and* again by
`_rank`, so it appeared twice on the shortlist. Fixed by only synthesising the
card when it is genuinely absent.

### 6.4 Claims corrected

- "344 tests pass" → the suite is now **375 tests, 0 failures, 6 skips**
  (skips: 4 kokoro TTS, 1 Pillow, 1 opt-in live e2e).
- "Phase 0 P1–P7" → **P6 and P7 were never defined or built.** They are now
  defined with measurable criteria in `docs/phase-plan.md`: P6 is **DONE**,
  P7 is **PARTIAL / open** (the live chain cannot run here).
- "Europeana and Wikimedia Commons are free (`EUROPEANA_API_KEY` is optional)"
  → Europeana **requires** the key; it returns 401 without one.
- "No paid services, no mandatory keys" → still true, but a free key IS
  mandatory to use Smithsonian or Europeana. Every other provider works keyless.

### 6.5 End-to-end acceptance

`tests/test_e2e_acceptance.py` proves the orchestrator chain end to end:
the offline chain renders a real MP4 (1080×1920, valid `ftyp`), writes a QA
report, and populates departments and the task store with all ten contract
fields per task; `publish_prep` produces a `dry_run` plan with `public=False`
that a simulation can never clear. Each agent's adapter call is asserted
individually, so "connected" means *called*, not merely *available*.

## 7. Merge with PR #20 (main @ 0bcf380), 2026-12-11

PR #20 (`deepscan/production-fixes`) merged to main as `0bcf380` while this
branch was open. The merge was clean at the file level — PR #20 changed 32
files and PR #21 changed 49, with **zero direct overlap** — but a clean merge
hid three silent losses that only a content check could find:

| Loss | Why it happened | Repair |
| --- | --- | --- |
| `faceless deepscan` CLI entry vanished from `src/cli.py` | PR #20 never touched `cli.py`, so git kept main's unmodified version and dropped PR #21's *additive* line with no conflict marker | Entry restored; a regression test now asserts it exists |
| `data/run_outputs_manifest.json` dropped from the CI artifact uploads | `.github/workflows/daily.yml` was rewritten by PR #20 (artifact blocks consolidated 3 → 2) and the manifest paths went with the old blocks | Restored to both remaining uploads, so the retention/checksum proof is still published |
| PR #21's `script_review_required` assertion contradicted main | PR #20 deliberately flipped `config.yaml` to `script_review_required: true` | **No repair — main wins.** `config.yaml` and its test now agree on `true`; PR #21's `assertFalse` was obsolete |

The lesson is recorded in the test suite: `CliSurfaceTests` asserts the
`deepscan` command is registered and that every documented orchestrator
subcommand is in `HANDLERS`. `test_commands_map_to_importable_modules` could
never catch this class of loss because it only iterates what is *present*.

`HANDLERS` was lifted from a local dict inside `main()` to a module-level table
so the dispatch surface is introspectable by that test.

Both PRs' functionality is verified present after the merge: PR #20's
`archival.py` / `episode.py` / `credits.py` / `pronounce.py` / episode schema /
music bed and the reworked video-narrate-upload path; PR #21's whole
`src/orchestrator` package, `run_outputs`, and the stabilization work.
