# Explainer videos: 2D cartoon + real footage, fact-gated

`src/explainer.py` renders the channel's flagship format: a narrated history
explainer that cuts between original 2D cartoon illustrations and real,
licensed archival photos and footage. It replaces the auto-trend long-form
path, which researched the wrong Wikipedia article (for example, "cover-up
tattoos" for a pyramid video), narrated filler over unrelated stock, and still
passed QA.

```bash
python -m src.explainer episodes/antikythera-mechanism --check    # gate only
python -m src.explainer episodes/antikythera-mechanism            # full render
python -m src.explainer episodes/antikythera-mechanism --scenes 1-4 --out /tmp/proof
```

Outputs go to `data/explainer/<id>/`: the MP4 (1920x1080, 30 fps, H.264
CRF 18, AAC, -14 LUFS), an `.srt`, a `description.md` with every source URL
and media credit, and `explainer_report.json`.

## How "100% factual" is enforced

Software cannot guarantee truth. What it can do is refuse to render anything
that has not been sourced and approved. The gate blocks the render when:

- `audit.research_approved` or `audit.script_approved` is not `true`.
  A human flips these after checking every claim against its sources.
- A narrated scene has no `claim_ids`, or cites a claim that doesn't exist.
- A claim has no source URL, or a KNOWN claim cites only lead sources
  (Wikipedia, Wikidata, YouTube, Reddit, blogs). Those are leads, not evidence.
- A DEBATED or UNKNOWN claim is narrated without hedging ("may", "points to",
  "remains unknown", and so on).
- A real photo or clip has no allowed licence (public domain, CC0, CC BY,
  CC BY-SA, or the Pexels/Pixabay licence), no credit, or no source page.
  NC and ND licences are rejected.
- A cartoon doesn't declare `ai_generated` or `original_art`.

Cartoons illustrate sourced narration; they are never evidence. Every
cartoon scene is labelled ILLUSTRATION on screen (or a stronger label, such as
ILLUSTRATIVE RECONSTRUCTION). Real media carries a PHOTO or FOOTAGE chip plus
a credit line.

## Package format (`episodes/<id>/episode.json`)

```json
{
  "research": {"claims": [
    {"id": "c11", "classification": "KNOWN", "text": "...",
     "sources": [{"title": "...", "url": "https://www.nature.com/articles/nature05357", "publisher": "Nature"}]}
  ]},
  "audit": {"research_approved": true, "script_approved": true},
  "explainer": {
    "title": "...", "voice": "bm_george", "speed": 0.92,
    "music": "assets/music/deep-scan-bed.ogg", "cutouts": {"gear": "art/gear_cutout.png"},
    "scenes": [
      {"id": "s11", "narration": "...", "claim_ids": ["c11"], "lower_third": "Saros dial",
       "visual": {"kind": "cartoon", "file": "art/c06_eclipse.jpg", "ai_generated": true,
                  "motion": "push_in", "fx": ["stars"]}},
      {"id": "s12", "narration": "...", "claim_ids": ["c12"],
       "visual": {"kind": "footage", "url": "https://upload.wikimedia.org/...ogv",
                  "source_page": "https://commons.wikimedia.org/wiki/File:...",
                  "license": "CC BY 4.0", "credit": "Freeth et al. 2021", "start": 13}}
    ]}
}
```

- `kind`: `cartoon`, `photo`, `footage`, or `title`.
- `motion`: `push_in`, `pull_out`, `pan_left`, `pan_right`, `tilt_up`, `tilt_down`, `drift`, `still`.
- `fx`: `dust`, `bubbles`, `light_rays`, `stars`, `flicker`. `gear_overlay` adds the rotating gear cut-out.
- Photos whose shape doesn't fit the frame are shown matted on a blurred copy of themselves, not stretched or cropped.
- Real media is downloaded from `url` at render time and cached in `data/explainer_cache/`.
  Do not commit large video files. Cartoon art is committed in `art/`.

## Making the cartoon art

Cartoons are made when the episode is written, not in CI, because generating
consistent premium illustrations needs an image model. Keep one style prompt
per channel so every episode matches:

> Premium hand-drawn 2D cartoon illustration, confident ink linework, gouache
> texture, subtle paper grain, cinematic lighting. Palette: Aegean teal, deep
> navy, warm ochre, bronze, verdigris, cream. 16:9, no text, no letters, no logos.

Illustrate only what the narration states. If a detail is unknown (a face,
a workshop, a city), keep it generic or silhouetted.

## Daily workflow

`.github/workflows/daily.yml` renders the first id in `episodes/queue.txt`.
Remove an id once it's published. The `ideas` dispatch mode runs the old
trend pipeline with `--skip-video`, so it only proposes topics.

## Vertical archive-print style (free, offline)

`explainer.style: "archive_print"` with `format: "short"` renders the approved
painted cartoon setting, cream photo print, bold highlighted headline and the
same recurring host. Classic long/short packages keep the existing renderer.
Each scene keeps its **genuine historical photo** in `visual` with the existing
credit, licence and source-page fields. No historical image is generated or
repainted. The print's attribution strip is static and reserved: neither the
host nor captions can cover it. `visual.crop` is an optional fractional
`[left, top, right, bottom]`; `print_angle` accepts -4 to 4 degrees.

See `episodes/antikythera-vertical/episode.json` for a complete reusable example:

```json
{
  "headline": "Only *82 fragments* survive",
  "visual": {
    "kind": "photo", "file": "media/photo.jpg",
    "source_page": "https://commons.wikimedia.org/wiki/File:Example.jpg",
    "credit": "Photographer", "license": "CC BY-SA 4.0"
  },
  "illustration": {
    "background": {"file": "art/painted.png", "ai_generated": true},
    "host": {"file": "art/host/rig.json", "ai_generated": true}
  }
}
```

Star pairs highlight headline words. Keep headlines to three short lines.
Narration and `claim_ids` remain mandatory for spoken facts, including headline
claims. The AI-art disclosure is burned in separately from **REAL PHOTO**.

### Animated narrator

The bundled six-pose host rig is pre-made art, not a render-time API call.
Word times from Kokoro drive approximate mouth shapes, closed-mouth pauses,
pose changes every six words, blinks, head nods and body movement. This is
word-timed cartoon lip motion, not phoneme-accurate facial capture.
Optional scene `host_cues: [{"word": 0, "pose": "look"}, {"word": 6, "pose": "point"}]`
lets an episode change gestures on spoken-word indices.
Rig JSON contains `canvas`, `order` and `poses`; each pose specifies a local
RGBA `file` and pixel coordinates for `face`, `eyes`, `mouth` and `neck`.
New episodes can reuse the rig without generating any new assets.

### Free voice settings

The new vertical example defaults to free Kokoro `af_heart` at speed `0.92`.
To try Michael, change only `explainer.narrator.voice` to `am_michael` in its
episode.json. The original long Antikythera episode keeps its explicit
`bm_george` setting unchanged. Change free voices in
`config.yaml`:

```yaml
explainer_narration:
  engine: kokoro
  voice: af_heart
  speed: 0.92
```

Override per episode with `explainer.narrator: {"voice": "af_heart", "speed": 0.92}`,
or use `--voice af_heart --speed 0.92`. Existing episode `voice`, `speed` and
`voice_engine` settings are still supported. CLI wins over episode, then config.
Only free `kokoro` and legacy `edge` engines are selectable by this renderer.
No ElevenLabs secret or paid image service is needed. A missing Kokoro install
fails clearly rather than substituting another voice. The voice and speed are
recorded in `explainer_report.json` and are part of the narration cache key.

### Honest previews, not publication approval

The Antikythera vertical example is **not human approved and not queued**.
An ordinary render/check refuses it. For review only:

```bash
python -m src.explainer episodes/antikythera-vertical --preview --check
python -m src.explainer episodes/antikythera-vertical --preview --out /tmp/antikythera-preview
```

`--preview` waives only the two human-approval flags; claims, hedging, attribution
and licences are still checked. Every rendered frame carries a conspicuous
`PREVIEW - NOT HUMAN APPROVED` banner, and the report records `preview: true`,
`human_approved: false`. This command never uploads anything. Human review is
still required before changing the approval flags or adding a package to a queue.
