# Artifacts

## Open what the agent produced

An artifact is a file or a link an agent attaches to its workspace, so the plan, the report or the diagram is one click from the dashboard instead of a path in a chat message.

<figure class="ms-shot">
  <div class="ms-shot__frame"><img loading="lazy" src="../img/screenshots/webapp-artifacts.png" alt="A Grove workspace page with the Info tab open. Under the Tickets card an Artifacts card lists a Markdown plan, a draw.io diagram, a Python report and an external link, each with its own icon." /></div>
  <figcaption class="ms-shot__body">The Artifacts card under Tickets. A file shows its type icon and a link shows its site's favicon.</figcaption>
</figure>

## Attach a file or a link

Think of an artifact as a bookmark the agent leaves on its workbench. Grove keeps the pointer, and the agent keeps the content.

- The agent runs `grove artifacts attach docs/plan.md`, or calls `grove_attach_artifact`, and the file appears on the workspace.
- A target that starts with `http://` or `https://` is a link. Anything else is a path to an existing file.
- An optional title replaces the file name on the card.
- Attaching the same target again changes nothing, and attaching it with a new title renames the row.
- You can attach and remove from the **Controls** tab too. One field takes a path or a link.
- To include a file or link in mail to a person's [Inbox](features-inbox.md), attach it on the sending workspace first and pass its 12-hex artifact id in `inbox.artifacts`. Mail validates every id before storing the letter and refuses the whole letter if any id is missing or unreadable.

## Read it in the dashboard

The **Info** tab lists every artifact directly under Tickets. Pinned artifacts come first and carry a pin mark, and within each group the most recently attached is on top. Under its name, a file shows where it is and when it last changed.

- A link opens in a new tab.
- A file opens in a read-only viewer. PDF, Word, Excel and CSV, PowerPoint, archives, email, ebooks, Markdown, code, images, audio and video render in the browser, with no conversion server.
- A `.diff` or `.patch` opens as a side-by-side diff with added lines in green and removed lines in red. A `.jsonl` opens as JSON. A Jinja template (`.j2`, `.jinja`, `.jinja2`) opens as the file it produces, so `plan.md.j2` renders as Markdown, and as plain text when only the suffix names it.
- DWG and DWF drawings, Typst sources and Adobe design files are not previewed. Their runtimes are large, and the CAD one is AGPL.
- A `.drawio` file opens in the same read-only diagram viewer the Gallery uses, with page tabs. A workspace can carry as many diagrams as it needs.
- The viewer reads the file each time it opens, and **Refresh** reads it again. An agent that keeps editing its plan never has to attach it twice.
- The viewer's header has find, zoom, print and download for the formats that support them.
- Artifacts are private to the dashboard. A public share link shows none of them.

## Right-click a row

Right-click an artifact for four actions. The **…** button that appears at the end of a row on hover opens the same menu.

- **Open in new tab** opens a file on a page of its own at `/w/<workspace>/artifacts/<id>`, which you can bookmark. The tab is titled with the artifact and its workspace. A link opens at its own address.
- **Edit title** renames the row. It keeps its place in the list.
- **Pin to top** keeps the artifact above the unpinned ones. **Unpin** puts it back. An artifact starts unpinned, and removing one drops its pin.
- **Remove** asks which you mean. **Remove reference** takes the artifact off the workspace and leaves the file where it is. **Delete file** also deletes the file from disk, which cannot be undone, and is offered only for a file inside the allowed directories. A link has no file, so it is only removed.

## Follow a file as it changes

Turn on **Auto-refresh** in the viewer and the document reloads when the file changes, at the place you were reading.

- The viewer asks every three seconds whether the file changed, and only while its tab is visible.
- An unchanged file costs one `stat` on the host and sends no bytes, so leaving it on is cheap.
- The choice is remembered in your browser and applies to every artifact.

## Which files can be attached

Grove serves a file only if it was attached, and attaches it only from a directory you allowed.

- The workspace checkout and the project root are always allowed.
- `/tmp` is allowed by default, for reports an agent writes outside the repository.
- A file anywhere else is refused, and so is a symlink that points outside those directories.
- The check runs again on every read. A file that later moves out of bounds stops opening.
- A file over 32 MB is refused.

## Configuration

`artifacts.roots` lists the extra directories. Set it in your user config or the project's `.grove/config.local.json`. A committed project config cannot set it, so a cloned repository cannot widen what the dashboard reads.

```json title="~/.config/grove/config.json"
{
  "artifacts": {
    "roots": ["/tmp", "~/notes"]
  }
}
```

## See also

- [CLI](use-cli.md): the `grove artifacts` commands.
- [MCP server](use-mcp.md): the two artifact tools.
- [Diagram collaboration](features-diagrams.md): editing a diagram with an agent.
- [Attachments and annotation](features-attachments.md): files you send to the agent.
