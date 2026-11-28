# OpenCode

## Control an OpenCode session from Grove

OpenCode 2 ships a headless HTTP server. Grove starts `opencode serve` on loopback, opens a session on it and follows that session's events, so you steer the work from the web dashboard, the TUI or MCP.

- **Grove needs OpenCode 2.** OpenCode 1 served a different API and is no longer supported.
- **The server is Grove's.** Grove starts it per workspace behind a password minted for that launch.
- **Grove names the session.** OpenCode accepts the id Grove picks, so a workspace always knows which session is its own and a respawn continues it.
- **The session carries the workspace's title.** OpenCode's own apps list it under the name it has in Grove, and renaming the workspace renames it there.
- **Your OpenCode setup is used as it is.** Providers, models, agents, skills, MCP servers and permissions come from your own OpenCode configuration.
- **Reasoning is a closed thought row.** What the model worked out between two tool calls sits with those calls and opens on a click. It is not printed as a reply.
- **The working line says what the step is.** Thinking, writing, or the tool that is running and what it was given, as OpenCode's own app shows it.
- **A message is queued, then delivered.** OpenCode accepts a prompt into the session's inbox and the agent picks it up at its next step.
- **Interrupt stops the running agent.** A long tool call ends without ending the session.
- **Approvals and questions come to you.** Grove shows a permission request or a question form and sends your answer back.
- **Compact, commands and model switches are the server's own verbs.** Nothing is typed into a terminal.
- **[Grove commands](configure-agents.md#grove-commands) run here too.** Each step waits for the server to say the agent has stopped.
- **The first task waits for the greeting.** Grove greets a new session before it sends your task, and queues the task behind that greeting so the two are never answered as one. Every later message steers: OpenCode hands it to the agent before its next model call, even while it is working.
- **A fork copies the conversation into a new worktree.** The source session is left untouched.
- **A conversation can move in from another agent.** Fork a Claude Code or Codex workspace onto an OpenCode agent and it carries on from the same history.
- **Grove's own tools reach the agent.** Grove adds its MCP server to the configuration of the server it starts, for that workspace only, and writes nothing to your files.
- **The todo list shows up.** OpenCode's todo tool is off by default. A native session switches it on for itself, and the checklist renders in Grove.

## Where Grove reads and writes

OpenCode keeps every session in one database and serves it over HTTP. Grove talks to the server it started and reads the database without ever writing to it.

```mermaid
flowchart LR
    G["Grove worker"] -->|"HTTP, per-launch password"| S["opencode serve"]
    S -->|"events"| G
    S -->|"writes"| DB["opencode/opencode.db"]
    DB -->|"read only"| D["Grove daemon"]
```

- **The server is loopback only.** Nothing else on the host can drive it without the password.
- **The event stream is shared by every session on the server.** Grove acts on its own session and on the sub-agents that session starts.
- **The transcript is read from the shared database.** Your history stays OpenCode's to manage, and a paused or killed workspace does not take its transcript with it.

## What the dashboard shows

| You see | Where it comes from |
|---|---|
| Working, waiting, blocked or failed | OpenCode closes every run with a marker naming how it ended |
| Tool cards with a duration and an exit code | OpenCode times each call and records a shell command's exit status |
| File edits as diffs | The `edit` and `write` tools |
| Questions as choice cards | The `question` tool and the form OpenCode raises for it |
| A compaction marker with its summary | OpenCode's own compaction record |
| The todo checklist | The `todowrite` tool |
| Messages still waiting to be delivered | OpenCode's own inbox, which holds a message until the agent takes it |
| Sub-agents under their parent | Each sub-agent is a session of its own that names its parent |
| Grove's reminders and mail from other agents as notices | Grove fences both, so neither counts as something you typed |
| Cost, time to first token and the context meter | Events from the owned server, on a native session only |

## Native and terminal

A native session is the default and gives you every control above. The terminal twin `opencode-terminal` runs OpenCode's own TUI in the pane instead.

| | Native `opencode` | Terminal `opencode-terminal` |
|---|---|---|
| First task | Sent as the first prompt | Passed as `--prompt` |
| Model at launch | The model you pick | OpenCode's configured model |
| Interrupt, compact, switch model from Grove | Yes | No, use the TUI |
| Answer approvals from Grove | Yes | No, answer in the TUI |
| Fork | Yes | No |
| Take a conversation from another agent | Yes | Yes |
| Resume another session by id | No, a native launch opens its own | Yes, with `--session` |
| Respawn after a crash | Continues the same session | Continues the same session |

OpenCode 2's TUI takes no model flag, so a terminal session starts on the model in your OpenCode configuration and you switch inside the TUI.

## Move a conversation into OpenCode

Fork a workspace onto an OpenCode agent and OpenCode continues the other agent's conversation in a new worktree. The source workspace keeps running.

```bash
grove fork a1b2 --agent opencode
```

In the web app, open a workspace's options menu, choose **Fork conversation** and pick the agent under **Another agent**.

Grove reads the source conversation with the reader it already uses for that agent and hands it to OpenCode's own `session import`. No transcript file is converted, and the source is never written.

| Carried | How it arrives |
|---|---|
| Your prompts and the agent's replies | As they were, in order and with their times |
| Tool calls with their arguments and results | Under OpenCode's own tool names where it has the tool, so the agent keeps calling tools that exist |
| A failed tool call | As a failed call with its error text |
| A compaction | As a compaction with its summary, so OpenCode sends the summary and what followed |
| Grove's notices and mail from other agents | As notices, never as something you typed |

Not carried:

- **Reasoning.** Claude Code records a signature without the text, and a provider may refuse reasoning it did not sign.
- **Sub-agent transcripts.** The call that started a sub-agent and its result are carried. The sub-agent's own session is not.
- **Images and other attachments.** Only text moves.
- **Uncommitted changes.** A fork branches from the source's branch.
- **A tool call still running at the moment of the fork.** It arrives as a failed call that says so.

The new session starts on the OpenCode agent's default model. Grove fails the fork if OpenCode stores fewer messages than it was given, so a workspace never launches into a partial history.

Moving a conversation out of OpenCode into another agent is not supported yet.

## Permissions

OpenCode decides when to ask. Grove answers a request with once, always or reject.

Add `--auto` to the command to approve every request that your OpenCode rules do not deny. A terminal session passes the flag to the TUI. A native session answers each request once on your behalf, because `opencode serve` does not accept the flag.

```json title=".grove/config.json"
{
  "agents": [
    { "name": "opencode", "command": "opencode --auto", "kind": "opencode" }
  ]
}
```

`--auto` lets the agent run commands and edit files without asking. Deny rules in your OpenCode configuration still apply.

## Configuration

```json title=".grove/config.json"
{
  "agents": [
    { "name": "opencode", "command": "opencode", "kind": "opencode" }
  ]
}
```

Pick a model in the create form, or pin one for an agent with `GROVE_OPENCODE_MODEL` on its `env`. Pin an OpenCode agent with `GROVE_OPENCODE_AGENT`. Leave both unset and Grove uses the model and default agent from your OpenCode configuration.

```json title=".grove/config.json"
{
  "agents": [
    {
      "name": "opencode-review",
      "command": "opencode",
      "kind": "opencode",
      "env": { "GROVE_OPENCODE_AGENT": "plan" }
    }
  ]
}
```

A model reads as `provider/model`, the ids `opencode models` prints. Add `#variant` to select a reasoning variant that model offers. Grove forwards whatever you name without validating it.

## Traces

With [telemetry](features-telemetry.md) enabled, Grove exports an OpenCode session to your OpenTelemetry backend as a trace of its own making.

| Span | What it carries |
|---|---|
| One agent span per turn | The turn's whole duration |
| One generation span per model call | The model, token counts with cache and reasoning, the time the call started, its first token and its end |
| One tool span per call | Arguments, result and duration |

Nothing else records an OpenCode session's content, so Grove owns it without being told. If you add an emitter of your own, hand the content back.

```json title=".grove/config.json"
{
  "telemetry": {
    "content_owner": { "opencode": "external" }
  }
}
```

OpenCode measures each model call, so a generation span here has a real width. Claude Code and Codex stamp a message once, and theirs are zero wide.

## Known limitations

- **No effort control.** OpenCode names its reasoning variants for each model, so Grove offers no single effort ladder. Select a variant with the model id instead.
- **A terminal session has a todo list only if you enable it.** Set `experimental.todo` to `true` in your OpenCode configuration. A native session needs nothing.
- **A remote workspace has no mirrored transcript.** The database is written in place and cannot be copied as it grows.
- **OpenCode acknowledges any model id.** A mistyped model is accepted and fails on the next request.

## See also

- [Agents](configure-agents.md) compares native, headed and headless launches.
- [Claude Code](agents-claude-code.md) and [Codex](agents-codex.md) are the other native adapters.
- [Agent activity and sessions](features-activity.md) covers what the transcript unlocks.
