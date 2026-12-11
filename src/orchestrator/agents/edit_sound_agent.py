"""Video Editing & Sound Agent.

Role: mix the music bed under the narration, stitch scene clips into the
complete video, and burn in subtitles synchronized to the narration.

It calls the existing modules rather than re-implementing ffmpeg graphs:
- `src/music.py` — royalty-free bed selection, sidechain ducking, loudness.
- `src/video.py::build_video` — scene clips, crossfades, karaoke captions
  driven by the narration's word timings (the `.timings.json` sidecar), and
  the disclosure lower-third when the creative plan requires one.

The caption/narration sync claim is verified later by QC against the same
timings sidecar this stage consumes.
"""

from __future__ import annotations

import os

from src.orchestrator.agents.base import Agent


class EditSoundAgent(Agent):
    name = "edit_sound_agent"
    role = "Video Editing & Sound Agent"
    stages = ("edit_sound",)

    def run_edit_sound(self, task, context):
        narration = task["payload"].get("narration") or {}
        script = task["payload"].get("script") or {}
        visuals = task["payload"].get("visuals") or {}
        creative = task["payload"].get("creative") or {}
        audio = narration.get("audio", "")
        if not audio or not os.path.exists(audio):
            return self.failure(task, "no_narration",
                               "editing needs the narration audio, and it is missing")

        # 1) Music bed + mix (existing module; never the copyrighted trend song).
        mix = self.adapter("music")
        mixed = mix(audio, context) or {}
        mixed_audio = mixed.get("audio", audio)
        music_kind = mixed.get("kind", "none")
        if not mixed_audio or not os.path.exists(mixed_audio):
            return self.failure(task, "music_mix_failed",
                               "the music/mix step produced no playable audio",
                               detail=str(mixed))

        # 2) Stitch + subtitles (existing renderer, per-scene visuals).
        render = self.adapter("render")
        # Visuals is authoritative: it knows whether AI/generated assets were
        # actually used. The creative plan is only the fallback.
        disclose = bool(visuals.get("disclosure_required")
                        or creative.get("disclosure_required"))
        disclose_text = (visuals.get("disclosure_text")
                         or creative.get("disclosure_text") or "")
        rendered = render(script, mixed_audio, visuals, context,
                          disclosure=disclose,
                          disclosure_text=disclose_text) or {}
        video = rendered.get("video", "")
        if not video or not os.path.exists(video):
            return self.failure(task, "render_failed",
                               "the renderer produced no video file",
                               hint="run `faceless deepscan doctor` (ffmpeg?)",
                               detail=str(rendered))
        captions = rendered.get("captions", video + ".ass")
        timings = rendered.get("timings", "")
        subtitles = {
            "captions_path": captions,
            "captions_present": os.path.exists(captions),
            "source": "narration word timings (karaoke)" if timings else
                      "evenly timed fallback",
            "timings_path": timings,
        }
        outputs = {"videos": {
            "video": video,
            "audio": mixed_audio,
            "captions": captions,
            "timings": timings,
            "music": {"kind": music_kind, "detail": mixed.get("detail", "")},
            "subtitles": subtitles,
            "staged_clips": len(visuals.get("assets") or []),
        }}
        summary = (f"rendered {os.path.basename(video)} with "
                   f"{music_kind.replace('_', ' ')} track and "
                   f"{'synced' if timings else 'fallback'} subtitles")
        warnings = []
        if music_kind in ("none", "fallback_silent"):
            warnings.append("no royalty-free music bed available (config "
                            "music_library is placeholders) — shipped narration-only, "
                            "mastered to target loudness")
        return self.result(task, summary=summary, outputs=outputs,
                           artifacts=[video], warnings=warnings,
                           next_stage="packaging")
