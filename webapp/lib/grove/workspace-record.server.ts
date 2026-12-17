import { cookies, headers } from "next/headers";

import { sessionCookieName, sharedCookieStore } from "@/lib/auth/cookie-store";

const daemonUrl = process.env.GROVE_DAEMON_URL ?? "http://127.0.0.1:7421";

/**
 * One workspace's record, read on the server to title a tab.
 *
 * It talks to the daemon directly instead of through `/api/grove/…`: that
 * proxy exists to attach a token to a request arriving from a browser, and
 * calling it from the server would need an absolute self-URL and a second hop.
 *
 * @param id The workspace id from the route.
 * @returns The record as the daemon serves it, or `null` for every reason it
 *   might be absent: no cookie, a revoked session, a dead daemon, an unknown
 *   workspace. Titling a tab is never worth failing a page render for.
 */
export async function workspaceRecord(id: string): Promise<Record<string, unknown> | null> {
  try {
    const cookieId = (await cookies()).get(sessionCookieName(await headers()))?.value;
    if (!cookieId) return null;
    const entry = await sharedCookieStore().lookup(cookieId);
    if (!entry) return null;

    const response = await fetch(`${daemonUrl}/workspaces/${encodeURIComponent(id)}`, {
      headers: { accept: "application/json", authorization: `Bearer ${entry.daemonToken}` },
      cache: "no-store",
    });
    if (!response.ok) return null;
    return (await response.json()) as Record<string, unknown>;
  } catch {
    return null;
  }
}

/**
 * The workspace's human title, narrowed at the boundary.
 *
 * @returns The title, or `null` when the record is absent or its title is
 *   empty or not a string, so a caller falls back to a noun and never prints
 *   `undefined` into a tab.
 */
export function workspaceTitleOf(record: Record<string, unknown> | null): string | null {
  const title = record?.title;
  return typeof title === "string" && title.trim() !== "" ? title : null;
}
