/**
 * The session cookie's name for the Host the browser used (a proxy's X-Forwarded-Host wins).
 * Browsers scope cookies by host and ignore the port, so two Grove dashboards on one host (a
 * local one on 127.0.0.1:3000 and a remote one tunnelled to 127.0.0.1:13000) would overwrite each
 * other's `grove_session` and log each other out. Suffixing the browser-facing port keeps them
 * apart; a Host without a port keeps the plain name. No Node imports: the edge middleware uses it.
 */
export function sessionCookieName(headers: { get(name: string): string | null }): string {
  const host = headers.get("x-forwarded-host")?.split(",")[0].trim() || headers.get("host");
  const port = host?.match(/:(\d+)$/)?.[1];
  return port ? `grove_session_${port}` : "grove_session";
}
