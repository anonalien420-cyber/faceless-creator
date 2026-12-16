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
    "music": "assets/music/lightless-dawn-kevin-macleod.ogg",
    "music_credit": "\"Lightless Dawn\" Kevin MacLeod (incompetech.com), CC BY 3.0", "cutouts": {"gear": "art/gear_cutout.png"},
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

- `kind`: `cartoon`, `photo`, `footage`, `title`, or `host` (full-screen host in the studio).
- `motion`: `push_in`, `pull_out`, `pan_left`, `pan_right`, `tilt_up`, `tilt_down`, `drift`, `still`.
- `fx`: `dust`, `bubbles`, `light_rays`, `stars`, `flicker`. `gear_overlay` adds the rotating gear cut-out.
- Photos whose shape doesn't fit the frame are shown matted on a blurred copy of themselves, not stretched or cropped.
- `crop`: optional `[x0, y0, x1, y1]` (fractions of the image) to frame part of a source, e.g. the portrait inside an engraving's margins. The `url` still points at the full original.
- Real media is downloaded from `url` at render time and cached in `data/explainer_cache/`.
  Do not commit large video files. Cartoon art is committed in `art/`.

## On-screen host (Archie)

Set `explainer.host` to put a 2D cartoon narrator on screen who tells the story:

```json
"host": {"pack": "assets/host/archie", "default_mode": "corner"}
```

- Every scene shows Archie in the bottom-right corner (`corner`). Photos shift
  left and shrink so he never covers the evidence, captions move left, and the
  credit line moves to the top-right.
- `visual.kind: "host"` makes a full-screen scene of Archie in his study
  (`assets/host/archie/studio.jpg`). Title cards never show him.
- Per scene, `"host": {"pose": "neutral" | "point" | "think" | "open"}`
  picks his gesture. `point` aims at the picture on the left. Add `"mode": "off"` to hide him.
- His lip-sync follows the scene's narration audio: the mouth opens and closes
  per syllable (closed, mid, wide, or a rounded "oo" on o/u/w words). He also
  blinks every few seconds, bobs gently while idle and pops in when his pose changes.
- Shorts (9:16) skip the corner host. Full-screen host scenes still render.
- Host lines that state no facts ("I'm Archie, let's dig in") can set
  `"aside": true` and skip `claim_ids`. The gate only allows asides of up to 20
  words with no numbers. Anything factual must cite a claim.

The pack is plain files, so it can be redrawn or swapped:
`pose_<name>.png` (768x1152 RGBA, same head position in every pose),
`mouth_mid/wide/oo.png` and `blink.png` patches with offsets in `host.json`.
Archie is an original AI-assisted character, not based on a real person.

## Music

`explainer.music` is any audio file; it loops to the video length. The renderer
measures it and levels it to `music_lufs` (default -24 LUFS) against narration at
-16 LUFS, ducks it a few dB under speech (sidechain, ratio 4), then masters the
whole mix to -14 LUFS with a linear two-pass loudnorm so the balance survives.
In practice the bed sits about 8-12 dB under the voice and comes up in pauses
and on the title card. Raise `music_lufs` (e.g. -21) for more music, lower it
for less.

Set `explainer.music_credit` whenever the track needs attribution; it is
written to `description.md`. The bundled track is "Lightless Dawn" by Kevin
MacLeod (CC BY 3.0, see `assets/music/LICENSE`). The old `deep-scan-bed.ogg`
is a near-silent drone (about -40 dB) and is no longer used by any episode.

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
