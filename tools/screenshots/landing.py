"""Publish landing-page WebPs from the browser's unframed device pixels.

Boxes are (left, top, width, height) in viewport CSS pixels. Each variant is
sampled directly from the raw crop, never from another variant or a guide PNG.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from PIL import Image


@dataclass(frozen=True, slots=True)
class LandingCrop:
    """One composition and the physical widths offered to the browser."""

    name: str
    box: tuple[int, int, int, int]
    widths: tuple[int, ...]

    def publish(self, image: Image.Image, scale: int, out: Path) -> None:
        """Reject clipped or undersized inputs rather than padding or upscaling."""
        x, y, w, h = (value * scale for value in self.box)
        if x < 0 or y < 0 or x + w > image.width or y + h > image.height:
            raise ValueError(f"{self.name}: crop outside {image.size}")
        if max(self.widths) > w:
            raise ValueError(f"{self.name}: need {max(self.widths)} pixels, have {w}")
        crop = image.crop((x, y, x + w, y + h)).convert("RGB")
        out.mkdir(parents=True, exist_ok=True)
        for width in self.widths:
            size = (width, round(h * width / w))
            variant = crop if width == w else crop.resize(size, Image.Resampling.LANCZOS)
            variant.save(out / f"{self.name}-{width}.webp", lossless=True, method=4)


# The composer has its own 960x540 viewport. The other views share 1600x900.
# Mobile shows the leading board columns and mailbox, without the reading pane.
# Native UI pixels often compress better than resampled text. Omit intermediate
# sizes that weigh more than the full crop (notably Inbox and diagrams).
CROPS: Final[dict[str, tuple[LandingCrop, ...]]] = {
    "webapp-composer": (LandingCrop("composer", (64, 93, 832, 354), (640, 960, 1600, 3328)),),
    "webapp-home": (
        LandingCrop("fleet", (8, 8, 1584, 598), (960, 1440, 1920, 4752)),
        LandingCrop("fleet-mobile", (8, 8, 800, 572), (640, 960, 2400)),
    ),
    "webapp-inbox": (
        LandingCrop("inbox", (8, 8, 1296, 473), (960, 1440, 3888)),
        LandingCrop("inbox-mobile", (8, 8, 552, 628), (552, 1656)),
    ),
    "webapp-annotate": (LandingCrop("annotation", (770, 236, 680, 426), (480, 960, 1440, 1920)),),
    "webapp-diagram": (LandingCrop("diagram", (980, 310, 594, 372), (480, 1782)),),
    "webapp-workspace": (LandingCrop("tickets", (972, 550, 606, 290), (480, 1818)),),
}


def publish_landing(raw: Path, out: Path) -> None:
    """Export the landing set. An offline draw.io skip keeps the last good crops."""
    for stem, crops in CROPS.items():
        source = raw / f"{stem}.png"
        if (
            stem == "webapp-diagram"
            and not source.exists()
            and all((out / f"{c.name}-{w}.webp").is_file() for c in crops for w in c.widths)
        ):
            print("Skipped diagram: no fresh draw.io capture, keeping existing WebPs")
            continue
        viewport = (960, 540) if stem == "webapp-composer" else (1600, 900)
        with Image.open(source) as image:
            scale = image.width // viewport[0]
            if scale < 3 or image.size != (viewport[0] * scale, viewport[1] * scale):
                raise ValueError(f"{source}: expected raw {viewport} capture at 3x or higher")
            for crop in crops:
                crop.publish(image, scale, out)
                print(f"Wrote {crop.name}: {crop.widths}")
            # The Fleet zoom link opens all columns and rows, never a framed thumbnail.
            if stem == "webapp-home":
                image.save(out / "fleet-full.webp", lossless=True, method=4)
