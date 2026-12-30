"""Offline cartoon performance from reusable sprites and narration word times.

Mouths approximate speech shapes from letters within timed words, not phoneme
alignment. Pauses close the mouth. Poses change on word boundaries; rigs are
pre-made art, so rendering never calls an image or paid voice service.
"""
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

INK = (15, 17, 24, 255)


class AnimatedHost:
    def __init__(self, rig_path, words, cues=()):
        path = Path(rig_path)
        rig = json.loads(path.read_text())
        self.size = tuple(rig["canvas"])
        self.words = words
        self.order = rig["order"]
        self.cues = sorted(cues, key=lambda cue: cue["word"])
        self.poses = {}
        for name, spec in rig["poses"].items():
            image = Image.open(path.parent / spec["file"]).convert("RGBA")
            face, neck = spec["face"], spec["neck"]
            mask = Image.new("L", image.size)
            d = ImageDraw.Draw(mask)
            d.ellipse((face[0] - 122, face[1] - 128, face[0] + 122, face[1] + 116), fill=255)
            d.rectangle((0, face[1] + 52, image.width, image.height), fill=0)
            d.ellipse((face[0] - 82, face[1] - 82, face[0] + 82, face[1] + 82), fill=255)
            alpha = image.getchannel("A")
            from PIL import ImageChops
            head = image.copy()
            head.putalpha(ImageChops.multiply(alpha, mask))
            body = image.copy()
            body.putalpha(ImageChops.multiply(alpha, ImageChops.invert(mask)))
            under = Image.new("RGBA", image.size)
            ImageDraw.Draw(under).ellipse((neck[0] - 30, neck[1] - 24, neck[0] + 30, neck[1] + 14), fill=INK)
            under.alpha_composite(body)
            mouth = spec["mouth"]
            skin = image.getpixel((int(mouth[0]), int(mouth[1])))
            self.poses[name] = (under, head, spec, skin)

        if not self.order or any(name not in self.poses for name in self.order):
            raise ValueError("Host rig order must name existing poses")
        if any(cue["pose"] not in self.poses for cue in self.cues):
            raise ValueError("Host cue must name a pose in the rig")

    def state(self, t):
        """Pure timing state, shared with tests and available to preview tooling."""
        spoken = [i for i, w in enumerate(self.words) if w["start"] <= t]
        index = spoken[-1] if spoken else 0
        word = self.words[index] if self.words else None
        active = word is not None and word["start"] <= t < word["end"]
        pose = self.order[(index // 6) % len(self.order)]
        for cue in self.cues:
            if cue["word"] <= index:
                pose = cue["pose"]
        if pose not in self.poses:
            raise ValueError(f"Unknown host pose: {pose}")
        shape = "closed"
        if active:
            text = "".join(c for c in word["text"].lower() if c.isalpha()) or "a"
            progress = (t - word["start"]) / max(.01, word["end"] - word["start"])
            char = text[min(len(text) - 1, int(progress * len(text)))]
            shape = "closed" if char in "mbp" else "round" if char in "ouwq" else "wide" if char in "aei" else "small"
        return {"pose": pose, "mouth": shape, "blink": t >= 0 and t % 3.1 < .12, "word": index}

    def frame(self, t):
        state = self.state(t)
        body, head, spec, skin = self.poses[state["pose"]]
        head = head.copy()
        draw = ImageDraw.Draw(head)
        if state["blink"]:
            for x, y in spec["eyes"]:
                draw.ellipse((x - 14, y - 20, x + 14, y + 20), fill=skin)
                draw.arc((x - 12, y - 10, x + 12, y + 8), 10, 170, fill=INK, width=5)
        x, y = spec["mouth"]
        w, h = {"closed": (19, 0), "round": (13, 17), "wide": (23, 12), "small": (18, 8)}[state["mouth"]]
        if h:
            draw.ellipse((x - w, y - h, x + w, y + h), fill=INK)
            draw.ellipse((x - w * .65, y + h * .2, x + w * .65, y + h * .85), fill=(226, 112, 104))
        else:
            draw.arc((x - w, y - 12, x + w, y + 8), 20, 160, fill=INK, width=4)
        head = head.rotate(2.5 * math.sin(t * 2.3), Image.Resampling.BICUBIC,
                           center=tuple(spec["neck"]), translate=(0, round(2 * math.sin(t * 4.6))))
        frame = body.copy()
        frame.alpha_composite(head)
        # Squash/breath and rotation stay inside the padded rig canvas.
        angle = 1.2 * math.sin(t * 1.7)
        frame = frame.rotate(angle, Image.Resampling.BICUBIC, center=(380, 945))
        pulse = 1 + .006 * math.sin(t * 3.1)
        scaled = frame.resize((frame.width, round(frame.height * pulse)), Image.Resampling.BICUBIC)
        result = Image.new("RGBA", self.size)
        result.alpha_composite(scaled, (0, self.size[1] - scaled.height))
        return result.filter(ImageFilter.SMOOTH)
