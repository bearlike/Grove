import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { OwnedSessionBadge } from "@/components/grove/fleet/badges";
import { SendKeysCard } from "@/components/grove/workspace/send-keys";

/**
 * A Grove-owned session is marked on the fleet card and has no terminal to
 * type into. Both facts are one wire flag (`WorkspaceStateView.native`), and
 * each surface reads it directly rather than inferring it from the agent name.
 */
describe("OwnedSessionBadge", () => {
  it("marks only the owned case — the terminal gets no second mark", () => {
    expect(renderToStaticMarkup(<OwnedSessionBadge native />)).toContain(
      'data-testid="owned-session-badge"',
    );
    expect(renderToStaticMarkup(<OwnedSessionBadge native={false} />)).toBe("");
  });
});

function keys(props: { native: boolean }): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <SendKeysCard workspaceId="w1" status="active" native={props.native} />
    </QueryClientProvider>,
  );
}

describe("SendKeysCard on a native session", () => {
  it("renders nothing: there is no terminal, and cancel lives with the lifecycle verbs", () => {
    expect(keys({ native: true })).toBe("");
  });

  it("keeps the full keyboard for a terminal session", () => {
    const html = keys({ native: false });
    expect(html).toContain('data-testid="send-keys-arrows"');
    expect(html).not.toContain('data-testid="chat-interrupt"');
  });
});
