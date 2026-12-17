# tools/screenshots

Captures the TUI and webapp for the documentation. Everything runs against a
synthetic demo world, never the machine it runs on: real git repos, real
worktrees and real tmux sessions, plus planted agent transcripts.

```
screenshots/
├── capture.py         the one capture entry point: seed once, shoot TUI + web
                       (make docs-capture; docs-screenshots / docs-webapp-screenshots for one half)
├── landing.py         crops raw browser pixels for the landing page
├── frame.py           composites guide shots onto a wallpaper
├── slideshow.py       builds the web tour GIF from the framed stills
├── mockups.py         landing-page device mockups
├── fixture/           the demo world: repos, workspaces, transcripts (demo.json)
├── planter/           writes the fixture to disk: fleet, Claude/Codex history, usage
├── driver/            runs the apps: sandbox, TUI and webapp drivers, SVG→PNG raster
├── agents/            stub agent CLIs the demo workspaces launch
├── assets/            wallpaper for framed shots
└── device-shells/     device frame images
```

**Everything runs inside a sandbox.** `driver/sandbox.py` redirects `HOME`,
XDG dirs and the agent config dirs before any grove import, so no real profile
is ever read. Anything that finds its own install through `HOME` must be pinned
first; `PLAYWRIGHT_BROWSERS_PATH` is. `GROVE_SHOTS_ROOT` moves the sandbox,
which CI needs because its `/tmp` is RAM-backed.

`make docs-capture` and `make docs-webapp-screenshots` export the landing images
before framing the guide PNGs. Use `make docs-images` to refresh the banners too.
The browser captures a 1600 × 900 viewport at 3× and the composer at 4×.
Use the native width when it compresses better than a smaller resampled image.
`landing.py` takes each crop from those pixels and writes lossless WebPs under
`docs/img/landing/`. The mobile Fleet and Inbox crops show less of the interface
at a readable size. The Fleet link opens the full native capture on demand. Keep `docs/index.md` in sync when changing candidate widths.
Check the actual screenshots after moving controls, especially the diagram and
ticket panel. The tests check dimensions, not the content of the pixels.

CI runs `.github/workflows/screenshots.yml` on changes to `main` that can affect
screenshots. Tests are in `tests/tools/screenshots/` and `tests/docs/`.
