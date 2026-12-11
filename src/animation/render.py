"""No-cost local renderer for storyboard-driven animation.

One renderer, zero paid services: every scene is drawn from its generated
PNG plate with ffmpeg (the system dependency the repository already
requires), given the camera/motion instruction from the storyboard, with the
scene title — and the reconstruction label for illustrative scenes — burned
in via drawtext (text files, reusing ``src/video.py``'s escaping helpers so
apostrophes cannot abort a render).

Failures are loud: a non-zero ffmpeg exit raises ``RenderError`` with the
stderr tail. Success is only reported after the file exists, carries a valid
``ftyp`` box, and (for the finished cut) probes to the storyboard duration.
"""

from __future__ import annotations

import os
import shutil
import subprocess

from src.animation.capabilities import font_path
from src.video import _drawtext_path, _write_drawtext_file

CRF = "26"
PRESET = "veryfast"


class RenderError(RuntimeError):
    """The local renderer could not produce a valid output."""


def _require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise RenderError(
            f"missing capability: {tool} is not on PATH (install the free "
            "system package; see `deepscan animate --capabilities`)")
    return path


def _run(cmd: list[str], *, cwd: str = "") -> str:
    completed = subprocess.run(cmd, cwd=cwd or None, capture_output=True,
                               text=True, check=False)
    if completed.returncode != 0:
        raise RenderError(
            f"ffmpeg exited {completed.returncode}: "
            f"{(completed.stderr or completed.stdout or '')[-1200:]}")
    return completed.stderr or ""


def _zoompan(camera: str, motion: str, frames: int, fps: int,
             width: int, height: int) -> str:
    """Turn the storyboard's camera/motion instruction into a zoompan filter.

    Every value in the profile vocabularies maps to a real, bounded movement;
    unknown values degrade to a static frame rather than a broken filter.
    """
    instruction = camera or motion or "static"
    frames = max(1, int(frames))
    center_x = "iw/2-(iw/zoom/2)"
    center_y = "ih/2-(ih/zoom/2)"
    if instruction in ("slow_zoom_in", "push_in_on_evidence", "reveal_diagram"):
        expr = "min(1+0.0008*on,1.18)"
    elif instruction in ("slow_zoom_out",):
        expr = "max(1.18-0.0008*on,1.0)"
    elif instruction in ("pan_left", "period_pan"):
        expr = "1.18"
        center_x = f"(iw-iw/zoom)*(1-on/{frames})"
    elif instruction in ("pan_right", "follow_action"):
        expr = "1.18"
        center_x = f"(iw-iw/zoom)*(on/{frames})"
    elif instruction in ("rise",):
        expr = "1.12"
        center_y = f"(ih-ih/zoom)*(1-on/{frames})"
    else:  # static
        expr = "1.0"
    return (f"zoompan=z='{expr}':d={frames}:x='{center_x}':y='{center_y}'"
            f":s={width}x{height}:fps={fps}")


def render_scene(scene: dict, storyboard: dict, out_path: str,
                 *, workdir: str = "") -> str:
    """Render one scene to an MP4 using its first asset as the plate."""
    ffmpeg = _require("ffmpeg")
    assets = scene.get("assets") or []
    if not assets:
        raise RenderError(f"{scene['scene_id']} has no assets to render")
    # Absolute: ffmpeg runs with cwd=workdir, so a repo-relative path stored
    # in the storyboard would resolve against the wrong directory.
    out_path = os.path.abspath(out_path)
    plate = os.path.abspath(assets[0].get("path", ""))
    if not os.path.exists(plate):
        raise RenderError(
            f"{scene['scene_id']} asset missing on disk: {plate}")

    output = storyboard["output"]
    width, height, fps = int(output["width"]), int(output["height"]), int(output["fps"])
    duration = float(scene["duration_seconds"])
    frames = max(1, int(round(duration * fps)))
    workdir = os.path.abspath(workdir or os.path.dirname(out_path) or ".")
    os.makedirs(workdir, exist_ok=True)

    filters = [
        f"scale={width}:{height}",
        _zoompan(scene["visual"].get("camera", ""),
                 scene["visual"].get("motion", ""), frames, fps, width, height),
        "format=yuv420p",
    ]
    font = font_path()
    title_path = _write_drawtext_file(workdir, f"{scene['scene_id']}-title",
                                      scene.get("title") or scene["scene_id"])
    title_font = f":fontfile={font}" if font else ""
    filters.append(
        f"drawtext=textfile={_drawtext_path(title_path)}{title_font}"
        f":fontsize={max(24, width // 24)}:fontcolor=white"
        f":x=(w-text_w)/2:y={height // 14}"
        f":box=1:boxcolor=black@0.35:boxborderw=12")
    if scene.get("illustrative"):
        label = scene.get("uncertainty_label") or "ILLUSTRATIVE RECONSTRUCTION"
        label_path = _write_drawtext_file(workdir,
                                          f"{scene['scene_id']}-label", label)
        filters.append(
            f"drawtext=textfile={_drawtext_path(label_path)}{title_font}"
            f":fontsize={max(18, width // 44)}:fontcolor=0xFFD166"
            f":x=(w-text_w)/2:y=h-{height // 12}"
            f":box=1:boxcolor=black@0.55:boxborderw=10")

    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-i", plate,
        "-vf", ",".join(filters),
        "-frames:v", str(frames),
        "-t", f"{duration:.3f}",
        "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
        "-pix_fmt", "yuv420p",
        out_path,
    ]
    _run(cmd, cwd=workdir)
    if not is_valid_mp4(out_path):
        raise RenderError(f"{scene['scene_id']} did not produce a valid MP4")
    return out_path


