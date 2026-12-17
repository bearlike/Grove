"use client";

import { useEffect, useRef, type ReactNode } from "react";
import {
  ArchiveIcon,
  ArchiveRestoreIcon,
  BotIcon,
  FileIcon,
  InboxIcon,
  MailIcon,
  MailOpenIcon,
  MailsIcon,
  PaperclipIcon,
  PencilIcon,
  PinIcon,
  SearchIcon,
  SendIcon,
  SlidersHorizontalIcon,
  SquarePenIcon,
  TagIcon,
  XIcon,
  type LucideIcon,
} from "lucide-react";

import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { ErrorState } from "@/components/elements/error-state";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  hasDuplicateRecipientTitle,
  isHighPriority,
  MAIL_VIEWS,
  mailboxAddressKey,
  type MailRecipient,
  type MailView,
} from "@/lib/grove/adapters/inbox";
import type { InboxConversationView } from "@/lib/grove/api";
import type { ComposeMailDraft, ThreadMailDraft } from "@/lib/grove/runtime/mail-draft";
import { hasComposeDraft } from "@/lib/grove/runtime/mail-draft";
import { ConversationRow } from "./conversation-row";
import { LabelMenu } from "./label-menu";

/** Active index filter state. */
export interface MailIndexFilters {
  readonly query: string;
  readonly unreadOnly: boolean;
  readonly withFiles: boolean;
  readonly workspace: string | null;
  readonly label: string | null;
}

/** Gmail's category tabs lead with a glyph, so a folder is found by shape before it is read. */
const VIEW_ICONS: Readonly<Record<MailView, LucideIcon>> = {
  inbox: InboxIcon,
  sent: SendIcon,
  drafts: FileIcon,
  all: MailsIcon,
};

const VIEW_LABELS: Readonly<Record<MailView, string>> = {
  inbox: "Inbox",
  sent: "Sent",
  drafts: "Drafts",
  all: "All mail",
};

/** Keep Compose reachable from the page header even in a reader without a list. */
export function ComposeButton({ onClick }: { onClick: () => void }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="secondary" size="sm" onClick={onClick} className="mail-compose-btn" data-testid="mail-compose-button">
          <SquarePenIcon aria-hidden className="size-4" />
          Compose
        </Button>
      </TooltipTrigger>
      <TooltipContent>Compose (c)</TooltipContent>
    </Tooltip>
  );
}

/**
 * Loading skeleton matching the conversation list shape.
 *
 * Returns:
 *   Placeholder rows for the loading state.
 */
export function MailIndexSkeleton(): ReactNode {
  return (
    <div className="flex flex-col" data-testid="mail-index-skeleton">
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} className="mail-row flex items-start">
          <Skeleton className="mail-skeleton-circle size-8 shrink-0" />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <div className="mail-row-names flex items-center justify-between gap-4">
              <Skeleton className="h-3.5 w-32" />
              <Skeleton className="h-3 w-12" />
            </div>
            <Skeleton className="h-3.5 w-3/4" />
            <Skeleton className="h-3 w-5/6" />
          </div>
        </div>
      ))}
    </div>
  );
}

/**
 * List pane of Grove Inbox: search, filter menu,
 * bulk selection bar, conversation rows, and infinite paging.
 *
 * Args:
 *   view: Active view tab.
 *   filters: Current search and filter flags.
 *   conversations: Conversations to render in the active view.
 *   unreadCount: Total unread Inbox conversations.
 *   draftCount: Local drafts, shown on the Drafts tab.
 *   openThreadId: Currently open conversation ID, or null.
 *   selectedIds: Checked conversation IDs for bulk actions.
 *   availableLabels: Distinct topic labels across loaded conversations.
 *   recipients: Directory recipients for sender filter and identity lookup.
 *   resolveRecipient: Function resolving a conversation's workspace identity.
 *   threadDrafts: Map of thread ID to saved local draft.
 *   composeDraft: Current local Compose draft.
 *   loading: True during initial load.
 *   error: Query error when the list failed to load.
 *   retrying: True while retrying a failed list fetch.
 *   hasNextPage: True when more pages can be fetched.
 *   fetchingNextPage: True while fetching the next page.
 *   searchInputRef: Ref for the `/` keyboard shortcut.
 *   labelMenuOpen: Controlled open state for bulk LabelMenu (`L` shortcut).
 *   onLabelMenuOpenChange: Handler for bulk LabelMenu open state.
 *   buildRowHref: Function producing the deep link URL for a conversation row.
 *   onViewChange: Switch folder.
 *   onFiltersChange: Update search/filter criteria.
 *   onClearFilters: Reset search and all filters.
 *   onCompose: Open Compose window.
 *   onOpenConversation: Open one conversation in the reader.
 *   onToggleCheck: Toggle selection on one conversation.
 *   onToggleSelectAll: Select or deselect all loaded conversations.
 *   onBulkArchive: Archive or restore selected conversations.
 *   onBulkMarkRead: Mark selected conversations read.
 *   onBulkMarkUnread: Mark selected conversations unread.
 *   onBulkPin: Toggle pin on selected conversations.
 *   onBulkToggleLabel: Toggle a label on selected conversations.
 *   onBulkToggleHighPriority: Toggle high priority on selected conversations.
 *   onLoadMore: Fetch next page of conversations.
 *   onRetry: Retry after a list error.
 * Returns:
 *   Rendered mail index column.
 */
