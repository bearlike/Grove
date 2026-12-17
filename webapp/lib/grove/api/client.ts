import type {
  AgentSummaryView,
  ArtifactAttachRequest,
  ArtifactView,
  AttachmentView,
  BranchInfo,
  CommitSummaryView,
  CreateWorkspaceRequest,
  DashboardSnapshotView,
  HealthView,
  InboxComposeRequest,
  InboxListView,
  InboxModifyRequest,
  InboxReplyRequest,
  InboxThreadView,
  InboxUnreadView,
  MailboxDirectory,
  MailboxReceipt,
  ModelOptionView,
  NoteRequest,
  NoteView,
  ProvisionProgressView,
  QuestionAnswerItem,
  SessionControlsView,
  SessionDetailView,
  SessionSummaryView,
  TicketProviderView,
  TicketRef,
  TodoListView,
  ToolCallView,
  UpdateWorkspaceRequest,
  UsageActivityView,
  UsageBashInsightView,
  UsageBreakdownView,
  UsageFindingsView,
  UsageQuotasView,
  UsageRefreshView,
  UsageSeriesView,
  UsageSessionPageView,
  UsageSummaryView,
  CreateTokenRequest,
  CreatedTokenView,
  SessionView,
  WhoamiView,
  WorkspaceActivityView,
  WorkspaceDiffView,
  WorkspaceHistoryView,
  WorkspacePaneView,
  WorkspacePeekView,
  WorkspaceQueueView,
  WatchList,
  WorkspaceStateView,
  GalleryDocumentView,
  GalleryItemView,
  GalleryPreviewUploadRequest,
  GalleryPreviewView,
  TurnFeedbackRequest,
} from "./types";
import type { WorkspacePanelView } from "./panels";
import type { TranscriptionView } from "./types";
import type { SubagentFleetData } from "./fleet";
import type {
  DiagramDocumentView,
  DiagramOpenRequest,
  DiagramPreviewUploadRequest,
  DiagramPreviewView,
  DiagramStopRequest,
  DiagramUpdateRequest,
} from "./diagrams";
import type { components } from "./types.gen";
import { nodeSuffix, repoQuery, type RepoRef } from "./repo-ref";

/**
 * Base64 for a byte array, in chunks.
 *
 * The one-liner — `btoa(String.fromCharCode(...bytes))` — spreads one argument
 * per byte and overflows the call stack far below the 32 MiB the daemon
 * accepts, so it fails on exactly the files the limit was written for. Chunking
 * is the standard escape. Exported because it is the only pure part of an
 * upload and therefore the only part worth pinning.
 */
export function base64FromBytes(bytes: Uint8Array): string {
  const CHUNK = 0x8000;
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += CHUNK) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + CHUNK));
  }
  return btoa(binary);
}

/** A file artifact's bytes with the validator that says whether they are still current. */
export interface ArtifactBytes {
  readonly blob: Blob;
  /** The daemon's `ETag`, or `null` from a daemon that sends none. */
  readonly version: string | null;
}

/** Filters for listing conversations in the signed-in person's inbox. */
export interface InboxQuery {
  readonly view: "inbox" | "sent" | "all";
  readonly label?: string;
  readonly workspace?: string;
  readonly q?: string;
  readonly unread?: boolean;
  readonly files?: boolean;
}

const INBOX_PATH = "/mailboxes/inbox";
const INBOX_PAGE_LIMIT = 50;

export class GroveProtocolError extends Error {
  override readonly name = "GroveProtocolError";

  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
    /**
     * The REQUEST field a refusal is about, when the daemon names one (a
     * launch refusal does). Lets a create's 422 land on the control that owns
     * it, exactly as a preview problem does.
     */
    readonly field: string | null = null,
  ) {
    super(message);
  }
}

/**
 * The daemon has no record of this workspace — it was killed, here or anywhere.
 *
 * A fact about the subject, not a failed read: retrying cannot succeed, and a
 * surface about that workspace should leave rather than offer "Retry".
 */
export function isWorkspaceGone(error: unknown): boolean {
  return error instanceof GroveProtocolError && error.code === "workspace_not_found";
}

type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
type UsageFilters = Record<string, string>;
type WorkspaceDefaultsView = components["schemas"]["WorkspaceDefaultsView"];
type LaunchPreviewView = components["schemas"]["LaunchPreviewView"];
type LaunchOptionsView = components["schemas"]["LaunchOptionsView"];
type WorkspaceDefaultsSaveView =
  components["schemas"]["WorkspaceDefaultsSaveView"];
type DefaultsScope = components["schemas"]["DefaultsScope"];
type SharePolicyView = components["schemas"]["SharePolicyView"];
type ProjectView = components["schemas"]["ProjectView"];
type ProjectCandidatesView = components["schemas"]["ProjectCandidatesView"];
type AddProjectRequest =
  | components["schemas"]["CreateProject"]
  | components["schemas"]["CloneProject"]
  | components["schemas"]["AdoptProject"];
