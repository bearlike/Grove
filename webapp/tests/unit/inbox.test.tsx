import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { ConversationRow } from "@/components/grove/inbox/conversation-row";
import { MailLetter } from "@/components/grove/inbox/mail-letter";
import type { MailFilesController } from "@/components/grove/inbox/use-mail-files";
import type { MailRecipient } from "@/lib/grove/adapters/inbox";
import type { InboxConversationView, InboxMessageView, InboxQuestion } from "@/lib/grove/api";

// Stylesheets are the bundler's job; vitest would run them through PostCSS.
vi.mock("@assistant-ui/react-markdown/styles/dot.css", () => ({}));
vi.mock("katex/dist/katex.min.css", () => ({}));

const noop = (): void => {};

const EMPTY_FILES: MailFilesController = {
  items: [],
  error: null,
  uploading: false,
  hasMissing: false,
  addFiles: noop,
  removeFile: noop,
  clear: noop,
  restoreReminders: noop,
  uploadAll: async () => ({ ok: true, attachmentIds: [] }),
  clearError: noop,
};

function recipient(over: Partial<MailRecipient> = {}): MailRecipient {
  return {
    address: { workspace_id: "ws-release", agent: "" },
    addressKey: "ws-release",
    title: "Release train",
    project: "acme-web",
    node: null,
    location: "acme-web",
    provider: "Codex",
    runtime: "host",
    live: true,
    canReceiveFiles: true,
    ...over,
  };
}

function conversation(over: Partial<InboxConversationView> = {}): InboxConversationView {
  return {
    thread_id: "mbx_release",
    workspace: { workspace_id: "ws-release", agent: "" },
    workspace_title: "Release train",
    subject: "Choose the rollout for v2.8",
    labels: ["release", "priority:high"],
    pinned: true,
    archived: false,
    messages: 3,
    incoming: 2,
    unread: 1,
    files: 2,
    last_direction: "out",
    last_is_reply: true,
    preview: "At 10% traffic latency held under 200 ms.",
    last_at: "2026-12-10T09:41:00Z",
    ...over,
  };
}

describe("ConversationRow static render", () => {
  it("draws a real link, separate checkbox, unread state, participation, count, files, and Draft label", () => {
    const html = renderToStaticMarkup(
      <ConversationRow
        conversation={conversation()}
        recipient={recipient()}
        view="inbox"
        href="/inbox?c=mbx_release"
        selected={false}
        checked={false}
        draftPreview="Hold until canary finishes"
        onOpen={noop}
        onToggleCheck={noop}
      />,
    );

    expect(html).toContain('data-unread="true"');
    expect(html).toContain('href="/inbox?c=mbx_release"');
    expect(html).toContain('type="checkbox"');
    expect(html).toContain("Release train, me");
    expect(html).toContain("Draft");
    expect(html).toContain("Choose the rollout for v2.8");
    expect(html).toContain("Hold until canary finishes");
    expect(html).toContain("2 files");
  });

  it("marks archived rows in All mail", () => {
    const html = renderToStaticMarkup(
      <ConversationRow
        conversation={conversation({ archived: true, unread: 0 })}
        recipient={recipient()}
        view="all"
        href="/inbox?view=all&amp;c=mbx_release"
        onOpen={noop}
        onToggleCheck={noop}
      />,
    );

    expect(html).toContain("Archived");
    expect(html).not.toContain('data-unread="true"');
  });
});

