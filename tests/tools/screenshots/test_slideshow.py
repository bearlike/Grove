"""The tour slideshow writes both the 960px README GIF and its 2x 1920px HD twin."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw
from tools.screenshots.slideshow import TOUR, Slideshow, SlideshowStyle, main


def test_tour_includes_inbox_and_renders_readme_plus_2x_hd_gifs(
    tmp_path: Path, monkeypatch
) -> None:
    assert "webapp-inbox" in TOUR

    # Use tiny 16:9 synthetic stills so the test runs in milliseconds while
    # proving the 2x width ratio across both GIF outputs.
    shots = tmp_path / "shots"
    shots.mkdir()
    for index, name in enumerate(TOUR):
        Image.new("RGB", (320, 180), (20 + index * 10, 30, 50)).save(shots / f"{name}.png")

    monkeypatch.setattr("tools.screenshots.slideshow.SHOTS_DIR", shots)

    low = tmp_path / "webapp-tour.gif"
    hd = tmp_path / "webapp-tour-hd.gif"
    assert main(["--out", str(low), "--hd-out", str(hd)]) == 0

    with Image.open(low) as low_img, Image.open(hd) as hd_img:
        assert low_img.size == (960, 540)
        assert hd_img.size == (1920, 1080)


def test_palette_preserves_small_saturated_ui_accents_against_warm_backdrop(
    tmp_path: Path,
) -> None:
    """Small red, emerald, blue and violet UI pills must not collapse into a
    dominant sand-yellow backdrop and grey/white chrome (`MEDIANCUT` regression).
    """
    stills: list[Path] = []
    accents = [
        (228, 52, 48),  # red annotation / waiting badge
        (24, 188, 138),  # emerald build / usage accent
        (22, 108, 214),  # blue Send answer button
        (138, 84, 242),  # violet annotation / scope badge
    ]
    for index in range(8):
        # Fill with a warm sand gradient outside a dark/white UI window so >99%
        # of pixels are yellow-tan sand and neutral greys, matching real shots.
        image = Image.new("RGB", (320, 180))
        draw = ImageDraw.Draw(image)
        for y in range(180):
            sand = (170 + (y * 70) // 180, 142 + (y * 55) // 180, 92 + (y * 38) // 180)
            draw.line([(0, y), (319, y)], fill=sand)
        draw.rectangle((24, 16, 295, 163), fill=(255, 255, 255) if index == 5 else (24, 24, 24))
        accent = accents[index % len(accents)]
        draw.rectangle((40, 32, 55, 43), fill=accent)
        path = tmp_path / f"slide-{index}.png"
        image.save(path)
        stills.append(path)

    out = tmp_path / "tour.gif"
    Slideshow(style=SlideshowStyle(width=320, fade_steps=0)).render(stills, out)

    with Image.open(out) as gif:
        for index, expected in enumerate(accents):
            gif.seek(index)
            r, g, b = gif.convert("RGB").getpixel((47, 37))
            assert max(abs(r - expected[0]), abs(g - expected[1]), abs(b - expected[2])) < 20, (
                f"accent {expected} shifted to {(r, g, b)}"
            )