type SharePolicyUpdateRequest =
  components["schemas"]["SharePolicyUpdateRequest"];
type SendKey = components["schemas"]["SendKey"];
type SendKeysRequest = components["schemas"]["SendKeysRequest"];
type SessionOptions = { limit?: number; candidates?: boolean };
type UsageSessionOptions = {
  sort: string;
  limit: number;
  cursor?: string | null;
};
type ErrorEnvelope = { detail?: unknown };
type DaemonErrorDetail = { error: string; message?: string; field?: string };
type ValidationDetail = { loc?: unknown[]; msg?: string };

/** The browser-side daemon client; requests use the cookie-authenticated BFF. */
export class GroveClient {
  static readonly basePath = "/api/grove";

  static create(): GroveClient {
    return new GroveClient();
  }

  static paneStreamUrl(id: string): string {
    return `${GroveClient.basePath}/workspaces/${encodeURIComponent(id)}/pane/stream`;
  }

  /** The working loader's live-step stream; opening it IS the watch. */
  static liveStreamUrl(id: string): string {
    return `${GroveClient.basePath}/workspaces/${encodeURIComponent(id)}/live`;
  }

  static fleetStreamUrl(id: string, sessionId: string): string {
    const query = new URLSearchParams({ session_id: sessionId });
    return `${GroveClient.basePath}/workspaces/${encodeURIComponent(id)}/fleet/stream?${query}`;
  }

