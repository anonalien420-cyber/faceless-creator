# Deep Scan phase plan — P0 … P7, with measurable acceptance criteria

This document exists because the PR that carried P1–P5 was titled
"… (+ Phase 0 P1–P7)" while **P6 and P7 were never defined and never built.**
A phase is not "done" because work happened near it; each phase below states
its deliverables and the exact, checkable condition that marks it complete.

Status legend: **DONE** (criteria met and measured), **PARTIAL** (code shipped,
criteria not yet all met), **NOT STARTED**.

---

## P0 — Foundations (shared plumbing)

**Deliverables:** project/state model (`src/orchestrator/project.py`), agent
registry + stage specs, structured message bus, evidence ledger, run-output
retention, dashboard state builder.

**Acceptance criteria**

1. `python -m src.orchestrator.main departments` lists every registered agent
   with a department; `unassigned_agents()` returns `[]`.
2. Every stage in `STAGES` resolves to a registered agent class.
3. `run_outputs` writes a manifest and refuses a run whose artefacts are
   missing or smaller than 1024 bytes.
4. The full unit suite passes with ruff clean.

**Status: DONE.** `tests/test_orchestrator.py`,
`tests/test_run_outputs.py`, `tests/test_collaboration.py`;
`unassigned_agents()` is asserted empty.

---

## P1 — Persistent task tracking

**Deliverables:** `src/orchestrator/tasks.py` (`TaskStore`), the 10-field task
contract, the status lifecycle, immutable history, `ready()` / `dependencies()`.

**Acceptance criteria**

1. A task addressed to its own sender, or with an unknown priority/status, is
   rejected by `validate_task`.
2. A completed task cannot be rewritten (`PermissionError`), and the rejection
   is recorded rather than swallowed.
3. `ready()` never returns a task whose dependency is not `completed`.
4. Task history survives a process restart (atomic JSON, re-read from disk).

**Status: DONE** — `tests/test_collaboration.py::TaskStoreTests` (4 criteria,
one test each).

---

## P2 — Departments and reporting lines

**Deliverables:** `src/orchestrator/departments.py` — the five departments,
reporting lines, availability.

**Acceptance criteria**

1. All five required departments exist with the required names.
2. Every registered agent belongs to exactly one department.
3. The roster is read from the live registry, so a department cannot list an
   agent that is not registered (`test_the_roster_cannot_claim_an_unregistered_agent`).
4. `availability()` is derived from real task load, not a static guess.

**Status: DONE** — `tests/test_collaboration.py::DepartmentTests`.

---

## P3 — Collaboration workflow and handoffs

**Deliverables:** `collaboration.py` (revision / rework / feedback edges),
`script_review` stage, auditor two-pass behaviour, handoff registry.

**Acceptance criteria**

1. The workflow order Topic Hunter → … → Publishing is encoded in `STAGES` and
   asserted in order by a test.
2. A revision request queues a NEW task that the next run adopts; the previous
   script is not overwritten, and adoption completes the *same* task id.
3. `return_for_rework` only accepts the permitted stages and senders.
4. `send_analytics_feedback` writes a `feedback` message and **never** edits a
   topic score or approves a topic.
5. Evidence approval precedes script production structurally (dependency edge).

**Status: DONE** — `tests/test_collaboration.py::*Revision*`, `*Rework*`,
`*Feedback*`, `WorkflowOrderTests`.

---

## P4 — Production integration (video / narration / QA)

**Deliverables:** `production.py`, the simulated renderer path, QA gate wiring.

**Acceptance criteria**

1. A simulated documentary project renders a real MP4 (≥1024 bytes, `ftyp`
   box) at 1080×1920 and passes QA 16/16.
2. QA failure returns the production task for rework rather than marking it
   complete.
3. `edit_sound`, `narration`, `visuals` reach the renderer through adapters.

**Status: DONE** — `tests/test_production_manager.py`; the simulated
end-to-end run (below) renders 1080×1920 and passes 16/16.

---

## P5 — Evidence discipline (leads vs. facts)

**Deliverables:** provider layer with `lead_only` marking, the Evidence
Auditor's `KNOWN`/`DEBATED` rule, the archive source rule.

**Acceptance criteria**

1. A community-written or institutional-metadata record is marked
   `lead_only=True` with a `lead_reason`, and cannot alone establish a `KNOWN`
   claim.
2. A gate that is not human-approved blocks `evidence`; approving it lets the
   stage complete.
3. Every fact carries a citable source URL or is reported as unsourced.

**Status: DONE** for the rule itself — `tests/test_orchestrator.py`
(`ResearchProviderTests`, evidence gate tests). **But** four of the seven
providers could not actually deliver records (see P6).

---

## P6 — Runtime hardening: simulation isolation, provider integrity, honest reporting

**Why it exists:** this PR shipped a real defect. The Research Agent imported
`src.orchestrator.providers` and called `collect()` itself, so a *simulation*
still opened sockets to live APIs. Three provider integrations were also
silently broken (Met 410, Europeana 401, Smithsonian missing key), and each
failure looked identical to "no results". A PR body claimed 344 passing tests
and "P1–P7" while these were true.

**Deliverables**

1. **Adapter indirection for every network path.** Agents may only reach the
   network through the bound adapter (`collect_providers`, `collect_trends`,
   `collect_news`, `niche_list`); `RealAdapters` owns the live calls,
   `SimulatedAdapters` answers offline.