describe("MailLetter with QuestionGroup, AnswerList, AttachmentFooter, and Markdown", () => {
  const rolloutQuestion: InboxQuestion = {
    id: "rollout",
    kind: "single_select",
    prompt: "How should we roll out v2.8?",
    options: [
      { label: "Start at 10% (Recommended)", description: "Check latency first." },
      { label: "Roll out to everyone", description: "Skip the canary." },
    ],
  };

  it("renders a letter with questions (nothing preselected), attachment footer last, and remote file hint", () => {
    const letter: InboxMessageView = {
      id: "mbx_q1",
      in_reply_to: null,
      direction: "in",
      body: "Canary numbers look solid.",
      inbox: { schema_version: 1, questions: [rolloutQuestion] },
      files: [
        { id: "a1b2c3d4e5f6", name: "latency.html", source: "artifact", url: null },
        { id: "f6e5d4c3b2a1", name: "Dashboard", source: "artifact", url: "https://example.com/dash" },
      ],
      answered_by: null,
      created_at: "2026-12-10T09:41:00Z",
      read_at: null,
    };

    const html = renderToStaticMarkup(
      <MailLetter
        message={letter}
        recipient={recipient({ runtime: "remote", canReceiveFiles: false })}
        expanded
        actionableQuestion
        replying={false}
        answeredQuestions={[]}
        picks={{}}
        answerFiles={EMPTY_FILES}
        answerSending={false}
        answerOutcome={null}
        onToggleExpand={noop}
        onStartReply={noop}
        onChangePick={noop}
        onSendAnswers={noop}
        onReturnToAnswers={noop}
        onRevealAnswer={noop}
        onOpenFile={noop}
      />,
    );

    expect(html).toContain('data-testid="mail-question-group"');
    expect(html).toContain('type="radio"');
    expect(html).not.toContain("checked=\"\"");
    expect(html).toContain("Recommended");
    expect(html).toContain("Send answer");
    expect(html).toContain('data-testid="mail-attachment-footer"');
    expect(html).toContain('href="https://example.com/dash"');
    expect(html).toContain('rel="noreferrer"');
    expect(html).toContain("latency.html");
    // AttachmentFooter must follow the question group and close the article.
    expect(html.indexOf('data-testid="mail-question-group"')).toBeLessThan(
      html.indexOf('data-testid="mail-attachment-footer"'),
    );
    expect(html.endsWith("</footer></article>")).toBe(true);
  });

  it("renders an answered reply through AnswerList without repeating machine-formatted body text", () => {
    const reply: InboxMessageView = {
      id: "mbx_a1",
      in_reply_to: "mbx_q1",
      direction: "out",
      body: "How should we roll out v2.8?: Start at 10%\nNote: Check again in 30 minutes.",
      inbox: {
        schema_version: 1,
        answers: [{ selected_indexes: [0], text: "Check again in 30 minutes." }],
      },
      files: [{ id: "112233445566", name: "notes.txt", source: "upload", url: null }],
      answered_by: null,
      created_at: "2026-12-10T09:45:00Z",
      read_at: "2026-12-10T09:45:00Z",
    };

    const html = renderToStaticMarkup(
      <MailLetter
        message={reply}
        recipient={recipient()}
        expanded
        actionableQuestion={false}
        replying={false}
        answeredQuestions={[rolloutQuestion]}
        picks={{}}
        answerFiles={EMPTY_FILES}
        answerSending={false}
        answerOutcome={null}
        onToggleExpand={noop}
        onStartReply={noop}
        onChangePick={noop}
        onSendAnswers={noop}
        onReturnToAnswers={noop}
        onRevealAnswer={noop}
        onOpenFile={noop}
      />,
    );

    expect(html).toContain('data-testid="mail-answer-list"');
    expect(html).toContain("How should we roll out v2.8?");
    expect(html).toContain("Start at 10%");
    expect(html).toContain("Check again in 30 minutes.");
    // No duplicate LetterBody when AnswerList owns the reply decision.
    expect(html).not.toContain('data-testid="mail-letter-body"');
    expect(html).toContain("notes.txt");
  });

  it("renders Markdown headings, lists, and fenced mermaid blocks through the shared MarkdownText renderer in both directions", () => {
    const markdownBody = [
      "# Rollout plan",
      "",
      "- Measure canary latency",
      "- Promote to 100%",
      "",
      "```mermaid",
      "flowchart LR",
      "  A[Canary] --> B[Full]",
      "```",
    ].join("\n");

    for (const direction of ["in", "out"] as const) {
      const letter: InboxMessageView = {
        id: `mbx_md_${direction}`,
        in_reply_to: null,
        direction,
        body: markdownBody,
        inbox: null,
        files: [],
        answered_by: null,
        created_at: "2026-12-10T10:00:00Z",
        read_at: "2026-12-10T10:00:00Z",
      };

      const html = renderToStaticMarkup(
        <MailLetter
          message={letter}
          recipient={recipient()}
          expanded
          actionableQuestion={false}
          replying={false}
          answeredQuestions={[]}
          picks={{}}
          answerFiles={EMPTY_FILES}
          answerSending={false}
          answerOutcome={null}
          onToggleExpand={noop}
          onStartReply={noop}
          onChangePick={noop}
          onSendAnswers={noop}
          onReturnToAnswers={noop}
          onRevealAnswer={noop}
          onOpenFile={noop}
        />,
      );

      expect(html).toContain('data-testid="mail-letter-body"');
      expect(html).toContain("aui-md-h1");
      expect(html).toContain("Rollout plan");
      expect(html).toContain("aui-md-ul");
      expect(html).toContain("Measure canary latency");
      expect(html).toContain("aui-code-header-language");
      expect(html).toContain("mermaid");
      expect(html).toContain("flowchart LR");
      // No AttachmentFooter when there are zero files.
      expect(html).not.toContain('data-testid="mail-attachment-footer"');
    }
  });
});