def concat_scenes(scene_paths: list[str], out_path: str, *, workdir: str) -> str:
    """Concatenate rendered scenes (identical encode params) with ffmpeg."""
    ffmpeg = _require("ffmpeg")
    if not scene_paths:
        raise RenderError("no scene clips to concatenate")
    out_path = os.path.abspath(out_path)
    scene_paths = [os.path.abspath(p) for p in scene_paths]
    workdir = os.path.abspath(workdir)
    list_path = os.path.join(workdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as fh:
        for path in scene_paths:
            # The concat demuxer treats single quotes specially; paths live
            # in our mkdtemp-style run dir, so strip any quote defensively.
            fh.write(f"file '{os.path.abspath(path).replace(chr(39), '')}'\n")
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0",
           "-i", list_path, "-c", "copy", out_path]
    _run(cmd, cwd=workdir)
    if not is_valid_mp4(out_path):
        raise RenderError("concatenated output is not a valid MP4")
    return out_path


def finalize(storyboard: dict, concat_path: str, out_path: str, *,
             workdir: str, narration_audio: str | None = None,
             music_path: str | None = None) -> str:
    """Burn captions and mux audio into the finished cut.

    Audio honesty: with narration the narration track is used; with only a
    music bed the bed is looped under the cut; with neither a genuinely
    SILENT AAC track is added (silence, labelled as such by QA — never a
    fake voice).
    """
    ffmpeg = _require("ffmpeg")
    out_path = os.path.abspath(out_path)
    concat_path = os.path.abspath(concat_path)
    workdir = os.path.abspath(workdir)
    if narration_audio:
        narration_audio = os.path.abspath(narration_audio)
    if music_path:
        music_path = os.path.abspath(music_path)
    duration = float(storyboard["target_duration_seconds"])
    ass_files = sorted(f for f in os.listdir(workdir) if f.endswith(".ass"))
    vf = f"ass={ass_files[0]}" if ass_files else None

    cmd = [ffmpeg, "-y", "-v", "error", "-i", concat_path]
    # Input 0 is the video; the audio source is input 1 whatever it is.
    audio_index = 1
    if narration_audio and os.path.exists(narration_audio):
        cmd += ["-i", narration_audio]
    elif music_path and os.path.exists(music_path):
        cmd += ["-stream_loop", "-1", "-i", music_path]
    else:
        cmd += ["-f", "lavfi", "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100"]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-map", "0:v", "-map", f"{audio_index}:a",
            "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-t", f"{duration:.3f}",
            out_path]
    _run(cmd, cwd=workdir)
    if not is_valid_mp4(out_path):
        raise RenderError("final render is not a valid MP4")
    return out_path


def render_cut(storyboard: dict, run_dir: str) -> dict:
    """Render every scene clip and concatenate them into the silent cut.

    Captions and audio are integrated AFTER this returns (the workflow's
    narration/music/captions step), then ``finalize`` burns and muxes them.
    Raises ``RenderError`` on the first failure — partial success is never
    reported as success.
    """
    scenes_dir = os.path.join(run_dir, "scenes")
    os.makedirs(scenes_dir, exist_ok=True)
    rendered = []
    for scene in storyboard["scenes"]:
        out = os.path.join(scenes_dir, f"{scene['scene_id']}.mp4")
        render_scene(scene, storyboard, out, workdir=scenes_dir)
        rendered.append({"scene_id": scene["scene_id"], "path": out})
    concat_path = os.path.join(run_dir, "concat.mp4")
    concat_scenes([r["path"] for r in rendered], concat_path, workdir=run_dir)
    return {"scenes": rendered, "concat": concat_path}


# ------------------------------------------------------------------ probing
def probe(path: str) -> dict:
    """ffprobe the output: duration, size, audio presence (no fake values)."""
    ffprobe = _require("ffprobe")
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height",
           "-of", "json", path]
    import json as _json
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RenderError(
            f"ffprobe failed for {path}: {completed.stderr[-600:]}")
    data = _json.loads(completed.stdout or "{}")
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        duration = float((data.get("format") or {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    return {"duration": duration,
            "width": int(video.get("width") or 0),
            "height": int(video.get("height") or 0),
            "has_audio": bool(audio)}


def probe_duration(path: str) -> float:
    return float(probe(path)["duration"])


def is_valid_mp4(path: str) -> bool:
    """Structural check: exists, non-trivial, real ISO-BMFF ``ftyp`` box."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    if size < 1024:
        return False
    try:
        with open(path, "rb") as fh:
            header = fh.read(12)
    except OSError:
        return False
    return len(header) >= 8 and header[4:8] == b"ftyp"
