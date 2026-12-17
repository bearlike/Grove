# Web dashboard

## Manage your agents from any device

The web dashboard puts the same fleet on any device, beside the terminal UI and CLI.

<div class="swiper ms-shots">
  <div class="swiper-wrapper">
    <div class="swiper-slide">
      <figure>
        <video preload="auto" poster="../img/posters/web-still.png">
          <source src="../videos/2-grove-web.mp4" type="video/mp4" />
        </video>
        <figcaption>Read a transcript, steer an agent, create or tear down a workspace from a phone.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-home.png" alt="Grove's fleet dashboard: a flat, attention-sorted grid of workspace cards behind a session rail listing every workspace by recency" />
        <figcaption>The fleet, newest activity first.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-workspace.png" alt="A Grove workspace page with a session rail, agent transcript and work panel" />
        <figcaption>The three zone workspace shell. Rail, transcript, work panel.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-inbox.png" alt="Grove Inbox showing a dark conversation list with category tabs, labels and attachment pills beside an open agent thread on a light reading sheet with an inline rollout question and file previews" />
        <figcaption>Inbox. Answer agent mail, inline questions and attached files on your schedule.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-usage.png" alt="Grove's usage audit: a coverage bar naming each indexed source, tiles for sessions, turns, tool calls, files changed, projects and accounts, a daily token heatmap, and a weekly mix chart split by agent">
        <figcaption>Coverage, the headline tiles, a year of daily tokens, and the subscription windows.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-usage-detail.png" alt="The lower half of Grove's usage audit: a per-model breakdown with token counts and a table of the most recent sessions">
        <figcaption>Further down the usage page: what each model cost you, and the sessions behind the totals.</figcaption>
      </figure>
    </div>
  </div>
  <div class="swiper-pagination"></div>
  <div class="swiper-button-prev"></div>
  <div class="swiper-button-next"></div>
</div>

## Starting a workspace

The landing route is a composer, not a dashboard ([`launch-surface.tsx`](repo:webapp/components/grove/launch/launch-surface.tsx)). Type the task and send it.