2. **A static guard.** No module under `src/orchestrator/agents/` may import
   `urllib.request`, `requests`, `http.client`, `socket`, or the live collector
   modules `src.orchestrator.providers` / `src.research` / `src.trends`.
3. **A dynamic guard.** With `providers.fetch_json` and
   `urllib.request.urlopen` replaced by functions that raise, a full
   documentary run and a full discovery run must still complete.
4. **Provider integrity.** Every provider is classified `ok` / `needs_key` /
   `disabled` by `providers.capability_report()`; a broken provider reports its
   reason in `unavailable` and is never reported as a successful zero.
5. **Honest simulation status.** Simulation output states, per source, that no
   live collector was called.

**Measurable acceptance criteria**

| # | Criterion | Measured by |
| --- | --- | --- |
| 1 | A simulated documentary run completes with the network booby-trapped | `test_a_full_documentary_run_makes_no_network_call` |
| 2 | A simulated discovery run completes with the network booby-trapped | `test_a_discovery_run_makes_no_network_call` |
| 3 | Zero agent modules import a network or live-collector module | `test_no_agent_imports_a_live_collector_to_call_it` |
| 4 | The simulated harness answers all four network hooks offline | `test_the_real_adapters_own_the_network_hooks` |
| 5 | Met Museum is reported `disabled` with the HTTP 410 reason and is absent from `DEFAULT_PROVIDERS` | `test_the_met_is_disabled_with_a_reason_and_out_of_defaults` |
| 6 | Europeana and Smithsonian report `needs_key` when the key is absent, `ok` when set, and never call the network without it | `test_key_gated_providers_report_needs_key_not_silent_zero`, `test_europeana_refuses_without_a_key_and_says_401`, `test_smithsonian_refuses_without_a_key` |
| 7 | A failing provider appears in `unavailable` with its reason, never in `counts` | `test_collect_records_the_reason_per_provider` |
| 8 | The full suite passes and ruff is clean | `unittest discover` + `ruff check` |

**Status: DONE** — `tests/test_simulation_isolation.py` (9 tests) and
`tests/test_provider_capabilities.py` (13 tests) encode every row above.

---

## P7 — Live end-to-end acceptance and upload dry run

**Why it exists:** every run proven so far is either simulated or partially
mocked. Nobody has demonstrated the *real* chain — live topic collection, live
research, real render, real SEO, then a **dry-run** of the uploader — producing
a publishable artefact from the current code. Until that exists, "production
ready" is a claim, not a result.

**Deliverables**

1. `tests/test_e2e_acceptance.py::LiveEndToEndTests` — one test that runs the
   orchestrator with `RealAdapters` through `publish_prep`, asserting a
   rendered MP4, a QA report, an SEO metadata file, and a non-empty review
   queue. Skipped (visibly, with the reason) when egress or `YT_API_KEY` is
   unavailable, never silently passed.
2. `tests/test_e2e_acceptance.py::OfflineEndToEndTests` — the same orchestrated
   chain with the simulated adapters, always runnable, proving the *wiring*
   works even where the network does not.
3. Upload **dry run** in `publish_prep`: the publish plan is built by
   `src.upload.plan` and recorded with `mode="dry_run"`, `public=False`,
   `unlisted_default=True`, `requires_human_approval=True`. Verified present in
   `MasterOrchestrator._run_publish_prep`.
4. A recorded, dated evidence file (`docs/p7-acceptance.md`) with the command,
   the environment, and the observed artefact sizes.

**Measurable acceptance criteria**

| # | Criterion | Threshold |
| --- | --- | --- |
| 1 | The offline orchestrated chain reaches `publish_prep` | `completed` or `awaiting_human`, never `failed` |
| 2 | A real MP4 exists at 1080×1920 | ≥ 1024 bytes and an `ftyp` box |
| 3 | QA reports 16/16 | zero failing checks |
| 4 | SEO metadata + review queue exist and are non-empty | both files valid JSON |
| 5 | The uploader runs in dry-run mode and records a result | no publication side effect |
| 6 | The live chain is attempted and its outcome recorded honestly | pass **or** a documented blocker (egress / missing key) |

**Status: PARTIAL — criteria 1–5 met, criterion 6 OPEN.**

`tests/test_e2e_acceptance.py::OfflineEndToEndTests` (3 tests) proves criteria
1–4 against the real orchestrator: a real MP4 (1080×1920, valid `ftyp`), a QA
report with 16 passing checks, valid SEO metadata and a non-empty review queue,
plus a populated task store where every task carries the ten contract fields.
Criterion 5 is met by the dry run described in deliverable 3.

Criterion 6 — the **live** chain — cannot be executed in this sandbox: outbound
HTTPS is blocked (only GitHub/PyPI are reachable). `LiveEndToEndTests` is
therefore opt-in behind `FACELESS_LIVE_E2E=1` and **skips visibly** with that
reason; it never reports a pass. P7 is therefore **open**, and this PR must not
claim it.

**What unblocks it:** run `FACELESS_LIVE_E2E=1 python -m unittest
tests.test_e2e_acceptance.LiveEndToEndTests` on a machine with egress and (for
the YouTube trend path) a free `YT_API_KEY`, then record the command, date,
environment and observed artefact sizes in `docs/p7-acceptance.md`.
