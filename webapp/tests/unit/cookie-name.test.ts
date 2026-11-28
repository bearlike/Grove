import { describe, expect, it } from "vitest";

import { sessionCookieName } from "@/lib/auth/cookie-name";

const name = (h: Record<string, string>) => sessionCookieName(new Headers(h));

describe("sessionCookieName", () => {
  it("keeps two dashboards on one host apart by the browser-facing port", () => {
    expect(name({ host: "127.0.0.1:3000" })).toBe("grove_session_3000");
    expect(name({ host: "127.0.0.1:13000" })).toBe("grove_session_13000");
    expect(name({ host: "[::1]:13000" })).toBe("grove_session_13000");
  });

  it("uses the plain name when the Host has no port", () => {
    expect(name({ host: "grove.example.com" })).toBe("grove_session");
    expect(name({ host: "[::1]" })).toBe("grove_session");
    expect(name({})).toBe("grove_session");
  });

  it("prefers the first X-Forwarded-Host", () => {
    expect(name({ host: "127.0.0.1:3000", "x-forwarded-host": "grove.example.com, proxy:8080" })).toBe("grove_session");
    expect(name({ host: "127.0.0.1:3000", "x-forwarded-host": "localhost:13000" })).toBe("grove_session_13000");
  });
});