- Project, directory, agent, model, runtime and branch fill from the [configuration cascade](features-cascade.md) as pills. Touch one to change it.
- The Agent pill carries **Session mode** for Claude Code, Codex and OpenCode, a [native session](configure-agents.md#native-sessions-and-terminal-twins) or the terminal.
- **Custom…** on the model pill takes any typed id, forwarded unchanged.
- **More options** opens the [full create form](#creating-a-workspace). **Go to fleet** shows everything running.

## The tour

The [guided tour](repo:webapp/components/grove/onboarding/steps.ts) opens once per browser on your first visit.

- It walks the composer as a sample brief is typed and the project and agent menus open, annotation with a sample photo, a fictional **Sample ·** workspace served in your browser with tickets, artifacts and a diagram, then **Inbox** with a sample decision thread and file previews, and finally the rail.
- On the Fleet board, sample cards move between phases. The final step links to [Grove Issues on GitHub](https://github.com/bearlike/Grove/issues) for bug reports and feature requests.
- The sample vanishes when the tour closes and nothing it typed is ever sent.
- **Take the tour** lives in the account menu. ++arrow-left++ and ++arrow-right++ move, ++escape++ leaves.

## The rail and the fleet

A collapsible rail ([`app-sidebar.tsx`](repo:webapp/components/grove/shell/app-sidebar.tsx)) runs down every route, and **Fleet** ([`fleet-dashboard.tsx`](repo:webapp/components/grove/fleet/fleet-dashboard.tsx)) is the same list as a grid of cards.

- The rail holds **New workspace**, search, a filter, then every workspace as one flat list by recency, each row an agent mark, title, `project · branch` and one glyph for what is most urgent. ++bracket-left++ hides it.
- The filter ([`fleet-filter.tsx`](repo:webapp/components/grove/fleet/fleet-filter.tsx)) is shared by rail and grid. **Needs attention**, agent state and project, each with a live count.
- Each card ([`workspace-card.tsx`](repo:webapp/components/grove/fleet/workspace-card.tsx)) says what this is, what is happening and how much it has done, with an attention badge when it needs you.
- Below the list sit **Inbox** (with an unread count for agent mail at `/inbox`, see [Inbox](features-inbox.md)), **Fleet**, **Usage** and the account menu with **Sessions**, **Gallery**, the theme toggle and sign out.

## Creating a workspace

**New workspace** and **More options** open one form ([`create-workspace-dialog.tsx`](repo:webapp/components/grove/fleet/create-workspace-dialog.tsx)). Project, title and agent are required, the rest falls through to the cascade.

- **Task**, the agent's first message, or blank to type it once the workspace opens.
- **Agent**, **Model**, and **Session mode** for Claude Code, Codex and OpenCode.
- **Runtime**, *Host* or *Container*, and **Brief**, whether Grove sends its own briefing.
- **Branch**, auto named from the title, an existing branch, or a new name.
- **Ticket**, an issue on Gitea, GitHub or Linear to [publish progress to](features-ticket-providers.md).

## Working in a session

Three zones. The rail, the transcript, and a work panel ([`work-panel.tsx`](repo:webapp/components/grove/workspace/work-panel.tsx)) with a tab per question.

| Tab | What it shows |
|---|---|
| **Terminal** | The agent's live tmux pane. For a native workspace it is **Stream**, the worker's event log, one frame per line. |
| **Changes** | Divergence from the base branch, working tree churn, commits since the fork point. |
| **Files** | The per file diffs the agent reported. |
| **Info** | Task progress, tickets with their phases, [artifacts](features-artifacts.md), activity metrics, identity, timeline, and the lifecycle actions. |
| **Controls** | The model switch, a copyable attach command, a public share link, and the agent's slash commands, skills and MCP servers. |
| **Diagram** | One `.drawio` file in draw.io, editable while collaboration is active. See [Diagram collaboration](features-diagrams.md). |
| **Notes** | Your own sticky notes on the session: Markdown, with files you attach or paste and preview in place. Click a note to edit it. |

- The header ([`shell-header.tsx`](repo:webapp/components/grove/shell/shell-header.tsx)) carries the title, live status, **Interrupt** while it runs, and the pane switcher. Wide windows split, narrow ones open transcript first.
- **Pause**, **Resume**, **Respawn** and **Kill** live on the Info tab.
- The share link needs no login, reads the transcript read only until it expires or you revoke it, and takes a passcode.
- **Writing a note.** "Write a note..." opens a new one, and a click on any note's text edits it in place. There is no Save: a note is saved when you pause, and Escape, Cmd/Ctrl+Enter, "Done" or a click elsewhere closes it. The editor colours the Markdown as you type. A long note shows its first lines with "Show more", and one note is open in full at a time. A note left empty is removed. Each note keeps one of six soft background colours, so neighbours are easy to tell apart. A task item (`- [ ]`) ticks with a click, without opening the note. Attach, copy and delete are behind the note's "..." button, and a delete offers Undo for a few seconds.
- Notes are yours, not the agent's. They live in Grove's own state on the host you are signed in to, outside the workspace, and a share link never shows them. On a [federation](features-federation.md) they stay on the hub even when the session runs on a node. `grove notes` reads the same notes from a terminal, see the [CLI](use-cli.md).

## Steering the agent

The transcript ([`thread.tsx`](repo:webapp/components/grove/workspace/thread.tsx)) shows your messages, the agent's replies, and tool calls grouped into collapsible runs.

- The composer stays enabled while the agent works. ++enter++ sends, ++shift+enter++ makes a new line, **Interrupt** stops it mid turn.
- A live question is a card in the thread's footer ([`pending-question.tsx`](repo:webapp/components/grove/workspace/pending-question.tsx)). A single choice sends on tap, anything else shows **Submit**.
- A message sent mid turn joins a collapsed queue with a count in its header.
- A **Watches** card beside the queue lists what the workspace is waiting on: CI, timers, commands, and a standing watch for each attached ticket. Each row says whether it is running, fired, expired, cancelled or undeliverable. See [Watches](features-watches.md).
- Paste a screenshot, annotate it, and the agent is handed the path. See [Attachments and annotation](features-attachments.md).
- Type `/` for commands. Your [Grove commands](configure-agents.md#grove-commands) are listed there beside `/compact`, and each one runs its steps in order.

## Dictation and read-aloud

Speak a message instead of typing it, and have an answer read back. Both work in every workspace and on the landing composer, and both appear only when the daemon has a speech key. See [Setting up speech](#setting-up-speech).

- The **mic** in the composer starts a recording. Click it, talk, then choose **Done** to keep it or **Cancel** to throw it away.
- **Cancel** discards the recording and uploads nothing, so changing your mind costs nothing.
- **Done** uploads the whole recording once, transcribes it, and inserts the text into your draft. Nothing is sent until you send, so you can edit the words first.
- Transcription is not live. You see the text when you finish, never a half-heard sentence.
- The **speaker** under each assistant answer plays it aloud. Click it again to stop.

## The Session Catalog

**Sessions**, in the account menu, lists every agent session on the machine, searchable by title, location, agent kind or branch. Open one and the conversation renders read only. [Session history](features-activity.md#session-history) covers the same ground in the TUI and CLI.

## The Gallery

**Gallery**, beside Sessions, is every `.drawio` in any repository Grove knows, tracked, untracked or drawn under a workspace's `.grove/attachments/`.

- Each card shows the first page and the session that produced it. Its menu opens a read only viewer, downloads the file, exports a PNG, and opens the owning workspace or session.
- Editing stays in the workspace's own tab, see [Diagrams](features-diagrams.md).

## The usage audit

**Usage** answers what the fleet spent, derived from transcripts on disk, so it needs no invoice and works offline.

- Tiles count sessions, turns, tool calls, failures and files changed. A heatmap shows a year of daily tokens, breakdowns split any metric by provider, project, model, tool or token class, and a table lists the sessions behind the totals.
- **Clock time** counts concurrency once. **Compute time** sums every sub agent, so six agents can bill more compute than the session lasted.
- Cost is labeled a **partial estimate** when some sessions cannot be priced. Missing rates stay unknown, never free.
- Subscription windows sit beside the spend, and the same sessions become traces under [telemetry and tracing](features-telemetry.md).

## Running it

The dashboard is two processes. A daemon exposing Grove's engine over HTTP, and a Next.js app the browser talks to. The PyPI package ships the app prebuilt, together with the Node.js runtime that serves it.

```bash
grove daemon serve              # terminal 1, loopback, port 7421
grove web                       # terminal 2, serves the app on 127.0.0.1:3000
grove web --host 0.0.0.0        # or reachable from a phone on your LAN
```

- Open <http://127.0.0.1:3000>, or `http://<machine-ip>:3000` from a phone once you [pair](use-auth.md) it. `grove web --daemon-url` (or `GROVE_DAEMON_URL`) points it at a remote daemon.
- From a source checkout, `make webapp-bundle` stages the copy `grove web` runs, built on Grove's own Node. `./tools/reinstall.sh` does that and restarts the service in one step.
- The browser only calls the web app's own origin. Next.js proxies each call to the daemon with the paired session's token, a receptionist carrying each request to the back office. See [Authentication & pairing](use-auth.md) and the [`webapp/` README](https://github.com/bearlike/Grove/tree/current/webapp) for the dev server.

```mermaid
flowchart TB
    Browser(["Browser<br/>LAN:3000"])
    Web(["Next.js<br/>0.0.0.0:3000"])
    Daemon(["Daemon<br/>127.0.0.1:7421"])
    Browser -->|http| Web
    Web -->|"http, /api/grove/* (BFF proxy)"| Daemon
```

## Always-on as a service

```bash
grove service install             # daemon and dashboard, now and at every login
grove service install --lan       # also reachable from a phone on your network
grove service uninstall           # stop both and remove them
loginctl enable-linger "$USER"    # Linux only: survive logout on a remote host
```

`grove setup` runs the first line as one of its steps. The services use the manager your machine already has, launchd on macOS and systemd on Linux. The dashboard service runs `grove web`, so it serves whatever version is installed on the Node that ships with it. A daemon hiccup reports unreachable without taking the dashboard down. After `uv tool upgrade grove-factory`, run `grove service install` again to restart both. From a checkout, `./tools/reinstall.sh` rebuilds and restarts everything on either platform. For other ports on Linux, a checkout's `make systemd` takes `DAEMON_PORT=7777 WEBAPP_PORT=3030`.

## Reaching it from outside the network

The daemon's loopback bind is deliberate, so forward the web app's port instead.

```bash
ssh -N -L 3000:127.0.0.1:3000 you@remote-host
```

Tailscale, WireGuard or a reverse proxy work the same way. Widening the daemon's bind is the wrong lever, see the [security model](use-auth.md#the-security-model).

## Fetching model prices

Each pricing source pairs a LiteLLM API base URL with the name of an environment variable holding its key, which the daemon behind the web **Refresh** button must also see.

```json
{
  "usage": {
    "pricing": {
      "sources": [
        {
          "base_url": "https://gateway.example.com/v1",
          "token_env": "GROVE_PRICING_API_KEY"
        }
      ],
      "aliases": {
        "team-fast": "priced-model"
      },
      "models": {
        "priced-model": {
          "input": 2,
          "output": 10,
          "cache_read": 0.2,
          "cache_write": 2.5
        }
      }
    }
  }
}
```

- Manual prices are USD per million tokens and override fetched entries. Aliases are explicit, and conflicting prices for one model are withheld until you override.
- `grove usage backfill` refreshes usage and prices from stored counts and never exports a transcript.

## Setting up speech

Everything lives in the `speech` block of your config. `base_url` is any OpenAI-compatible endpoint, and `api_key_env` names the environment variable that holds the key, so the key itself never enters the file. Model and voice ids are passed through unchanged. Restart the daemon after a change, because it reads this once at start.

```json title="~/.config/grove/config.json"
{
  "speech": {
    "base_url": "https://gateway.example/v1",
    "api_key_env": "GROVE_SPEECH_API_KEY",
    "stt_model": "whisper-1",
    "tts_model": "tts-1",
    "voice": "alloy"
  }
}
```

```bash
export GROVE_SPEECH_API_KEY=...   # in the daemon's environment
```

## See also

- [Authentication & pairing](use-auth.md): how a new device gets access.
- [CLI](use-cli.md): `grove daemon serve` and `grove auth`.
- [Agent activity and sessions](features-activity.md): the signals behind the rail and terminal pane.
- [Status semantics](features-status.md): what each glyph and color means.
- [`webapp/` README](https://github.com/bearlike/Grove/tree/current/webapp): the contributor surface.
