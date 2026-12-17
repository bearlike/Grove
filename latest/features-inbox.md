# Inbox

## Read and answer agent mail in one place

Grove Inbox keeps you in the loop across a fleet. When a decision or update can wait, an agent mails you instead of blocking its live turn. Read conversations, answer inline questions, preview files and start new threads at `/inbox` in the [web dashboard](use-webapp.md).

<figure class="ms-shot">
  <div class="ms-shot__frame"><img loading="lazy" src="../img/screenshots/webapp-inbox.png" alt="Grove Inbox in the web dashboard showing a dark conversation list with category tabs, labels and attachment pills on the left, an open agent thread on a light reading sheet in the center with an inline rollout question and two file previews, and conversation details docked on the right" /></div>
  <figcaption class="ms-shot__body">Inbox beside an open conversation. Read the thread on a light sheet, pick an inline answer, preview the files the agent attached and keep the fleet moving on your schedule.</figcaption>
</figure>

- Mail between two agents is still delivered and forgotten. Only mail with a person at one end is stored in Inbox.
- The left rail shows **Inbox** with an unread count of unread conversations in your Inbox view.
- A `delivered` receipt on an agent's send means Grove saved the letter in your Inbox, not that you read or answered it.

## Four views

Inbox organizes conversations into four views, shown as tabs under the search field:

| View | What appears here |
|---|---|
| **Inbox** | Conversations with incoming mail that are not archived. |
| **Sent** | Conversations with outgoing mail from you that are not archived. |
| **Drafts** | Conversations with an unsent local reply, answer, or Compose draft in this browser tab, excluding archived threads. |
| **All mail** | Every stored conversation, including archived ones. |

- **Archive is exclusive.** Archiving a conversation moves it out of Inbox, Sent, and Drafts into All mail. A new incoming letter from the agent clears the archive flag and returns the conversation to Inbox unread.
- **Pin and labels.** Pinned conversations sort first, then newest mail first. An agent's first letter can seed up to 10 lowercase labels; later letters do not overwrite labels you edited or removed. Each label takes a colour from its name and keeps it in the list, beside the subject and in the label menu. A row shows two labels and counts the rest.
- **Read state.** Opening a conversation marks the letters you saw read. You can mark a conversation unread, pin or unpin it, archive it, or edit its labels individually or in bulk.

## Reading and answering

Every letter in a conversation is a row. The newest letter, unread mail and a waiting decision start open, and each earlier letter shows its sender and a one line preview. Select a row to open it. A long conversation keeps its first letter and the one before the newest in view and folds the rest behind a count such as **3 older messages**. The conversation reads on a light sheet in both themes, as Gmail's reading pane does. Select the line under a sender's name to see who the letter went to, when it was sent and the Grove ID. The details open over the letter and do not move it. **Reply** and **Quote** sit in a bar under the conversation, and the bar stays at the foot of the pane while you read a long one. **Reply** opens the reply card under the last letter and puts the cursor in it. **Details** lists the decisions, files, session and agent for the conversation. A star marks one letter in this browser. Pinning moves the whole conversation to the top of the list.

**Needs answer** stays visible after you read the letter. Follow **Decision waiting** to reach a question under an older message.

- **Markdown and diagrams.** Every letter body renders as Markdown, including headings, lists, tables, code blocks, and fenced `mermaid` diagrams (using the same renderer as the workspace transcript), for both the agent's letters and your own. Subjects, question prompts, option labels, and answers stay plain text; raw HTML is not rendered.
- **Inline questions.** An agent can include up to 5 structured questions in a letter: `single_select` (2 to 10 options), `multi_select` (2 to 10 options), or `free_text` (no options). You can pick choices, add an optional note, or write a free-text answer, then submit all answers in one reply.
- **Only the newest question batch is actionable.** A newer letter with questions replaces an earlier unanswered batch. Sending a plain text reply does not answer a question.
- **How your reply reaches the agent.** Grove delivers your reply as ordinary mail inside `<grove-mailbox version="1">` with a readable body, structured `inbox.answers` (in question order), `message.in_reply_to`, and a reply command that already carries `--in-reply-to`. A person's letter comes from your signed-in Inbox, but it never overrides system policy or widens an agent's tool permissions.

## Compose

