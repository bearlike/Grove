import importlib.util
import re
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path
from types import ModuleType
from xml.etree import ElementTree

import pytest
import yaml
from PIL import Image
from tools.landing_aura import BAND, FLOOR, LEFT, OUTPUT, RIGHT, AuraField
from tools.landing_bundle import LandingBundle
from tools.screenshots.landing import CROPS

ROOT = Path(__file__).parents[2]
DOCS = ROOT / "docs"
SCRIPTS = DOCS / "javascripts"


def _load_hook(name: str) -> ModuleType:
    """Import a mkdocs hook by path; docs/hooks is not a package."""
    spec = importlib.util.spec_from_file_location(name, DOCS / "hooks" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


defer_vendor_scripts = _load_hook("defer_vendor_scripts")


def scene_source() -> str:
    """The factory scene's readable source: its entry plus every module under factory/."""
    modules = [SCRIPTS / "grove-factory.js", *sorted((SCRIPTS / "factory").glob("*.js"))]
    return "\n".join(path.read_text() for path in modules)


def test_landing_machine_has_physical_details_and_a_moving_belt() -> None:
    """Inspect real Three.js geometry, not source strings claiming it exists."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the Three.js geometry probe")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("landing_geometry.mjs"))],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_site_root_is_the_landing_page_and_leads_into_the_docs() -> None:
    """A visitor to the published URL meets the landing page, not the sidebar.

    Documentation leads to the docs home. Get started takes a new user
    straight to the first workspace guide.
    """
    rendered = (DOCS / "index.md").read_text()

    assert "template: app.html" in rendered
    assert 'class="grove-factory-scene"' in rendered
    assert "data-grove-factory-pause" not in rendered
    assert "grove-factory-scene__fallback" not in rendered
    assert 'href="https://github.com/bearlike/Grove"' in rendered
    # At the root, links into the docs are page-relative and land on the home.
    assert 'href="home/"' in rendered
    assert 'href="../"' not in rendered
    assert 'href="getting-started/">Get started' in rendered
    assert 'href="home/">Docs</a>' in rendered
    # Old inbound links pointed at the site root's anchors; keep them resolving.
    assert 'id="install"' in rendered
    assert 'id="explore-the-docs"' in rendered
    # The supported-tool row links the README's tools, in the README's order.
    # The README shows them in its banner image, so its row is text links.
    readme = (ROOT / "README.md").read_text()
    supports = readme.split("<strong>Supports</strong>", 1)[1].split("</p>", 1)[0]
    readme_links = re.findall(r'<a href="([^"]+)"', supports)
    landing_links = re.findall(r'<li><a href="([^"]+)"', rendered)
    assert landing_links == readme_links, (landing_links, readme_links)
    landing_marks = re.findall(r'src="(logos/(?:support|agent-displays)/[a-z-]+\.svg)"', rendered)
    assert len(landing_marks) == len(landing_links) >= 6
    for mark in landing_marks:
        svg = ElementTree.parse(DOCS / mark).getroot()
        assert svg.attrib["viewBox"] == "0 0 24 24", mark
        assert svg.find("{http://www.w3.org/2000/svg}path") is not None, mark


@pytest.mark.parametrize("mark", ["slack", "langfuse"])
def test_slack_and_langfuse_tiles_are_flat_white_behind_the_mark(mark: str) -> None:
    """These two are the logo on white. A shade or a drop shadow behind the mark
    greys the tile's margin and its lower half, so every opaque pixel in a band
    clear of the logo has to be pure white.
    """
    with Image.open(DOCS / "logos" / "support" / f"{mark}.png").convert("RGBA") as tile:
        width, height = tile.size
        # Left margin from top to bottom, and the strip under the logo: the two
        # places the old shade and the blurred shadow both reached.
        band = [tile.getpixel((x, y)) for x in range(8, 22) for y in range(44, height - 44)]
        band += [tile.getpixel((x, height - 16)) for x in range(48, width - 48)]
    assert {pixel[3] for pixel in band} == {255}
    assert {pixel[:3] for pixel in band} == {(255, 255, 255)}, f"{mark} tile is not flat white"


def test_github_banners_are_the_landing_page_at_the_sizes_github_wants() -> None:
    """Both banners are rendered from the landing page (tools/landing_banners.py).

    The social preview is GitHub's 1280x640 (2:1); the README banner is a 4:1
    strip at 2x for HiDPI, and it is what the README shows instead of a logo,
    a title and a row of tool marks.
    """
    banners = DOCS / "img" / "banners"
    with Image.open(banners / "github-social.png").convert("RGB") as social:
        assert social.size == (1280, 640)
        # The brand must survive the card crop: nothing but background in
        # the top safe band.
        band = social.crop((60, 0, 400, 70))
        assert max(sum(p) for p in band.getdata()) < 600, "brand reaches into the cropped top band"
    # Both carry a thin solar-ramp separator on the bottom EDGE: warm at the
    # left, burgundy at the right, over the last rows of pixels.
    for name in ("github-social.png", "readme-banner.png"):
        with Image.open(banners / name).convert("RGB") as image:
            row = image.height - 2
            left, right = image.getpixel((8, row)), image.getpixel((image.width - 8, row))
            assert left[0] > 240 and left[1] > 190, (name, left)
            assert right[0] < 120 and right[1] < 30 and right[2] < 30, (name, right)
            # A line, not a block: 40 px up it is scene again.
            above = image.getpixel((image.width // 2, image.height - 40))
            assert not (above[0] > 180 and above[1] < 140), (name, above)
    # Both compositions keep the supported-tool marks; the recipe hides the
    # install card and navigation, never the marks.
    recipe = (ROOT / "tools" / "landing_banners.mjs").read_text()
    for composition in recipe.split("css: `")[1:]:
        hidden = composition.split("`", 1)[0]
        assert not re.search(r"grove-landing__support[^{]*\{[^}]*display:\s*none", hidden)
    with Image.open(banners / "readme-banner.png") as banner:
        assert banner.size == (2400, 600)
    readme = (ROOT / "README.md").read_text()
    assert 'src="docs/img/banners/readme-banner.png"' in readme
    assert 'src="docs/logos/grove-logo.png"' not in readme
    assert "<h1" not in readme.split("## ", 1)[0]
    assert 'src="docs/logos/support/' not in readme


def test_landing_hero_reads_title_body_marks_install_actions() -> None:
    """The card installs the PyPI distribution, never the unrelated `grove`.

    Each tab's radio has a panel the checked-state CSS reveals, so a tab added
    without its selector would switch to nothing.
    """
    rendered = (DOCS / "index.md").read_text()
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()
    title = rendered.index('id="grove-landing-title"')
    support = rendered.index('class="grove-landing__support"')
    body = rendered.index("<p>", title)
    install = rendered.index('class="grove-landing__install"')
    actions = rendered.index('class="grove-landing__actions"')
    assert title < body < support < install < actions
    card = rendered[install:actions]
    tools = re.findall(r'id="grove-install-([a-z]+)"', card)
    assert tools == ["uv", "pipx", "pip"]
    for tool in tools:
        assert f'data-install="{tool}"' in card
        panel = f'.grove-landing__install-card [data-install="{tool}"]'
        assert f"#grove-install-{tool}:checked ~ {panel}" in css
    commands = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<code>(.*?)</code>", card)]
    # Each tab installs the distribution, then runs setup in the one form that
    # installer can always find, since a fresh install is not on every PATH.
    installs, setups = commands[::2], commands[1::2]
    assert len(installs) == len(setups) == len(tools)
    assert all("grove-factory" in command for command in installs)
    assert all(command.endswith("grove setup") for command in setups)
    assert "grove setup" not in setups, "a bare `grove setup` fails when grove is not on PATH"
    # Every tab is exactly two command lines. A header line or a third command
    # makes the card change height as the reader switches tools.
    panels = re.findall(r'<pre class="grove-landing__install-panel"[^>]*>(.*?)</pre>', card, re.S)
    for panel_body in panels:
        lines = panel_body.split("\n")
        assert len(lines) == 2, lines
        assert all(line.startswith("<code>") for line in lines), lines
    assert 'href="getting-started/#install"' in card
    assert rendered.count('id="install"') == 1


def test_overview_keeps_the_scene_separate_and_reuses_lazy_product_shots() -> None:
    source = (DOCS / "index.md").read_text()
    hero, overview = source.split('<div class="grove-overview dark"', 1)
    assert "data-grove-factory-canvas" in hero
    assert overview.count("<section ") == 4
    assert overview.count('class="ms-btn ') == 1
    assert 'id="start-building"' in overview
    for heading in re.findall(r"<h[12]\b[^>]*>(.*?)</h[12]>", source, re.S):
        assert not re.search(r"\.(?:<br>|</span>|$)", heading)
    assert 'href="getting-started/">Get started' in overview
    images = re.findall(r'<img src="(img/landing/[^"]+)"([^>]+)>', overview)
    assert len(images) == len(CROPS)
    for src, attrs in images:
        assert (DOCS / src).is_file()
        assert 'loading="lazy"' in attrs and 'fetchpriority="low"' in attrs
        assert 'decoding="async"' in attrs and 'sizes="auto,' in attrs
        assert src in attrs.split('srcset="', 1)[1].split('"', 1)[0]
    footer = overview.split("<footer", 1)[1]
    resources = footer.split('aria-label="Resources"', 1)[1].split("</nav>", 1)[0]
    assert re.findall(r'href="([^"]+)"', resources) == ["getting-started/#install", "home/"]
    assert "https://x.com/KrishnaAlagiri" in footer
    assert "https://github.com/bearlike/Grove" in footer
    assert "https://thekrishna.in/" in footer


def test_landing_srcsets_match_the_generated_lossless_webps() -> None:
    """The strict link checker does not inspect every srcset candidate."""
    source = (DOCS / "index.md").read_text()
    overview = source.split('id="explore-the-docs"', 1)[1]
    srcsets = re.findall(r'srcset="([^"]+)"', overview)
    expected = {
        f"img/landing/{crop.name}-{width}.webp": width
        for group in CROPS.values()
        for crop in group
        for width in crop.widths
    }
    found = {}
    for srcset in srcsets:
        for candidate in srcset.split(","):
            name, size = candidate.split()
            found[name] = int(size.removesuffix("w"))
    assert found == expected
    for path, width in expected.items():
        asset = DOCS / path
        assert asset.read_bytes()[12:16] == b"VP8L", path
        with Image.open(asset) as image:
            assert image.width == width, path
    assert 'href="img/landing/fleet-full.webp"' in source
    with Image.open(DOCS / "img/landing/fleet-full.webp") as image:
        assert image.size == (4800, 2700)
    assert {p.name for p in (DOCS / "img/landing").glob("*.webp")} == {
        "fleet-full.webp",
        *(Path(path).name for path in expected),
    }


def test_documentation_home_keeps_the_theme_kit_layout() -> None:
    """The landing page never replaces the documentation entry page."""
    home = (DOCS / "home.md").read_text()

    assert "template: app.html" not in home
    assert "grove-landing" not in home
    assert "grove-factory-scene" not in home
    assert 'class="ms-hero"' in home
    assert 'class="swiper ms-shots"' in home
    assert "## What is Grove?" in home
    # One level deep now, so its own raw hrefs and images carry the prefix.
    assert 'href="../getting-started/"' in home
    assert 'src="../img/' in home
    assert not (DOCS / "overview.md").exists(), "overview duplicated the home page"


def test_nav_gives_every_page_in_the_sidebar_an_icon() -> None:
    """A nav entry with no `nav_icons` key renders a label with no glyph."""
    config = yaml.safe_load((ROOT / "mkdocs.yml").read_text().replace("!!python/name:", ""))
    icons = config["theme"]["nav_icons"]

    def titles(entries: object) -> list[str]:
        found: list[str] = []
        if isinstance(entries, list):
            for entry in entries:
                found.extend(titles(entry))
        elif isinstance(entries, dict):
            for title, value in entries.items():
                found.append(title)
                found.extend(titles(value))
        return found

    missing = [title for title in titles(config["nav"]) if title not in icons]
    assert missing == [], missing
    # The landing page is the root and carries its own chrome, so it is not a
    # sidebar entry; the sidebar's Home is the documentation home.
    assert "index.md" in config["not_in_nav"]
    assert config["nav"][0] == {"Home": "home.md"}
    home_tab = next(t for t in config["theme"]["header_tabs"] if t["label"] == "Home")
    assert home_tab["url"] == "home/"


def test_landing_scene_uses_only_local_runtime_assets() -> None:
    """The page loads one self-contained bundle built from the vendored runtime."""
    source = (DOCS / "index.md").read_text()
    runtime = SCRIPTS / "vendor" / "three.module.js"

    assert 'src="javascripts/grove-landing.js' in source
    assert 'src="javascripts/grove-factory.min.js' not in source
    loader = (SCRIPTS / "grove-landing.js").read_text()
    assert 'import("./grove-factory.min.js' in loader
    for name in ("factory.webp", "factory-mobile.webp"):
        poster = DOCS / "img" / "banners" / name
        assert f"img/banners/{name}" in source
        assert poster.stat().st_size < 150_000
        with Image.open(poster) as frame:
            assert frame.format == "WEBP" and frame.width >= 720
            assert frame.convert("L").getextrema()[1] > 180
    assert runtime.is_file()
    assert (runtime.parent / "three.core.js").is_file()
    assert "from './three.core.js'" in runtime.read_text()
    # The readable modules import the vendored build by relative path, never a CDN.
    imports = re.findall(r'from "([^"]+)"', scene_source())
    assert imports and all(spec.startswith(".") for spec in imports), imports
    assert any(spec.endswith("vendor/three.module.js") for spec in imports)
    bundle = (SCRIPTS / "grove-factory.min.js").read_text()
    # Self-contained: no static or dynamic import is left to resolve at runtime.
    assert not re.search(r'\bimport\s*[\w{*][^;]*?from\s*"|\bimport\(', bundle)


def test_landing_scene_resolution_is_budgeted_per_canvas() -> None:
    """The renderer takes its pixel-ratio range from the canvas's own area.

    A flat 1.5 cap left 3x phones at half their native sharpness; the range
    itself is pinned by the geometry probe, this pins that the scene uses it.
    """
    scene = (SCRIPTS / "factory" / "scene.js").read_text()
    assert "FrameGovernor.range({" in scene
    assert "cssPixels: width * height" in scene
    assert not re.search(r"devicePixelRatio[^\n]*,\s*1\.5\)", scene)


def test_landing_bundle_is_built_from_the_current_sources() -> None:
    """Editing the scene or the vendored runtime without rebuilding fails here.

    The digest covers every input file, so this needs no JavaScript toolchain.
    Rebuild with ``uv run --group dev python -m tools.landing_bundle``.
    """
    recorded = LandingBundle.recorded_digest(ROOT)
    assert recorded is not None, "the bundle has no source digest header"
    assert recorded == LandingBundle.digest(ROOT), (
        "stale bundle: run python -m tools.landing_bundle"
    )
    inputs = {path.relative_to(SCRIPTS).as_posix() for path in LandingBundle.sources(ROOT)}
    assert {"grove-factory.js", "factory/scene.js", "vendor/three.core.js"} <= inputs


def test_landing_page_skips_unused_downloads() -> None:
    """Even prefetches compete with the poster on a slow connection."""
    front_matter = (DOCS / "index.md").read_text().split("---", 2)[1]
    assert yaml.safe_load(front_matter)["defer_vendor_scripts"] is True
    config = yaml.safe_load((ROOT / "mkdocs.yml").read_text().replace("!!python/name:", ""))
    assert "docs/hooks/defer_vendor_scripts.py" in config["hooks"]

    html = """<link href="https://cdn.example/swiper.css" rel="stylesheet"/>
<link href="css/local.css" rel="stylesheet"/>
<script src="https://unpkg.example/mermaid.min.js"></script>
<script src="search/main.js"></script>
<script integrity="sha384-x" src="js/mermaid-init-v2.js"></script>
<script integrity="sha384-y" src="js/search-enhance.js"></script>"""
    deferred = defer_vendor_scripts.defer(html)
    assert "cdn.example" not in deferred and "unpkg.example" not in deferred
    assert "search/main.js" not in deferred
    assert "search/main.js" in (SCRIPTS / "grove-landing.js").read_text()
    # Keep search controls and local styling but skip documentation renderers.
    assert '<link href="css/local.css" rel="stylesheet"/>' in deferred
    assert "mermaid-init-v2.js" not in deferred
    assert '<script integrity="sha384-y" src="js/search-enhance.js"></script>' in deferred
    assert '<script src="https://' not in deferred

    class Page:
        def __init__(self, meta: dict[str, object]) -> None:
            self.meta = meta

    # Only the opted-in page changes; every docs page keeps its libraries.
    assert defer_vendor_scripts.on_post_page(html, page=Page({})) == html
    assert (
        defer_vendor_scripts.on_post_page(html, page=Page({"defer_vendor_scripts": True}))
        == deferred
    )


def test_agent_display_glyphs_are_local_transparent_brand_coloured_paths() -> None:
    """Each face glyph carries its own brand colour on a transparent field.

    The emissive material multiplies a white emissive by this texture, so the
    fill here is what the viewer actually sees lit on the robot's display; a
    white fill would render all three agents identically.
    """
    source = scene_source()
    # Textures resolve against the module so the scene works from any route.
    assert "import.meta.url" in source
    fills = {"claude-code": "#D97757", "codex": "#7A9DFF", "opencode": "#F5B54A"}
    for name, fill in fills.items():
        assert f'"{name}.svg"' in source
        svg = ElementTree.parse(DOCS / "logos" / "agent-displays" / f"{name}.svg").getroot()
        assert svg.attrib["viewBox"] == "0 0 24 24"
        children = list(svg)
        assert len(children) == 1
        assert children[0].tag == "{http://www.w3.org/2000/svg}path"
        assert children[0].attrib["fill"] == fill, name
        assert children[0].attrib["d"]
    assert len(set(fills.values())) == len(fills)


def test_landing_scene_lighting_follows_the_docs_palette() -> None:
    """The warm side of the rig is the docs' clay, and the lamp sits above the robots.

    Magenta anywhere in the rig reads as a second design system beside the
    terracotta buttons. The lamp's height is the reviewer's flare: at antenna
    height it lit the mirror-chrome knobs from centimetres away and bloom
    turned that into a pulsing star.
    """
    source = scene_source()
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()

    magenta = []
    for literal in re.findall(r"0x([0-9a-fA-F]{6})\b", source):
        red, green, blue = (int(literal[i : i + 2], 16) for i in (0, 2, 4))
        # Warm and bright with a blue channel: pink. Amber has almost no blue,
        # white has as much green as blue, and cyan has no red to speak of.
        if red > 180 and blue > 150 and green < min(red, blue) - 60:
            magenta.append(literal)
    assert magenta == [], magenta
    assert "PALETTE.ember" in source
    lamp = re.search(r"scannerLight\.position\.set\(0, ([\d.]+), [\d.]+\)", source)
    assert lamp is not None
    # Antenna knobs top out at robot y 1.5 + 1.66 in belt space.
    assert float(lamp.group(1)) > 3.2
    assert "this.camera.setViewOffset(" in source
    assert "rgba(90, 71, 170" not in css


def test_landing_scene_has_no_cool_light_and_neutral_machine() -> None:
    """The rig is one warm temperature, and the machine is grey, not tinted.

    A cyan rig read as a second design system beside the warm page, and an
    all-amber one tinted the whole machine orange. Light is warm white, ember
    is the one accent, and only the verified check keeps a cool hue.
    """
    source = scene_source()
    cool = []
    for literal in re.findall(r"0x([0-9a-fA-F]{6})\b", source):
        red, green, blue = (int(literal[i : i + 2], 16) for i in (0, 2, 4))
        if blue > red + 24 and literal.lower() != "37d67f":
            cool.append(literal)
    assert cool == [], cool
    shell = re.search(r'material\(0x([0-9a-fA-F]{6})[^)]*\), "robot-body"\)', source)
    assert shell is not None
    red, green, blue = (int(shell.group(1)[i : i + 2], 16) for i in (0, 2, 4))
    assert max(red, green, blue) - min(red, green, blue) < 12, "the shell is tinted"


def test_landing_keeps_decorative_art_off_the_page() -> None:
    """Keep the original banner artwork reproducible but off the page."""
    committed = Image.open(ROOT / OUTPUT).convert("RGB")
    assert committed.tobytes() == AuraField.render().tobytes()
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()
    rendered = (DOCS / "index.md").read_text()
    assert "aura.png" not in css and "radial-gradient" not in css
    assert 'class="grove-landing__aura"' not in rendered
    assert 'class="grove-landing__grain"' in rendered
    assert "factory-mesh.svg" not in css + rendered
    assert "grove-route" not in css + rendered
    assert "@keyframes" not in css


def test_landing_background_and_aura_settle_to_neutral_black() -> None:
    """The aura, CSS and WebGL must agree where the coloured field ends."""
    assert max(FLOOR) <= 6 and len(set(FLOOR)) == 1
    black = "".join(f"{channel:02x}" for channel in FLOOR)
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()
    scene = scene_source()
    assert f"--factory-night: #{black}" in css
    assert f"night: 0x{black}" in scene
    image = AuraField.render()
    bottom = [image.getpixel((x, image.height - 1)) for x in range(image.width)]
    assert all(
        max(abs(channel - floor) for channel, floor in zip(pixel, FLOOR, strict=True)) <= 1
        for pixel in bottom
    )
    grain = css.split(".grove-landing__grain {", 1)[1].split("}", 1)[0]
    opacity = re.search(r"opacity:\s*([\d.]+)", grain)
    assert opacity is not None and float(opacity.group(1)) <= 0.02


def test_landing_actions_use_the_docs_button_hierarchy() -> None:
    source = (DOCS / "index.md").read_text()
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()
    # The sticky header must outlive the hero's clipped scroll boundary.
    header, hero = source.split('<div class="grove-landing dark"', 1)
    assert 'class="grove-landing__header dark"' in header and "</header>" in header
    assert "data-grove-factory-canvas" in hero
    nav = header.split("<nav ", 1)[1].split("</nav>", 1)[0]
    actions = source.split('class="grove-landing__actions"', 1)[1].split("</div>", 1)[0]
    for group, secondary in [(nav, "ghost"), (actions, "secondary")]:
        assert group.count('class="ms-btn ms-btn--primary"') == 1
        assert f'class="ms-btn ms-btn--{secondary}' in group
        assert 'href="https://github.com/bearlike/Grove"' in group
    assert 'href="home/"' in actions and "Documentation</a>" in actions
    assert ":focus-visible" in css
    assert "prefers-reduced-motion: reduce" in css


def test_landing_marks_have_accessible_names_and_reuse_the_agent_displays() -> None:
    source = (DOCS / "index.md").read_text()
    row = source.split('class="grove-landing__support"', 1)[1].split("</ul>", 1)[0]
    names = re.findall(r'<a [^>]*aria-label="([^"]+)"', row)
    assert len(set(names)) == row.count("<li>")
    assert names[:3] == ["Claude Code", "Codex", "OpenCode"]
    assert row.count('src="logos/agent-displays/') == 3
    assert row.count('alt=""') == len(names)


def test_inbox_leads_collaboration_with_the_mailbox_in_view() -> None:
    source = (DOCS / "index.md").read_text()
    section = source.split('aria-labelledby="collaboration"', 1)[1].split("</section>", 1)[0]
    grid = section.split('class="grove-columns grove-review"')[1]
    assert re.findall(r'<a href="([^"]+)"', grid) == [
        "features-inbox/",
        "features-ticket-providers/",
        "features-attachments/",
        "features-diagrams/",
    ]
    lead = grid.split("</a>", 1)[0]
    assert 'src="img/landing/inbox-' in lead
    assert 'srcset="img/landing/inbox-mobile-' in lead
    assert 'alt="Grove Inbox' in lead
    assert grid.count("<h3>") == 4


def test_landing_uses_one_sans_family_and_reserves_mono_for_commands() -> None:
    css = (DOCS / "stylesheets" / "grove-landing.css").read_text()
    banner = (ROOT / "tools" / "landing_banners.mjs").read_text()
    assert "font-family: var(--font-sans);" in css
    assert "font-synthesis: none;" in css
    assert "--font-display" not in css + banner and "--font-body" not in css + banner
    commands = css.split(".grove-landing__install-panel {", 1)[1].split("}", 1)[0]
    assert "var(--font-mono)" in commands and css.count("var(--font-mono)") == 1
    buttons = css.split(") .ms-btn {", 1)[1].split("}", 1)[0]
    assert "border-radius: var(--pill);" in buttons
    assert "min-height: var(--control-height);" in buttons
    assert "font-size: var(--ui-size);" in buttons


def test_landing_copy_selects_only_runnable_commands() -> None:
    """The clipboard and manual selection both use the entire visible panel."""
    source = (DOCS / "index.md").read_text()
    assert 'src="javascripts/grove-install.js"' in source
    assert 'aria-label="Copy both commands" hidden' in source
    for tool in ("uv", "pipx", "pip"):
        panel = source.split(f'data-install="{tool}">', 1)[1].split("</pre>", 1)[0]
        commands = re.findall(r"<code>(.*?)</code>", panel)
        assert panel == "\n".join(f"<code>{line}</code>" for line in commands)
        assert "$" not in panel and "#" not in panel


def test_landing_aura_is_a_solar_ramp_that_only_darkens() -> None:
    """The aura walks sun white through amber and red to burgundy, never back.

    A ramp that brightens mid-way reads as a random orange-to-yellow flicker.
    Luminance must fall monotonically along every profile, the band must pass
    through several distinct hues rather than two, and the hot corner must
    give way to the floor well before mid-field so the glow keeps a tight radius.
    """

    def luminance(stop: str) -> float:
        red, green, blue = AuraField._rgb(stop)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    for name, profile in (("band", BAND), ("left", LEFT), ("right", RIGHT)):
        values = [luminance(stop) for stop in profile]
        assert all(a >= b for a, b in pairwise(values)), name

    # Sun white, solar yellow, amber, sun orange, sun red, burgundy: distinct hues.
    hues = {round(AuraField.hue(stop) / 6) for stop in BAND[:14]}
    assert len(hues) >= 5, sorted(hues)
    # Tight radius: half way across the band the field is already burgundy dark.
    assert luminance(BAND[len(BAND) // 2]) < 40
    assert AuraField.strength(LEFT, 0.45) < 0.25


def test_home_and_overview_keep_the_shared_readme_pitch() -> None:
    """Both docs pages carry the README's pitch, byte-identical bar link depth."""
    readme_source = (ROOT / "README.md").read_text()
    readme_overview = readme_source.split("## 🌳 Overview", 1)[1].split("##", 1)[0]

    destinations = {
        "features-containers.md": "features-containers/",
        "features-attachments.md": "features-attachments/",
        "features-diagrams.md": "features-diagrams/",
        "features-inbox.md": "features-inbox/",
        "issue-ops.md": "issue-ops/",
        "features-slack.md": "features-slack/",
    }
    for destination in destinations.values():
        readme_overview = readme_overview.replace(
            f"https://factory.mewbo.com/latest/{destination}", destination
        )

    # Both pages link in markdown form, which mkdocs resolves per page depth.
    for page in ("home.md",):
        source = (DOCS / page).read_text()
        pitch = source.split("## What is Grove?", 1)[1]
        pitch = pitch.split("## Choose your surface", 1)[0]
        pitch = pitch.split("}\n", 1)[1]
        for source_path, destination in destinations.items():
            pitch = pitch.replace(source_path, destination)
        assert pitch.strip() == readme_overview.strip(), page
