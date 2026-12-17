---
name: keeping-a-todo-in-grove
description: Use when working inside a Grove workspace with no native todo or task tool (no TodoWrite, update_plan or task board), or when asked for a todo file or a written plan of the work. Covers keeping the checklist as one Markdown file, what each item must say (what, why, how, impact), attaching it as a Grove artifact so a person opens it from the dashboard, and keeping it current. For phase reporting and the rest of the workspace contract use working-in-grove.
---

# Keeping a todo in Grove

Somebody watching the fleet reads your todo list to learn what is being done,
what is left and why. Most harnesses give you a todo tool, and Grove publishes
what that tool records. When yours has none, keep the same list as a file and
attach it, so it is one click from the dashboard instead of buried in your
transcript.

## Where the file lives

```bash
mkdir -p .grove/attachments
$EDITOR .grove/attachments/todo.md
grove artifacts attach .grove/attachments/todo.md --title "Todo"
```

`.grove/attachments/` is inside your worktree and never reaches git, so the file
is never part of your diff. Attach it once, on your first turn and before your
first edit. Grove stores the pointer and not a copy: every later edit is what
the dashboard shows. Over MCP, call `grove_attach_artifact` with the same path.
Inside a container with no route to Grove, ask the orchestrator to attach the
host path. If you mail this todo to a person's Inbox, reuse its existing
artifact id from `grove artifacts list` in `inbox.artifacts` (see
`working-in-grove`); do not create a duplicate copy or mail every update.

## What the file says

A todo is a short, ordered account of the work that a person can read in one
pass. Each item answers four questions. Leave one out and the reader has to ask
you.

| Part | The question it answers |
|---|---|
| **What** | The action, as one line a stranger understands |
| **Why** | The reason it is needed. Drop the item if you cannot name one |
| **How** | The approach, in a sentence. Not the commands |
| **Impact** | What it touches and who could notice: files, callers, users, data |

```markdown
# Todo: retry on a dropped upload

Goal: an upload that loses its connection resumes instead of starting over.

## Now
- [ ] **Resume from the last acknowledged chunk**
  - Why: a 2 GB upload restarts from zero on any network blip.
  - How: persist the chunk offset per upload id and send `Range` on reconnect.
  - Impact: `uploader/client.py` and its callers; the server already accepts `Range`.

## Next
- [ ] **Cover the reconnect path with a test**
  - Why: nothing fails today when the offset is ignored.
  - How: a fake server that drops the socket after two chunks.
  - Impact: tests only.

## Done
- [x] **Confirm the server honours `Range`**: it does, checked against staging.

## Not doing
- Parallel chunk uploads. Nobody asked, and it changes the server contract.
```

## Keeping it honest

- **One item is in progress.** Move it to Done the moment it is done, with what
  you found in one line.
- **Order is the plan.** The reader takes the top of Now as what you are doing.
- **Write down what you decided not to do.** It answers the question before it is asked.
- **Give each meaningful piece of work its own item.** A discovery, a change, a
  verification step or a delivery step. Never one item per command or per file.
- **Rewrite it when the plan changes.** A stale list says work remains when it
  does not.
- **Say the limits.** An item you cannot finish stays in the list, marked
  blocked, with the reason.

Keep the file short. It is a catalog of actions, and the detail belongs in the
code, the commit and the pull request.