export function MailIndex({
  view,
  filters,
  conversations,
  unreadCount,
  draftCount,
  openThreadId,
  selectedIds,
  availableLabels,
  recipients,
  resolveRecipient,
  threadDrafts,
  composeDraft,
  loading,
  error,
  retrying,
  hasNextPage,
  fetchingNextPage,
  searchInputRef,
  labelMenuOpen,
  onLabelMenuOpenChange,
  buildRowHref,
  onViewChange,
  onFiltersChange,
  onClearFilters,
  onCompose,
  onOpenConversation,
  onToggleCheck,
  onToggleSelectAll,
  onBulkArchive,
  onBulkMarkRead,
  onBulkMarkUnread,
  onBulkPin,
  onBulkToggleLabel,
  onBulkToggleHighPriority,
  onLoadMore,
  onRetry,
}: {
  readonly view: MailView;
  readonly filters: MailIndexFilters;
  readonly conversations: readonly InboxConversationView[];
  readonly unreadCount: number;
  readonly draftCount: number;
  readonly openThreadId: string | null;
  readonly selectedIds: ReadonlySet<string>;
  readonly availableLabels: readonly string[];
  readonly recipients: readonly MailRecipient[];
  readonly resolveRecipient: (conversation: InboxConversationView) => MailRecipient;
  readonly threadDrafts: ReadonlyMap<string, ThreadMailDraft>;
  readonly composeDraft: ComposeMailDraft;
  readonly loading: boolean;
  readonly error: Error | null;
  readonly retrying: boolean;
  readonly hasNextPage: boolean;
  readonly fetchingNextPage: boolean;
  readonly searchInputRef: React.RefObject<HTMLInputElement | null>;
  readonly labelMenuOpen: boolean;
  readonly onLabelMenuOpenChange: (open: boolean) => void;
  readonly buildRowHref: (threadId: string) => string;
  readonly onViewChange: (view: MailView) => void;
  readonly onFiltersChange: (next: MailIndexFilters) => void;
  readonly onClearFilters: () => void;
  readonly onCompose: () => void;
  readonly onOpenConversation: (threadId: string) => void;
  readonly onToggleCheck: (threadId: string) => void;
  readonly onToggleSelectAll: () => void;
  readonly onBulkArchive: (archived: boolean) => void;
  readonly onBulkMarkRead: () => void;
  readonly onBulkMarkUnread: () => void;
  readonly onBulkPin: () => void;
  readonly onBulkToggleLabel: (label: string, checked: boolean) => void;
  readonly onBulkToggleHighPriority: (checked: boolean) => void;
  readonly onLoadMore: () => void;
  readonly onRetry: () => void;
}): ReactNode {
  const selectAllRef = useRef<HTMLInputElement | null>(null);
  const loadedIds = conversations.map((c) => c.thread_id);
  const selectedCount = selectedIds.size;
  const allSelected = loadedIds.length > 0 && loadedIds.every((id) => selectedIds.has(id));
  const someSelected = selectedCount > 0 && !allSelected;

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someSelected;
    }
  }, [someSelected]);

  const hasActiveFilter =
    filters.query.trim().length > 0 ||
    filters.unreadOnly ||
    filters.withFiles ||
    filters.workspace !== null ||
    filters.label !== null;

  const selectedRows = conversations.filter((c) => selectedIds.has(c.thread_id));
  const allSelectedArchived = selectedRows.length > 0 && selectedRows.every((c) => c.archived);
  const canMarkAnyUnread = selectedRows.some((c) => c.incoming > 0);
  const commonLabels = new Set<string>(
    availableLabels.filter(
      (label) => selectedRows.length > 0 && selectedRows.every((row) => row.labels?.includes(label)),
    ),
  );
  const allSelectedHighPriority =
    selectedRows.length > 0 && selectedRows.every((row) => isHighPriority(row.labels));

  const composeMatchesSearch =
    view === "drafts" &&
    hasComposeDraft(composeDraft) &&
    !filters.unreadOnly &&
    (!filters.withFiles || composeDraft.files.length > 0) &&
    (!filters.label) &&
    (!filters.workspace || composeDraft.recipient?.workspace_id === filters.workspace) &&
    [
      composeDraft.subject,
      composeDraft.body,
      composeDraft.recipient ? mailboxAddressKey(composeDraft.recipient) : "",
      recipients.find(
        (r) =>
          composeDraft.recipient && r.addressKey === mailboxAddressKey(composeDraft.recipient),
      )?.title ?? "",
    ]
      .join(" ")
      .toLowerCase()
      .includes(filters.query.trim().toLowerCase());

  const composeRecipient = composeDraft.recipient
    ? recipients.find((r) => r.addressKey === mailboxAddressKey(composeDraft.recipient!)) ?? null
    : null;

  return (
    <Tabs
      value={view}
      onValueChange={(next) => onViewChange(next as MailView)}
      className="mail-index min-h-0 min-w-0 flex-1 overflow-hidden"
      aria-label="Mail list"
      data-testid="mail-index"
    >
      <div className="mail-search-row shrink-0">
        <div className="mail-search flex min-w-0 items-center">
          <SearchIcon aria-hidden className="size-4 shrink-0 text-content-tertiary" />
          <input
            ref={searchInputRef}
            type="search"
            value={filters.query}
            onChange={(event) =>
              onFiltersChange({ ...filters, query: event.target.value })
            }
            placeholder="Search mail"
            aria-label="Search mail"
            className="min-w-0 flex-1 bg-transparent py-1.5 text-sm text-content-primary outline-none placeholder:text-content-tertiary"
            data-testid="mail-search-input"
          />
          {hasActiveFilter ? (
            <TooltipIconButton
              type="button"
              variant="ghost"
              size="icon-xs"
              tooltip="Clear filters"
              className="min-h-[24px] min-w-[24px] shrink-0"
              onClick={onClearFilters}
              data-testid="mail-clear-filters"
            >
              <XIcon className="size-3.5" />
            </TooltipIconButton>
          ) : null}
          <FilterMenu
            filters={filters}
            unreadCount={unreadCount}
            availableLabels={availableLabels}
            recipients={recipients}
            onChange={onFiltersChange}
          />
        </div>
      </div>

      {/* Folders are tabs under the search field. Selecting mail swaps them for its actions. */}
      {selectedCount === 0 ? (
        <TabsList variant="line" className="mail-tabs" aria-label="Mail views">
          {MAIL_VIEWS.map((folder) => {
            const count = folder === "inbox" ? unreadCount : folder === "drafts" ? draftCount : 0;
            const Icon = VIEW_ICONS[folder];
            return (
              <TabsTrigger key={folder} value={folder} data-testid={`mail-view-${folder}`}>
                <Icon aria-hidden className="size-4 shrink-0" />
                <span className="truncate">{VIEW_LABELS[folder]}</span>
                {count > 0 && <small className="text-xs tabular-nums">{count}</small>}
              </TabsTrigger>
            );
          })}
        </TabsList>
      ) : (
        <div className="mail-bulk" data-testid="inbox-bulk-bar">
          <input
            ref={selectAllRef}
            type="checkbox"
            aria-label="Select all conversations"
            checked={allSelected}
            onChange={onToggleSelectAll}
          />
          <span className="min-w-0 flex-1 truncate text-sm text-content-primary tabular-nums">
            {selectedCount} selected
          </span>
          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon"
            tooltip={allSelectedArchived ? "Restore" : "Archive"}
            onClick={() => onBulkArchive(!allSelectedArchived)}
            data-testid="mail-bulk-archive"
          >
            {allSelectedArchived ? (
              <ArchiveRestoreIcon className="size-4" />
            ) : (
              <ArchiveIcon className="size-4" />
            )}
          </TooltipIconButton>
          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon"
            tooltip="Mark read"
            onClick={onBulkMarkRead}
          >
            <MailOpenIcon className="size-4" />
          </TooltipIconButton>
          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon"
            tooltip="Mark unread"
            disabled={!canMarkAnyUnread}
            onClick={onBulkMarkUnread}
          >
            <MailIcon className="size-4" />
          </TooltipIconButton>
          <TooltipIconButton
            type="button"
            variant="ghost"
            size="icon"
            tooltip="Pin"
            onClick={onBulkPin}
          >
            <PinIcon className="size-4" />
          </TooltipIconButton>
          <LabelMenu
            availableLabels={availableLabels}
            activeLabels={commonLabels}
            highPriority={allSelectedHighPriority}
            onToggleLabel={onBulkToggleLabel}
            onToggleHighPriority={onBulkToggleHighPriority}
            open={labelMenuOpen}
            onOpenChange={onLabelMenuOpenChange}
          />
        </div>
      )}

      <TabsContent
        value={view}
        className="mail-list min-h-0 overflow-y-auto overscroll-contain"
        data-selecting={selectedCount > 0 ? "true" : undefined}
        data-testid="inbox-scroller"
      >
        {loading ? (
          <MailIndexSkeleton />
        ) : error ? (
          <div className="p-4">
            <ErrorState
              title="Could not load mail"
              detail={error.message}
              retrying={retrying}
              onRetry={onRetry}
            />
          </div>
        ) : (
          <>
            {composeMatchesSearch ? (
              <button
                type="button"
                onClick={onCompose}
                className="mail-row flex w-full items-start text-left focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-ring"
                data-testid="mail-draft-compose-row"
              >
                <span className="flex size-8 shrink-0 items-center justify-center text-content-tertiary">
                  <PencilIcon aria-hidden className="size-4" />
                </span>
                <span className="mail-row-link flex min-w-0 flex-1 flex-col">
                  <span className="mail-row-names flex min-w-0 items-center gap-2 text-sm">
                    <span className="truncate text-content-primary">
                      {composeRecipient
                        ? composeRecipient.title
                        : composeDraft.recipient
                          ? mailboxAddressKey(composeDraft.recipient)
                          : "New message"}
                    </span>
                    <span className="mail-draft-label shrink-0">Draft</span>
                  </span>
                  <span className="mail-row-what">
                    <span className="mail-row-subject-line truncate text-sm text-content-primary">
                      {composeDraft.subject.trim() || "(no subject)"}
                    </span>
                    {composeDraft.body.trim() ? (
                      <span className="mail-row-snippet truncate text-sm">
                        {composeDraft.body.trim()}
                      </span>
                    ) : null}
                  </span>
                </span>
              </button>
            ) : null}

            {conversations.map((conversation) => {
              const recipient = resolveRecipient(conversation);
              const showLocation =
                view === "sent" ||
                conversation.incoming === 0 ||
                hasDuplicateRecipientTitle(recipients, recipient);
              const draft = threadDrafts.get(conversation.thread_id);
              const draftPreview = draft
                ? draft.replyText.trim() ||
                  Object.values(draft.picks).find((p) => p.text.trim())?.text.trim() ||
                  ""
                : null;

              return (
                <ConversationRow
                  key={conversation.thread_id}
                  conversation={conversation}
                  recipient={recipient}
                  view={view}
                  href={buildRowHref(conversation.thread_id)}
                  selected={openThreadId === conversation.thread_id}
                  checked={selectedIds.has(conversation.thread_id)}
                  showLocation={showLocation}
                  draftPreview={draftPreview}
                  onOpen={onOpenConversation}
                  onToggleCheck={onToggleCheck}
                />
              );
            })}

            {conversations.length === 0 && !composeMatchesSearch ? (
              <div className="p-4" data-testid="mail-empty-state">
                {hasActiveFilter ? (
                  <Alert>
                    <SearchIcon aria-hidden className="size-4" />
                    <AlertTitle>
                      {filters.unreadOnly ? "Nothing unread" : "No matching mail"}
                    </AlertTitle>
                    <AlertDescription className="flex flex-col items-start gap-2">
                      <p>Try another search or remove a filter.</p>
                      <Button type="button" variant="outline" size="xs" onClick={onClearFilters}>
                        Clear filters
                      </Button>
                    </AlertDescription>
                  </Alert>
                ) : (
                  <Alert>
                    <MailOpenIcon aria-hidden className="size-4" />
                    <AlertTitle>
                      {view === "drafts"
                        ? "No drafts"
                        : view === "sent"
                          ? "No sent messages"
                          : "No mail here"}
                    </AlertTitle>
                    <AlertDescription className="flex flex-col items-start gap-2">
                      <p>Start a conversation with a workspace.</p>
                      <Button type="button" variant="outline" size="xs" onClick={onCompose}>
                        Compose
                      </Button>
                    </AlertDescription>
                  </Alert>
                )}
              </div>
            ) : null}

            {hasNextPage ? (
              <div className="flex justify-center p-3">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={fetchingNextPage}
                  onClick={onLoadMore}
                  data-testid="mail-load-more"
                >
                  {fetchingNextPage ? "Loading..." : "Load more"}
                </Button>
              </div>
            ) : null}
          </>
        )}
      </TabsContent>
    </Tabs>
  );
}