  /** Sidebar pins in newest-pin-first order, shared by every browser. */
  async getSidebarPins(signal?: AbortSignal): Promise<string[]> {
    return this.get("/sidebar/pins", signal);
  }
  async setSidebarPin(id: string, pinned: boolean): Promise<string[]> {
    return this.json(await this.fetch(pinned ? "PUT" : "DELETE", `/sidebar/pins/${encodeURIComponent(id)}`));
  }
  /**
   * Per-workspace notes in newest-created-first order.
   *
   * Notes live on the daemon the browser talks to, never on the workspace's
   * node, which is why the path is not under `/workspaces/`.
   */
  async listNotes(id: string, signal?: AbortSignal): Promise<NoteView[]> {
    return this.get(`/notes/${encodeURIComponent(id)}`, signal);
  }
  async saveNote(id: string, noteId: string | null, body: string): Promise<NoteView[]> {
    const request: NoteRequest = { body };
    if (noteId === null) {
      return this.postJson(`/notes/${encodeURIComponent(id)}`, request);
    }
    return this.putJson(`/notes/${encodeURIComponent(id)}/${encodeURIComponent(noteId)}`, request);
  }
  async deleteNote(id: string, noteId: string): Promise<NoteView[]> {
    return this.json(
      await this.fetch("DELETE", `/notes/${encodeURIComponent(id)}/${encodeURIComponent(noteId)}`),
    );
  }
  async attachNoteFile(id: string, noteId: string, file: File): Promise<NoteView[]> {
    const bytes = new Uint8Array(await file.arrayBuffer());
    return this.postJson(
      `/notes/${encodeURIComponent(id)}/${encodeURIComponent(noteId)}/files`,
      { name: file.name, content_base64: base64FromBytes(bytes) },
    );
  }
  async detachNoteFile(id: string, noteId: string, fileId: string): Promise<NoteView[]> {
    return this.json(
      await this.fetch(
        "DELETE",
        `/notes/${encodeURIComponent(id)}/${encodeURIComponent(noteId)}/files/${encodeURIComponent(fileId)}`,
      ),
    );
  }
  async getNoteFile(id: string, noteId: string, fileId: string): Promise<Blob> {
    const response = await this.fetch(
      "GET",
      `/notes/${encodeURIComponent(id)}/${encodeURIComponent(noteId)}/files/${encodeURIComponent(fileId)}`,
    );
    return response.blob();
  }
  async listWorkspaces(): Promise<WorkspaceStateView[]> {
    return this.get("/workspaces");
  }
  async getHealth(): Promise<HealthView> {
    return this.get("/healthz");
  }
  async getWhoami(): Promise<WhoamiView> {
    return this.get("/whoami");
  }
  /** The caller's own session: its `subject` is who "mine" means. */
  async getMe(): Promise<SessionView> {
    return this.get("/auth/sessions/me");
  }
  /** Active sessions and personal API tokens visible to the caller. */
  async listAuthSessions(): Promise<SessionView[]> {
    return this.get("/auth/sessions");
  }
  /** Mint a named, fixed-expiry personal API token (plaintext shown once). */
  async createApiToken(req: CreateTokenRequest): Promise<CreatedTokenView> {
    return this.postJson("/auth/tokens", req);
  }
  /** Revoke one of the caller's sessions or personal API tokens. */
  async revokeAuthSession(sessionId: string): Promise<void> {
    await this.fetch("DELETE", `/auth/sessions/${encodeURIComponent(sessionId)}`);
  }
  async getWorkspace(id: string): Promise<WorkspaceStateView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}`);
  }
  async getPeek(id: string): Promise<WorkspacePeekView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/peek`);
  }
  /**
   * One workspace's activity row — the per-workspace half of `/activity`.
   *
   * Same `WorkspaceActivityView` the fleet snapshot carries for this id, so a
   * page holds one shape whether the row arrived here or on the stream. It
   * exists because reading a session id off the cross-project snapshot made a
   * page about ONE workspace wait for every workspace on the host.
   */
  async getWorkspaceActivity(id: string): Promise<WorkspaceActivityView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/activity`);
  }
  /** The harness's own steer queue — bounded, fetch-on-demand; the ~1 Hz tick carries only its depth. */
  async getQueue(id: string): Promise<WorkspaceQueueView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/queue`);
  }
  /** Every watch whose callback lands in this workspace, settled ones included. */
  async getWorkspaceWatches(id: string): Promise<WatchList> {
    return this.get(`/watches${this.suffix(new URLSearchParams({ workspace: id }))}`);
  }
  async getSubagentFleet(id: string, sessionId: string): Promise<SubagentFleetData> {
    const query = new URLSearchParams({ session_id: sessionId });
    return this.get(`/workspaces/${encodeURIComponent(id)}/fleet${this.suffix(query)}`);
  }
  /**
   * The agent's current plan/checklist — fetch-on-demand; 404s
   * `agent_session_not_found` when there is no session at all.
   *
   * A todo write is a full REWRITE, so this route is the whole answer — and it
   * is NOT derivable from the transcript any more, whose windowed tail
   * routinely contains no todo entry at all.
   */
  async getWorkspaceTodo(id: string): Promise<TodoListView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/todo`);
  }
  /**
   * What the agent's own control surface measured and its transcript cannot say
   * — a command's real exit code and duration, the model's context window.
   *
   * `/todo`'s sibling in refusal (404 `agent_session_not_found`) but NOT in cost:
   * this spawns a subprocess daemon-side, so it is read on open and on demand and
   * is deliberately given no poll interval. `supported: false` is the ordinary
   * answer — only a Codex agent opted into `app_server` reports anything, and
   * Claude Code publishes no such surface at all.
   */
  /**
   * Every name this workspace has held, every progress claim it reported, and
   * every ticket it was attached to — from a store that outlives the workspace.
   *
   * An EMPTY view is the ordinary answer, not a failure: recording is
   * forward-only, so a workspace created before this shipped has nothing. The
   * 404 means the workspace itself is unknown, exactly like `/todo`'s.
   *
   * Read on demand and given no poll interval. Nothing on `/events` carries
   * these rows, but they only change when the agent reports a NEW claim — and
   * the claim it is reporting right now is already on the Task card, live.
   */
  async getWorkspaceHistory(id: string): Promise<WorkspaceHistoryView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/history`);
  }
  async getWorkspacePanels(id: string): Promise<WorkspacePanelView[]> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/panels`);
  }
  /**
   * The workspace's diagram — the latest bytes ON DISK, never a browser draft.
   *
   * 404s when the workspace has no descriptor or the file has gone; the tab is
   * mounted from the descriptor on the workspace record, so that is a real
   * state rather than a race.
   */
  /**
   * `signal` is how a read is SEQUENCED against a write.
   *
   * A GET issued before a PUT answers after it with pre-write bytes, and no
   * amount of comparing revisions afterwards can tell that apart from somebody
   * else having written the file — the two are identical on the wire. The
   * caller therefore cancels the in-flight read before it writes, so the stale
   * answer is never delivered rather than being detected and discarded.
   */
  async getDiagram(
    id: string,
    repo: string,
    signal?: AbortSignal,
  ): Promise<DiagramDocumentView> {
    return this.get(`${this.diagramPath(id)}${this.repoSuffix(repo)}`, signal);
  }
  async openDiagram(
    id: string,
    repo: string,
    request: DiagramOpenRequest,
  ): Promise<DiagramDocumentView> {
    return this.postJson(
      `${this.diagramPath(id)}${this.repoSuffix(repo)}`,
      request,
    );
  }
  /**
   * Replace the file, only if `expected_revision` is still what is on disk.
   *
   * Conditional by construction: a stale revision answers 409 and writes
   * nothing, which is what makes two browsers — or a browser and an agent —
   * safe without a merge. `session_id` fences a write issued before a stop or a
   * reopen retired that collaboration.
   */
  async updateDiagram(
    id: string,
    repo: string,
    request: DiagramUpdateRequest,
  ): Promise<DiagramDocumentView> {
    return this.putJson(
      `${this.diagramPath(id)}${this.repoSuffix(repo)}`,
      request,
    );
  }
  async stopDiagram(
    id: string,
    repo: string,
    request: DiagramStopRequest,
  ): Promise<DiagramDocumentView> {
    return this.postJson(
      `${this.diagramPath(id)}/stop${this.repoSuffix(repo)}`,
      request,
    );
  }
  /** A rendered first page is keyed to the exact acknowledged document revision. */
  async saveDiagramPreview(
    id: string,
    request: DiagramPreviewUploadRequest,
  ): Promise<DiagramPreviewView> {
    return this.postJson(`${this.diagramPath(id)}/preview`, request);
  }
  async getDiagramPreview(id: string): Promise<DiagramPreviewView> {
    return this.get(`${this.diagramPath(id)}/preview`);
  }
  /**
   * Artifacts: files and links a workspace hands back. The daemon classifies
   * and validates `target`, so no rule about paths or schemes lives here.
   */
  /** Every attached artifact with its file's last-modified time, read from disk now. */
  async listArtifacts(id: string): Promise<ArtifactView[]> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/artifacts`);
  }
  async attachArtifact(id: string, request: ArtifactAttachRequest): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/artifacts`, request);
  }
  /** Pin an artifact to the top of the workspace's list, or unpin it. */
  async setArtifactPin(id: string, artifactId: string, pinned: boolean): Promise<WorkspaceStateView> {
    return this.json(
      await this.fetch(
        pinned ? "PUT" : "DELETE",
        `/workspaces/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(artifactId)}/pin`,
      ),
    );
  }
  /**
   * `ref` is the artifact's id or the target it was attached with.
   * `deleteFile` also deletes a file artifact's file from disk.
   */
  async detachArtifact(id: string, ref: string, deleteFile = false): Promise<WorkspaceStateView> {
    const query = new URLSearchParams({ ref, ...(deleteFile ? { delete_file: "true" } : {}) });
    return this.json(
      await this.fetch("DELETE", `/workspaces/${encodeURIComponent(id)}/artifacts?${query}`),
    );
  }
  /**
   * One file artifact's current bytes. Always octet-stream: the name picks the renderer.
   *
   * @param version The `version` of the bytes the caller already holds, if any.
   * @returns The bytes and their version, or `null` when `version` is still current.
   */
  async getArtifactContent(
    id: string,
    artifactId: string,
    version?: string | null,
  ): Promise<ArtifactBytes | null> {
    const response = await this.fetch(
      "GET",
      `/workspaces/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(artifactId)}/content`,
      undefined,
      undefined,
      version ? { "if-none-match": version } : undefined,
    );
    if (response.status === 304) return null;
    return { blob: await response.blob(), version: response.headers.get("etag") };
  }
  /** One file a person attached to a message, by its upload id. Always octet-stream. */
  async getAttachmentContent(id: string, attachmentId: string): Promise<Blob> {
    const response = await this.fetch(
      "GET",
      `/workspaces/${encodeURIComponent(id)}/attachments/${encodeURIComponent(attachmentId)}/content`,
    );
    return response.blob();
  }
  /**
   * The host-wide diagram gallery: every `.drawio` in a known repo's worktrees.
   * Items are addressed by an opaque id the daemon minted — never a path.
   */
  async getGallery(): Promise<GalleryItemView[]> {
    return this.get("/gallery");
  }
  async getGalleryDocument(id: string): Promise<GalleryDocumentView> {
    return this.get(`/gallery/${encodeURIComponent(id)}`);
  }
  async getGalleryPreview(id: string): Promise<GalleryPreviewView> {
    return this.get(`/gallery/${encodeURIComponent(id)}/preview`);
  }
  /** A first-page PNG the browser rendered, fenced to the content digest it depicts. */
  async saveGalleryPreview(
    id: string,
    request: GalleryPreviewUploadRequest,
  ): Promise<GalleryPreviewView> {
    return this.postJson(`/gallery/${encodeURIComponent(id)}/preview`, request);
  }
  /**
   * `repo` is REQUIRED on every diagram route, unlike the other workspace
   * reads on this client.
   *
   * The daemon resolves the configured project before it touches the
   * filesystem and refuses a workspace identity that does not belong to it, so
   * the parameter is part of the check rather than a convenience.
   */
  private repoSuffix(repo: string): string {
    return `?repo=${encodeURIComponent(repo)}`;
  }
  private diagramPath(id: string): string {
    return `/workspaces/${encodeURIComponent(id)}/diagram`;
  }
  async getCommits(id: string): Promise<CommitSummaryView[]> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/commits`);
  }
  async getDiff(id: string): Promise<WorkspaceDiffView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/diff`);
  }

  async getSessions(
    id: string,
    options?: SessionOptions,
  ): Promise<SessionSummaryView[]> {
    const query = new URLSearchParams();
    if (options?.limit !== undefined) query.set("limit", String(options.limit));
    if (options?.candidates) query.set("candidates", "true");
    return this.get(
      `/workspaces/${encodeURIComponent(id)}/sessions${this.suffix(query)}`,
    );
  }

  async getProjectSessions(
    repo: string,
    limit?: number,
  ): Promise<SessionSummaryView[]> {
    const query = new URLSearchParams({ repo });
    if (limit !== undefined) query.set("limit", String(limit));
    return this.get(`/sessions${this.suffix(query)}`);
  }

  async getSessionCatalog(limit?: number): Promise<SessionSummaryView[]> {
    const query = new URLSearchParams();
    if (limit !== undefined) query.set("limit", String(limit));
    return this.get(`/sessions${this.suffix(query)}`);
  }

  async getCatalogTurns(
    sessionId: string,
    kind: string,
    cwd: string,
    last?: number,
  ): Promise<SessionDetailView> {
    const query = new URLSearchParams({ kind, cwd });
    if (last !== undefined) query.set("last", String(last));
    return this.get(
      `/sessions/${encodeURIComponent(sessionId)}/turns${this.suffix(query)}`,
    );
  }

  /**
   * One session's transcript, whole or as a resumption window.
   *
   * `afterTurn` is the INCLUSIVE ordinal a live follower resumes from; the
   * response says whether the daemon honoured it. The two options are mutually
   * exclusive on the wire (422), so they are one object rather than two
   * positional arguments a call site could pass together by accident.
   */
  async getSessionTurns(
    id: string,
    sessionId: string,
    options: { last?: number; afterTurn?: number; beforeTurn?: number } = {},
  ): Promise<SessionDetailView> {
    const query = new URLSearchParams();
    if (options.last !== undefined) query.set("last", String(options.last));
    if (options.afterTurn !== undefined)
      query.set("after_turn", String(options.afterTurn));
    if (options.beforeTurn !== undefined)
      query.set("before_turn", String(options.beforeTurn));
    return this.get(
      `/workspaces/${encodeURIComponent(id)}/sessions/${encodeURIComponent(sessionId)}/turns${this.suffix(query)}`,
    );
  }

  /**
   * One tool call's complete request and result.
   *
   * The drill-in behind a windowed read's `body: "available"`. Deliberately a
   * separate method rather than a flag on {@link getSessionTurns}: it answers
   * about ONE call, so a caller that conflated them would be asking for a
   * transcript to get a body.
   */
  async getSessionTool(
    id: string,
    sessionId: string,
    toolUseId: string,
  ): Promise<ToolCallView> {
    return this.get(
      `/workspaces/${encodeURIComponent(id)}/sessions/${encodeURIComponent(sessionId)}/tools/${encodeURIComponent(toolUseId)}`,
    );
  }

  async getActivity(): Promise<DashboardSnapshotView> {
    return this.get("/activity");
  }
  /** Every agent this host can deliver mail to right now, live or not. */
  async getMailboxContacts(): Promise<MailboxDirectory> {
    return this.get("/mailboxes/contacts");
  }
  /**
   * One page of inbox conversations matching `query`, pinned first and then newest first.
   *
   * @param query View and optional filters to apply server-side.
   * @param cursor Opaque pagination cursor from the previous page, or null for the first page.
   * @param signal Optional abort signal to cancel the request.
   * @returns A page of conversations and the total Inbox unread count.
   */
  async listInbox(
    query: InboxQuery,
    cursor?: string | null,
    signal?: AbortSignal,
  ): Promise<InboxListView> {
    const params = new URLSearchParams({
      view: query.view,
      limit: String(INBOX_PAGE_LIMIT),
    });
    if (query.label) params.set("label", query.label);
    if (query.workspace) params.set("workspace", query.workspace);
    if (query.q) params.set("q", query.q);
    if (query.unread) params.set("unread", "true");
    if (query.files) params.set("files", "true");
    if (cursor) params.set("cursor", cursor);
    return this.get(`${INBOX_PATH}${this.suffix(params)}`, signal);
  }
  /**
   * Read one inbox conversation and its letters, oldest first; marks nothing read.
   *
   * @param threadId First letter id identifying the conversation.
   * @param signal Optional abort signal to cancel the request.
   */
  async getInboxThread(threadId: string, signal?: AbortSignal): Promise<InboxThreadView> {
    return this.get(`${INBOX_PATH}/${encodeURIComponent(threadId)}`, signal);
  }
  /**
   * Change read state, pin, archive or labels on up to 100 conversations.
   *
   * @param change Target thread ids and the fields to update.
   * @returns Updated total Inbox unread count after applying the change.
   */
  async modifyInbox(change: InboxModifyRequest): Promise<InboxUnreadView> {
    return this.patchJson(INBOX_PATH, change);
  }
  /**
   * Reply in an existing inbox conversation with text or question answers.
   *
   * @param threadId Conversation thread id to reply to.
   * @param reply Reply text, question answers and optional attachment ids.
   * @returns Delivery receipt describing whether the recipient accepted the letter.
   */
  async replyInbox(threadId: string, reply: InboxReplyRequest): Promise<MailboxReceipt> {
    return this.postJson(`${INBOX_PATH}/${encodeURIComponent(threadId)}/reply`, reply);
  }
  /**
   * Start a new inbox conversation with a workspace as the signed-in person.
   *
   * @param letter Recipient address, subject, body and optional attachment ids.
   * @returns Delivery receipt describing whether the recipient accepted the letter.
   */
  async composeInbox(letter: InboxComposeRequest): Promise<MailboxReceipt> {
    return this.postJson(`${INBOX_PATH}/messages`, letter);
  }
  async getControls(id: string): Promise<SessionControlsView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/controls`);
  }
  async getProvisionProgress(id: string): Promise<ProvisionProgressView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/provision`);
  }
  /** One finished recording to text. The daemon holds the provider key; the filename's extension names the container. */
  async transcribeSpeech(audioBase64: string, filename: string): Promise<TranscriptionView> {
    return this.postJson("/speech/transcriptions", { audio_base64: audioBase64, filename });
  }
  /** Spoken audio for at most 4096 characters; the body is raw bytes in the provider's own format, never JSON. */
  async synthesizeSpeech(text: string, signal?: AbortSignal): Promise<Blob> {
    return (await this.fetch("POST", "/speech/synthesis", { text }, signal)).blob();
  }
  async getPane(id: string): Promise<WorkspacePaneView> {
    return this.get(`/workspaces/${encodeURIComponent(id)}/pane`);
  }
  async invokeControl(id: string, name: string): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/controls/invoke`, {
      name,
    });
  }
  async switchModel(id: string, model: string): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/controls/model`, {
      model,
    });
  }
  async switchEffort(id: string, effort: string): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/controls/effort`, {
      effort,
    });
  }
  /**
   * Steer the agent, optionally naming files already stored by
   * {@link uploadAttachment}.
   *
   * `attachments` carries IDS, never paths: the engine appends the block that
   * names each file and resolves the path the agent will actually read it at,
   * which for a containerized workspace is not a path this client has ever
   * seen.
   */
  async sendMessage(
    id: string,
    text: string,
    attachments: string[] = [],
  ): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/message`, {
      text,
      attachments,
    });
  }

  /**
   * Store one file in the workspace's attachment directory.
   *
   * The bytes cross as base64 inside JSON, which the daemon's own contract
   * argues for from the other side and this side confirms: the BFF proxy at
   * `app/api/grove/[...path]` reads every request body as text, so a multipart
   * binary body would arrive corrupted. Uploading is its own request precisely
   * so a file that fails does not take a typed message down with it.
   */
  async uploadAttachment(
    id: string,
    name: string,
    file: Blob,
  ): Promise<AttachmentView> {
    const bytes = new Uint8Array(await file.arrayBuffer());
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/attachments`, {
      name,
      content_base64: base64FromBytes(bytes),
    });
  }
  async interrupt(id: string): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/interrupt`);
  }
  /** Rate one turn; the daemon records it as Langfuse scores on the turn's trace. */
  async submitTurnFeedback(
    id: string,
    sessionId: string,
    feedback: TurnFeedbackRequest,
  ): Promise<void> {
    return this.post(
      `/workspaces/${encodeURIComponent(id)}/sessions/${encodeURIComponent(sessionId)}/feedback`,
      feedback,
    );
  }
  /** Deliver one named tmux key to the workspace's live agent pane. */
  async sendKey(id: string, key: SendKey): Promise<void> {
    const request: SendKeysRequest = { key };
    return this.post(`/workspaces/${encodeURIComponent(id)}/keys`, request);
  }

  async answerQuestion(
    id: string,
    sessionId: string,
    toolUseId: string,
    answers: QuestionAnswerItem[],
  ): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/question-answer`, {
      session_id: sessionId,
      tool_use_id: toolUseId,
      answers,
    });
  }

  /**
   * Create a workspace on the host the request names.
   *
   * `request.node` rides the query as well, because that is what makes the
   * request the named host's own: its `repo_root` is a path there.
   */
  async createWorkspace(
    request: CreateWorkspaceRequest,
  ): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces${nodeSuffix(request.node)}`, request);
  }
  /**
   * What this exact create request would launch, and why it would be refused,
   * without creating anything. An empty `problems` means validation passed,
   * not that provisioning will — the create re-probes live.
   */
  async previewLaunch(request: CreateWorkspaceRequest): Promise<LaunchPreviewView> {
    return this.postJson(`/launch/preview${nodeSuffix(request.node)}`, request);
  }
  /** Where a create in `repo` could run, configured or not; never a readiness promise. */
  async getLaunchOptions(repo: RepoRef): Promise<LaunchOptionsView> {
    return this.get(`/launch/options${this.suffix(repoQuery(repo))}`);
  }
  /** Unregistered git repositories under the daemon's configured projects root. */
  async getProjectCandidates(): Promise<ProjectCandidatesView> {
    return this.get("/projects/candidates");
  }
  /** Create, clone or adopt a repository and add it to Grove's project list. */
  async addProject(request: AddProjectRequest): Promise<ProjectView> {
    return this.postJson("/projects", request);
  }
  async pauseWorkspace(id: string, force = false): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/pause`, {
      force,
    });
  }
  async resumeWorkspace(id: string): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/resume`);
  }
  async respawnWorkspace(id: string): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/respawn`);
  }
  /**
   * Copy this workspace's conversation into a new workspace; resolves to the new one.
   *
   * `agentName` runs the copy on another agent. An agent of another kind takes
   * the conversation only when its summary says `seedable`.
   */
  async forkWorkspace(id: string, agentName?: string): Promise<WorkspaceStateView> {
    return this.postJson(
      `/workspaces/${encodeURIComponent(id)}/fork`,
      agentName === undefined ? undefined : { agent_name: agentName },
    );
  }
  async killWorkspace(id: string, deleteBranch: boolean | null): Promise<void> {
    return this.post(`/workspaces/${encodeURIComponent(id)}/kill`, {
      delete_branch: deleteBranch,
    });
  }
  async remapSession(
    id: string,
    sessionRef: string,
  ): Promise<WorkspaceStateView> {
    return this.postJson(`/workspaces/${encodeURIComponent(id)}/session`, {
      session_ref: sessionRef,
    });
  }
  async updateWorkspace(
    id: string,
    request: UpdateWorkspaceRequest,
  ): Promise<WorkspaceStateView> {
    return this.patchJson(`/workspaces/${encodeURIComponent(id)}`, request);
  }
  async listBranches(
    repo: RepoRef,
    scope: "local" | "remote",
  ): Promise<BranchInfo[]> {
    return this.get(`/branches${this.suffix(repoQuery(repo, { scope }))}`);
  }
  async listAgents(repo: RepoRef): Promise<AgentSummaryView[]> {
    return this.get(`/agents${this.suffix(repoQuery(repo))}`);
  }
  /**
   * One agent's model catalog with the name and context window each row draws.
   *
   * The enriched read beside `listAgents`, whose `models` stays a tuple of bare
   * ids. `agent` omitted asks for the repo's first configured agent, which is
   * what an untouched create form has selected.
   */
  async listModels(repo: RepoRef, agent?: string | null): Promise<ModelOptionView[]> {
    return this.get(`/models${this.suffix(repoQuery(repo, agent ? { agent } : {}))}`);
  }
  async getWorkspaceDefaults(repo: RepoRef): Promise<WorkspaceDefaultsView> {
    return this.get(`/defaults${this.suffix(repoQuery(repo))}`);
  }
  async saveWorkspaceDefaults(
    defaults: WorkspaceDefaultsView,
    scope: DefaultsScope,
    repo?: RepoRef,
  ): Promise<WorkspaceDefaultsSaveView> {
    const query = repo ? repoQuery(repo, { scope }) : new URLSearchParams({ scope });
    return this.putJson(`/defaults${this.suffix(query)}`, defaults);
  }
  async getSharePolicy(repo: RepoRef): Promise<SharePolicyView> {
    return this.get(`/share-policy${this.suffix(repoQuery(repo))}`);
  }
  async saveSharePolicy(
    repo: RepoRef,
    policy: SharePolicyUpdateRequest,
  ): Promise<SharePolicyView> {
    return this.putJson(`/share-policy${this.suffix(repoQuery(repo))}`, policy);
  }

  /** The trackers this repo may be asked about; `configured` is the credentials signal. */
  async listTicketProviders(repo: RepoRef): Promise<TicketProviderView[]> {
    return this.get(`/tickets/providers${this.suffix(repoQuery(repo))}`);
  }

  /**
   * Open tickets assigned to whoever the repo's tracker credential authenticates as.
   *
   * Gate this on `configured` from `listTicketProviders` before calling it: an
   * unconfigured provider has no credential, so "who am I" has no answer and the
   * call can only fail. Not offering the suggestion is the honest response to
   * that, which is why the check belongs at the call site rather than here.
   */
  async listAssignedTickets(
    repo: RepoRef,
    provider?: string,
    status?: string,
  ): Promise<TicketRef[]> {
    const query = repoQuery(repo);
    if (provider) query.set("provider", provider);
    if (status) query.set("status", status);
    return this.get(`/tickets/assigned${this.suffix(query)}`);
  }

  /**
   * One stored ref resolved against the live tracker.
   *
   * `provider` is the wire enum rather than a bare string so a caller cannot
   * invent a route the daemon has no adapter for.
   */
  async getTicket(
    repo: RepoRef,
    provider: TicketRef["provider"],
    ticketId: string,
  ): Promise<TicketRef> {
    const path = `/tickets/${provider}/${encodeURIComponent(ticketId)}`;
    return this.get(`${path}${this.suffix(repoQuery(repo))}`);
  }

  async getUsageSummary(filters: UsageFilters): Promise<UsageSummaryView> {
    return this.get(
      `/usage/summary${this.suffix(new URLSearchParams(filters))}`,
    );
  }
  async getUsageActivity(
    filters: UsageFilters,
    metric: string,
  ): Promise<UsageActivityView> {
    return this.get(
      `/usage/activity${this.suffix(new URLSearchParams({ ...filters, metric }))}`,
    );
  }
  async getUsageSessions(
    filters: UsageFilters,
    options: UsageSessionOptions,
  ): Promise<UsageSessionPageView> {
    const query = new URLSearchParams({
      ...filters,
      sort: options.sort,
      limit: String(options.limit),
    });
    if (options.cursor) query.set("cursor", options.cursor);
    return this.get(`/usage/sessions${this.suffix(query)}`);
  }
  async getUsageBreakdown(
    filters: UsageFilters,
    dimension: string,
  ): Promise<UsageBreakdownView> {
    return this.get(
      `/usage/breakdowns${this.suffix(new URLSearchParams({ ...filters, dimension }))}`,
    );
  }
  async getUsageSeries(
    filters: UsageFilters,
    dimension: string,
    metric: string,
  ): Promise<UsageSeriesView> {
    return this.get(
      `/usage/series${this.suffix(new URLSearchParams({ ...filters, dimension, metric }))}`,
    );
  }
  async getUsageQuotas(): Promise<UsageQuotasView> {
    return this.get("/usage/quotas");
  }
  async getUsageFindings(filters: UsageFilters): Promise<UsageFindingsView> {
    return this.get(
      `/usage/findings${this.suffix(new URLSearchParams(filters))}`,
    );
  }
  async getUsageBashCommands(
    filters: UsageFilters,
  ): Promise<UsageBashInsightView> {
    return this.get(
      `/usage/bash-commands${this.suffix(new URLSearchParams(filters))}`,
    );
  }
  async refreshUsage(): Promise<UsageRefreshView> {
    return this.postJson("/usage/refresh");
  }

  private suffix(query: URLSearchParams): string {
    const value = query.toString();
    return value ? `?${value}` : "";
  }

  private async get<T>(path: string, signal?: AbortSignal): Promise<T> {
    return this.json<T>(await this.fetch("GET", path, undefined, signal));
  }
  private async post(path: string, body?: unknown): Promise<void> {
    await this.fetch("POST", path, body);
  }
  private async postJson<T>(path: string, body?: unknown): Promise<T> {
    return this.json<T>(await this.fetch("POST", path, body));
  }
  private async putJson<T>(path: string, body: unknown): Promise<T> {
    return this.json<T>(await this.fetch("PUT", path, body));
  }
  private async patchJson<T>(path: string, body: unknown): Promise<T> {
    return this.json<T>(await this.fetch("PATCH", path, body));
  }
  private async json<T>(response: Response): Promise<T> {
    return (await response.json()) as T;
  }

  private async fetch(
    method: HttpMethod,
    path: string,
    body?: unknown,
    signal?: AbortSignal,
    extraHeaders?: Record<string, string>,
  ): Promise<Response> {
    const response = await fetch(`${GroveClient.basePath}${path}`, {
      method,
      ...(signal === undefined ? {} : { signal }),
      headers: {
        accept: "application/json",
        ...(body === undefined ? {} : { "content-type": "application/json" }),
        ...extraHeaders,
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    // 304 is the answer a conditional read asked for, not a failure.
    if (!response.ok && response.status !== 304) throw await this.protocolError(response);
    return response;
  }

  private async protocolError(response: Response): Promise<GroveProtocolError> {
    let code = "grove_error";
    let field: string | null = null;
    let message = `${response.status} ${response.statusText}`.trim();
    try {
      const body = (await response.json()) as ErrorEnvelope;
      if (this.isDaemonError(body.detail)) {
        code = body.detail.error;
        message = body.detail.message ?? message;
        field = typeof body.detail.field === "string" ? body.detail.field : null;
      } else if (Array.isArray(body.detail) && body.detail.length > 0) {
        code = "validation_error";
        message = body.detail
          .slice(0, 2)
          .filter(this.isValidationDetail)
          .map(
            (detail) =>
              `${detail.loc?.at(-1) ?? "body"}: ${detail.msg ?? "invalid"}`,
          )
          .join("; ");
      }
    } catch {
      /* Preserve the HTTP status when an intermediary returned non-JSON. */
    }
    return new GroveProtocolError(code, message, response.status, field);
  }

  private isDaemonError(value: unknown): value is DaemonErrorDetail {
    return (
      typeof value === "object" &&
      value !== null &&
      !Array.isArray(value) &&
      "error" in value &&
      typeof value.error === "string"
    );
  }

  private isValidationDetail(value: unknown): value is ValidationDetail {
    return typeof value === "object" && value !== null && !Array.isArray(value);
  }
}