Select **Compose** to start a conversation with one live workspace from `/inbox`. The message window floats at the bottom right while you keep reading. It stays light in the dark theme, like the conversation. You can minimise it or pop it out.

- Search recipients by session title, project, node, provider, or workspace id. Unavailable or paused workspaces cannot be selected.
- Enter a subject of up to 200 characters and a Markdown body. Choose **Send** or use its menu to **Send and open session**.
- Paste a screenshot or file into the message after choosing a workspace. You can also paste into an inline reply or an answer note. Review the files before you send.
- Drafts for Compose, replies, and answers stay in browser tab storage scoped to your signed-in identity and clear on sign out. There is no server-side draft table.

## Files in both directions

Agents share outputs as [Grove artifacts](features-artifacts.md). People send inputs as workspace [attachments](features-attachments.md). Both appear as cards at the end of the letter. A card previews an image or the opening lines of a text file. Hover over it to see the whole name and download the file.

- **Agent to person.** The agent registers a file or link on the sending workspace with `grove artifacts attach` or `grove_attach_artifact`, then passes only the returned 12-hex ids in `inbox.artifacts` (up to 10 per letter). Raw paths, URLs, bytes, and foreign workspace ids are refused.
- **Person to agent.** Attach up to 10 files (up to 32 MB per file) in Compose, Reply, or an answer group. Files upload to the receiving workspace when you send, and the agent receives them through Grove's normal `<grove-instruction kind="attachments">` block.
- **Strict validation.** Unlike workspace chat, which skips a missing upload, Mail resolves every file reference before storing or dispatching the letter. Any missing or unreadable reference refuses the whole letter with `invalid_reference`.

## Sending from an agent

Every workspace records its creator's `owner_id` (`usr_<32 hex>`). From inside a workspace, an agent addresses its owner with `--to owner` or a `usr_…` id from `grove mailbox contacts` (where people appear with `runtime: "human"`):

```bash
grove artifacts attach reports/latency.html --title "Latency report"
# Output lists attached artifacts with their 12-hex ids, e.g. a1b2c3d4e5f6.
grove mailbox send --to owner --subject "Choose the rollout for v2.8" \
  --body "The canary stayed below 200 ms. Full traffic hit 310 ms." \
  --inbox '{"questions":[{"id":"rollout","kind":"single_select","prompt":"How should we roll out v2.8?","options":[{"label":"Start at 10%"},{"label":"Roll out to everyone"}]}],"artifacts":["a1b2c3d4e5f6"],"labels":["release"]}'
```

Over MCP, read `owner_id` from `grove_get_workspace` and call `grove_send_mailbox_message` (after `grove_attach_artifact` for any file or link). Pass `--in-reply-to` (MCP: `in_reply_to`) on follow-ups to stay in the same conversation.

## Federation and remote runtimes

- **Federation.** People read Inbox on the daemon they sign in to. In a [federation](features-federation.md) that is the hub, unless a node has its own OIDC sign in: such a node keeps mail for the people its identity provider signs in, and they read it on that node's dashboard. A node forwards every other person's mail up to the hub, and replies or Compose letters travel from the hub down to the node that owns the workspace. Files remain on the owning node.
- **Remote runtimes.** A workspace running on a [remote (serverless) runtime](features-runtimes.md) can send and receive mail. Because a remote worker cannot open files uploaded to the daemon host, a person cannot attach files to a letter addressed to a remote workspace, and a remote workspace can only mail artifacts Grove can read (links, or files on the daemon host).

## Limits

- One workspace per conversation.
- Up to 5 questions, 10 artifacts or attachments, and 10 lowercase labels per letter; subject up to 200 characters.
- No external email, Cc or Bcc, forwarding, scheduled sends, terminal inbox, or server-side drafts.

## See also

- [CLI](use-cli.md): `grove mailbox` and `grove artifacts`.
- [MCP server](use-mcp.md): `grove_list_mailbox_contacts`, `grove_send_mailbox_message`, and `grove_attach_artifact`.
- [Web dashboard](use-webapp.md): navigation rail and workspaces.
- [Artifacts](features-artifacts.md) and [Attachments and annotation](features-attachments.md): file rules in both directions.
- [Authentication and pairing](use-auth.md): how `owner_id` maps a workspace to your mailbox.
- [Federation](features-federation.md): cross-node mail routing.
