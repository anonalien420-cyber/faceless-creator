# Antikythera vertical style preview

Not human approved, not queued, not for publication.
Claims and photo attribution were reused from `../antikythera-mechanism/episode.json`.
The local photo bytes are the genuine archive files supplied for the approved look;
only framing/resampling occurs, never AI repainting.
The background and host sprites are pre-made AI-assisted cartoon illustrations.
No image generation service or paid narration runs at render time.

Render for review:
```
python -m src.explainer episodes/antikythera-vertical --preview
```
Set `explainer.narrator.voice` (`af_heart`, or `am_michael` for Michael) and `speed` in episode.json
to override the free config defaults. The original long episode is unchanged.
The animated host uses the same character with mouthless rig poses for word-timed
lip shapes, blinks, pose changes and head/body movement; animation is for review.
