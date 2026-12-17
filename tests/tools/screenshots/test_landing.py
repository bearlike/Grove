"""Landing images retain device pixels and never use the guide's palette."""

from pathlib import Path

import pytest
from PIL import Image
from tools.screenshots.landing import LandingCrop, publish_landing

from tools.screenshots import landing


def test_native_webp_is_an_exact_crop_in_device_pixels(tmp_path: Path) -> None:
    raw = Image.new("RGB", (60, 48))
    for x in range(raw.width):
        for y in range(raw.height):
            raw.putpixel((x, y), (x, y, (x * y) % 256))
    LandingCrop("example", (2, 3, 12, 10), (18, 36)).publish(raw, 3, tmp_path)
    with Image.open(tmp_path / "example-36.webp") as full:
        assert full.format == "WEBP"
        assert full.tobytes() == raw.crop((6, 9, 42, 39)).tobytes()
    with Image.open(tmp_path / "example-18.webp") as small:
        assert small.size == (18, 15)


@pytest.mark.parametrize("box", [(0, 0, 8, 10), (1, 0, 10, 10)])
def test_rejects_upscaling_or_padding(tmp_path: Path, box: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        LandingCrop("tiny", box, (30,)).publish(Image.new("RGB", (30, 30)), 3, tmp_path)
    assert not list(tmp_path.iterdir())


def test_rejects_framed_source(tmp_path: Path) -> None:
    Image.new("RGB", (1920, 1080)).save(tmp_path / "webapp-composer.png")
    with pytest.raises(ValueError, match="expected raw"):
        publish_landing(tmp_path, tmp_path / "out")


def test_offline_diagram_requires_a_complete_previous_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crops = landing.CROPS["webapp-diagram"]
    monkeypatch.setattr(landing, "CROPS", {"webapp-diagram": crops})
    with pytest.raises(FileNotFoundError):
        publish_landing(tmp_path, tmp_path)
    for width in crops[0].widths:
        (tmp_path / f"diagram-{width}.webp").write_bytes(b"previous")
    publish_landing(tmp_path, tmp_path)
    assert all(p.read_bytes() == b"previous" for p in tmp_path.iterdir())
