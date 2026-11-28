# Setup

## One command from install to a running Grove

`grove setup` is the first command to run after an install. It looks at what your machine already has, asks up to four questions, and leaves you with a dashboard address and a shell that knows `grove`. Think of the wizard a desktop app shows once, except every screen is also a flag.

```text title="grove setup"
Grove setup

Found on this machine
  ✓ git               git version 2.50.1
  ✓ tmux              tmux 3.8
  ✓ claude            ~/.local/bin/claude (2.1.333 (Claude Code), 4 models)
  - codex             not installed
  ✓ opencode          ~/.local/bin/opencode (opencode v2.4.3, 26 models)
  - containers        unavailable (docker daemon), using this machine

Which agents should Grove offer?
  1. Anthropic Claude Code (claude)
  2. OpenCode (opencode)
Numbers separated by commas, "all" or "none" [all]:

Run Grove in the background, starting at login?
  1. Yes, and open the dashboard from this machine only
  2. Yes, and from other devices on my network too
  3. No, I will start them myself
Choice [1]:

Teach claude and opencode to use Grove (skills and an MCP server)? [Y/n]:
Set up zsh: put grove on your PATH and install tab completion? [Y/n]:

Setting up
  ✓ agents            claude, claude-terminal, opencode, opencode-terminal, shell
  ✓ services          com.grove.daemon, com.grove.webapp running
  ✓ claude skills     ~/.claude/skills
  ✓ claude MCP server Added stdio MCP server grove
  ✓ opencode skills   ~/.config/opencode/skills
  ✓ opencode MCP server MCP server "grove" added to ~/.config/opencode/opencode.json
  ✓ PATH              grove is on your PATH
  ✓ completion        ~/.local/share/zsh/site-functions/_grove

Done.
  Dashboard  http://127.0.0.1:3000
             The first visit asks to pair. Approve it here with
             `grove auth pending` and `grove auth approve <id>`.
  Terminal   cd your-repo && grove
```

## Run it

A fresh install is not always on your `PATH` yet, so the first run names Grove the way your installer does.

```bash
uvx --from grove-factory grove setup    # installed with uv
~/.local/bin/grove setup                # installed with pipx
python3 -m grove setup                  # installed with pip
grove setup                             # any install, once grove is on your PATH
```

- Every form runs the same installed Grove. Setup then puts `grove` on your `PATH`, so the short form works in each new shell.
- It is safe to run again. A second run changes only what differs, and a hand-edited service file is kept beside the new one as a `.bak`.
- Each step prints its own line. One step failing does not stop the rest, and the exit code is non-zero only when the agents or the services step failed.
- Without a terminal it asks nothing and takes every default, so a script and a person run the same command.
- To undo the services step, run `grove service uninstall`.

## What it asks

There are at most four questions, and the default for each is to do it.

- **Agents.** Setup lists the agent CLIs it found among Claude Code, Codex and OpenCode, each with the version and the number of models that CLI reports. An agent you already use needs nothing more. Grove runs it with the providers, models and login it has, so an existing OpenCode setup works as it is. The ones you pick become your roster, so every picker in the TUI and the dashboard offers what this machine can run. Setup only adds agents and never removes one you configured yourself.
- **Background services.** The daemon and the web dashboard start now and at every login, under launchd on macOS and systemd on Linux. You choose this machine only, your network too, or neither.
- **Skills and MCP.** Setup installs Grove's skills and registers Grove's MCP server with each agent you picked, through that agent's own `mcp add` command, so those agents can drive Grove themselves.
- **Your shell.** Setup puts `grove` on your `PATH` and installs tab completion for zsh, bash or fish. The `PATH` edit is made by uv or pipx, whichever installed Grove, and Grove never writes to your shell profile itself.

## What it leaves alone

Setup copies nothing out of your agents, because Grove launches the ones you already use.

- Grove runs your own `claude`, `codex` and `opencode`. Their sign-in, providers, default model and MCP servers already apply to every Grove session.
- A missing Docker is not an error. Workspaces run on this machine, and [containers](features-containers.md) become available when Docker is.
- `git` and `tmux` are required, and setup only reports them. It prints the install command for a missing one and carries on.
- Windows has neither launchd nor systemd, and no shell Grove completes, so setup skips both there. Inside WSL2 it behaves as it does on Linux.

## Run it unattended

Every question is a flag with an environment twin, and `--yes` answers the rest with their defaults.

```bash
grove setup --yes                              # every default
grove setup --yes --services off --no-shell    # a CI runner or a container
GROVE_SETUP_AGENTS=claude grove setup --yes    # the same answers from the environment
```

| Question | Flag | Environment variable | Default |
|---|---|---|---|
| Agents | `--agents all`, `none` or a list such as `claude,opencode` | `GROVE_SETUP_AGENTS` | every agent CLI found |
| Background services | `--services local`, `lan` or `off` | `GROVE_SETUP_SERVICES` | `local` |
| Skills and MCP | `--skills` or `--no-skills` | `GROVE_SETUP_SKILLS` | on |
| Your shell | `--shell` or `--no-shell` | `GROVE_SETUP_SHELL` | on |

Naming an agent that is not installed is refused, so a provisioning script cannot believe an agent was set up when it was not.

## See also

- [Get Started](getting-started.md): install Grove first.
- [CLI](use-cli.md#grove-setup): `grove setup` and `grove service` beside every other command.
- [Web dashboard](use-webapp.md#always-on-as-a-service): what the background services run.
- [Authentication & pairing](use-auth.md): the pairing step on the first dashboard visit.
- [Agents](configure-agents.md#hiding-the-built-ins): the roster setup writes and how to change it.
