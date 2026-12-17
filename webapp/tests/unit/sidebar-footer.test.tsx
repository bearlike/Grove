import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const sidebar = readFileSync("components/grove/shell/app-sidebar.tsx", "utf8");
const account = readFileSync("components/grove/account/index.tsx", "utf8");

describe("sidebar footer", () => {
  it("hands the rail-route census to the list, leaving the footer to the account alone", () => {
    const footer = sidebar.slice(sidebar.indexOf("flex-col border-t"));

    expect(sidebar.indexOf("{RAIL_ITEMS.map((item) => (")).toBeGreaterThan(sidebar.indexOf("nav={"));
    expect(sidebar.match(/RAIL_ITEMS\.map/g)).toHaveLength(1);
    expect(footer.slice(0, footer.indexOf("</ScannedTextScope>"))).not.toContain("<NavRow");
    expect(footer).toContain("<AccountMenu");
  });

  it("keeps one native identity tooltip instead of stacking it with the identity value title", () => {
    expect(account).toContain("<TooltipContent");
    expect(account).not.toContain("title={`${user}@${host}`}");
  });

  it("displays the signed-in person's email when signed in via OIDC", () => {
    expect(account).toContain("useMe()");
    expect(account).toContain("session.email || session.subject");
  });

  it("exposes personal API token creation and revocation for signed-in people", () => {
    expect(account).toContain("ApiTokensDialog");
    expect(account).toContain("API tokens");
    const dialog = readFileSync("components/grove/account/tokens-dialog.tsx", "utf8");
    expect(dialog).toContain("groveClient.createApiToken");
    expect(dialog).toContain("groveClient.listAuthSessions");
    expect(dialog).toContain("groveClient.revokeAuthSession");
    expect(dialog).toContain("GROVE_API_TOKEN");
  });

  /**
   * The service strip MOVED to the status footer (#814) — it was not deleted
   * and it must not be duplicated. Pinned as an absence here because an absent
   * mechanism has no runtime artifact to assert against, and re-mounting it in
   * the rail is exactly the regression that would put two copies of the
   * version on one screen.
   */
  it("renders no daemon service facts of its own", () => {
    // MUTATION-TESTED. Grepping the source for `DaemonStatus` SURVIVED a
    // re-mount, because the word also appears in prose and in comments — a
    // token census cannot tell a mention from a mount. Assert on the IMPORT
    // (a component cannot be rendered without one) and on the daemon-fact
    // queries, which is what a re-implementation would have to reach for.
    expect(sidebar).not.toMatch(/import\s*{[^}]*DaemonStatus[^}]*}\s*from/);
    expect(sidebar).not.toContain("useWhoami");
    expect(sidebar).not.toContain("daemon-service-strip");
    expect(sidebar).not.toContain("started_at");
  });
});