function FilterMenu({
  filters,
  unreadCount,
  availableLabels,
  recipients,
  onChange,
}: {
  readonly filters: MailIndexFilters;
  readonly unreadCount: number;
  readonly availableLabels: readonly string[];
  readonly recipients: readonly MailRecipient[];
  readonly onChange: (next: MailIndexFilters) => void;
}): ReactNode {
  const active =
    filters.unreadOnly ||
    filters.withFiles ||
    filters.workspace !== null ||
    filters.label !== null;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <TooltipIconButton
          type="button"
          variant={active ? "secondary" : "ghost"}
          size="icon-xs"
          tooltip="Filter conversations"
          aria-pressed={active}
          className="min-h-[24px] min-w-[24px] shrink-0"
          data-testid="mail-filter-trigger"
        >
          <SlidersHorizontalIcon className="size-3.5" />
        </TooltipIconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="max-h-96 w-64 overflow-y-auto">
        <DropdownMenuLabel>Show</DropdownMenuLabel>
        <DropdownMenuCheckboxItem
          checked={filters.unreadOnly}
          onSelect={(event) => event.preventDefault()}
          onCheckedChange={(checked) =>
            onChange({ ...filters, unreadOnly: checked === true })
          }
        >
          <MailIcon aria-hidden className="size-3.5 text-content-tertiary" />
          <span className="flex-1">Unread only</span>
          {unreadCount > 0 ? (
            <span className="text-xs text-content-tertiary tabular-nums">{unreadCount}</span>
          ) : null}
        </DropdownMenuCheckboxItem>
        <DropdownMenuCheckboxItem
          checked={filters.withFiles}
          onSelect={(event) => event.preventDefault()}
          onCheckedChange={(checked) =>
            onChange({ ...filters, withFiles: checked === true })
          }
        >
          <PaperclipIcon aria-hidden className="size-3.5 text-content-tertiary" />
          <span>Has files</span>
        </DropdownMenuCheckboxItem>

        {recipients.length > 0 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Workspace</DropdownMenuLabel>
            {recipients.map((recipient) => {
              const dup = hasDuplicateRecipientTitle(recipients, recipient);
              const selected = filters.workspace === recipient.address.workspace_id;
              return (
                <DropdownMenuCheckboxItem
                  key={recipient.addressKey}
                  checked={selected}
                  onSelect={(event) => event.preventDefault()}
                  onCheckedChange={(checked) =>
                    onChange({
                      ...filters,
                      workspace: checked === true ? recipient.address.workspace_id : null,
                    })
                  }
                >
                  <BotIcon aria-hidden className="size-3.5 shrink-0 text-content-tertiary" />
                  <span className="truncate">
                    {recipient.title}
                    {dup && recipient.location ? ` · ${recipient.location}` : ""}
                  </span>
                </DropdownMenuCheckboxItem>
              );
            })}
          </>
        ) : null}

        {availableLabels.length > 0 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Label</DropdownMenuLabel>
            {availableLabels.map((label) => (
              <DropdownMenuCheckboxItem
                key={label}
                checked={filters.label === label}
                onSelect={(event) => event.preventDefault()}
                onCheckedChange={(checked) =>
                  onChange({ ...filters, label: checked === true ? label : null })
                }
              >
                <TagIcon aria-hidden className="size-3.5 shrink-0 text-content-tertiary" />
                <span className="truncate">{label}</span>
              </DropdownMenuCheckboxItem>
            ))}
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
