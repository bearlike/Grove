# Authentication & pairing

## Pair a device with Grove

The [web dashboard](use-webapp.md) talks to a real HTTP daemon, so it needs to know who is calling.
Grove borrows the model your headphones already use: a new device asks to connect, both sides show
the same short code, and you approve it on the host. The daemon binds loopback, and pairing is how a
device earns access.

## The handshake

Pairing is a three-step handshake, out of band, and a browser's first visit lands on a pairing screen.

- **Step one, on the device.** Edit the suggested label, such as "Pixel 8", then request pairing. The daemon returns a code.
- **Step two, on the device.** The browser shows an eight-character code, `XXXX-XXXX`, and polls. Compare it against the host before approving.
- **Step three, on the host.** Confirm the matching code. Approval redirects the browser into the dashboard.

<div class="swiper ms-shots">
  <div class="swiper-wrapper">
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-pair-device.png" alt="Web dashboard pairing screen with a device-name field">
        <figcaption>Step 1, on the device. Name it, then request pairing.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/webapp-pair-code.png" alt="Web dashboard showing the pairing code to confirm on the host">
        <figcaption>Step 2, on the device. The code to confirm on the host, expiring after five minutes.</figcaption>
      </figure>
    </div>
    <div class="swiper-slide">
      <figure>
        <img loading="lazy" src="../img/screenshots/tui-pair-approve.png" alt="Grove TUI pairing modal prompting to approve a new device">
        <figcaption>Step 3, on the host. The TUI pops this modal on its own: approve with <kbd>a</kbd>, deny with <kbd>d</kbd>.</figcaption>
      </figure>
    </div>
  </div>
  <div class="swiper-pagination"></div>
  <div class="swiper-button-prev"></div>
  <div class="swiper-button-next"></div>
</div>

## Approving on the host

Both ways to approve run on the host, since approval never travels over HTTP: the TUI's own modal, or
the CLI on a headless host.

```bash
grove auth pending                 # list requests; each line shows the code
grove auth approve <challenge-id>  # approve the matching one
grove auth deny <challenge-id>     # reject it
```

Approve only when the codes match. That single check stops someone who merely reached the pairing
screen. The code expires after five minutes, and the device starts over.

## Managing sessions

A session lasts thirty days, renewing on every use, so a daily device pairs once.

```bash
grove auth sessions                # active sessions with labels and expiry
grove auth revoke <session-id>     # lock a device out until it pairs again
```

The full reference lives on the [CLI page](use-cli.md#grove-auth).

## Sign in as a person

Pairing names a device. When several people share one Grove, or several daemons sit behind a [federation](features-federation.md) hub, Grove needs to know which person is asking, so it signs people in with your organisation's OpenID Connect provider instead.

```mermaid
flowchart TB
    subgraph browser["Web dashboard"]
        direction LR
        B1["Sign in"] --> B2["Provider login,<br/>auth code + PKCE"]
        B2 --> B3["Web server holds<br/>the ID token"]
    end
    subgraph cli["CLI"]
        direction LR
        C1["grove auth login"] --> C2["Opens dashboard<br/>at challenge URL"]
        C2 --> C3["Signed-in person<br/>confirms code"]
    end
    subgraph daemon["Daemon"]
        direction LR
        D1["POST /auth/oidc/session"] --> D2["Verify against<br/>the issuer's keys"]
        D2 --> D3["Grove session<br/>naming the person"]
    end
    browser ~~~ cli
    cli ~~~ daemon
    B3 --> D1
    C3 --> D3
```

- **The browser uses the authorization code flow with PKCE.** The dashboard's web server is the client, and the browser only ever sees redirects and its own `HttpOnly` session cookie.
- **The CLI opens the browser and reuses the dashboard's sign-in.** `grove auth login` starts a login challenge, always prints the approval URL and short code (so it works over SSH too), opens the dashboard when attached to a terminal, and polls until you confirm the code in your browser. It saves the resulting Grove session with owner-only permissions so every local client acts as you. `grove auth logout` forgets it. No second OIDC client registration is needed.
- **Terminal sign-in approval vs. device pairing.** A signed-in person may approve their own terminal sign-in over HTTP (`POST /auth/login/{id}/approve`) after confirming the short code in the dashboard. Device pairing approval stays strictly host-only — there is no HTTP endpoint to approve a paired device.
- **The daemon trusts nothing it did not verify.** Both flows hand the ID token to the daemon once, it checks the signature against the issuer's published keys, and it answers with an ordinary Grove session. A forged token fails there, whatever the client claimed.
- **Any OIDC provider works.** Grove reads the issuer's discovery document, and it picks up a rotated signing key on the next sign-in without a restart.
- **Daemons never sign in this way.** Federated daemons trust each other through their own per-node key, so a person's login plays no part in daemon-to-daemon calls. In a federation whose people sign in, paired devices and new device pairing are refused, because a paired device names no person; the host's own local processes (native workers, hub forwarding, and the host CLI) keep working. A federation with no issuer configured is one person's machines and keeps pairing.

## Personal API tokens

A signed-in person can mint named, expiring API tokens for scripts, CI, or remote MCP clients (`GROVE_API_TOKEN`):

```bash
grove auth token create ci-runner --expires-days 30   # prints the bearer once
grove auth token list                                 # list your own sessions and tokens
grove auth token revoke <session-id>                  # revoke one of your own
```

You can also create and revoke API tokens from the account menu (**API tokens**) in the web dashboard.

- **Same store, same bearer path.** An API token is a Grove session with a fixed (non-sliding) expiry stored as a SHA-256 hash in `auth.json`. Pass it in `GROVE_API_TOKEN` anywhere a Grove client or `grove-mcp` talks to the daemon.
- **Scoped to yourself.** Over HTTP (`GET /auth/sessions` and `DELETE /auth/sessions/{id}`), a signed-in person lists and revokes only their own sessions and API tokens. The host's own CLI (`grove auth sessions` / `grove auth revoke`) still sees all sessions on the machine.

## Mine and everyone

Every workspace records who created it. The fleet opens on yours, and one filter widens it.

- **The fleet starts on what you created.** A workspace records its creator's subject (`created_by`) and issuer (`created_issuer`), and `owner_id` (`usr_<32 hex>`) names their [Inbox](features-inbox.md) mailbox (first 8 hex = realm digest of the issuer or `00000000` for the host user; last 24 hex = digest of issuer plus subject, so an email change never orphans your work). Sessions and the dashboard display your verified email address instead of a raw numeric subject. Workspaces made by the host's own user read as `local`.
- **Everyone's workspaces is a view, not a permission.** The filter in the fleet menu shows every person's workspaces, and turning it off hides nothing anyone is forbidden to read.
- **Everyone may read every workspace.** Sign-in answers "who is asking" for attribution and federation. It does not partition the fleet.
- **Without OIDC nothing changes.** A host with no issuer configured keeps device pairing exactly as above.

## The security model

Grove's access control rests on keeping the daemon private and letting people in by hand.

- **Loopback by default.** `grove daemon serve` binds `127.0.0.1`, no blessed `--host 0.0.0.0`. Reach it from elsewhere by forwarding a port over SSH. See [reaching the dashboard from outside](use-webapp.md#reaching-it-from-outside-the-network).
- **Only two open endpoints.** `/healthz` and the pairing handshake answer without a session. Every other endpoint needs a session token as `Authorization: Bearer`.
- **Approval cannot cross the wire for device pairing.** The daemon exposes deny over HTTP, never device-pairing approve, so only the host's TUI or CLI can grant a device pairing request. A signed-in person may approve their own terminal sign-in (`grove auth login`) over HTTP through `POST /auth/login/{id}/approve`, which refuses device-pairing challenges and non-human callers.
- **Secrets stay where they belong.** Session tokens live only as SHA-256 hashes, in `${user_config_dir}/grove/auth.json`, mode `0600`. The plaintext token reaches the device once, never touching disk. In the browser it never appears: the server holds it, giving an `HttpOnly` cookie.

## Configure sign-in

OIDC is off until an issuer is set. `grove web` passes the issuer and client id to the dashboard's server, and a confidential client's secret is read from that server's environment only, as `GROVE_OIDC_CLIENT_SECRET`, so it never reaches the daemon or the browser.

```json title="~/.config/grove/config.json"
{
  "auth": {
    "oidc": {
      "issuer": "https://login.example.com",
      "client_id": "grove",
      "allowed_domains": ["example.com"],
      "allowed_emails": ["contractor@partner.example"]
    }
  }
}
```

`audience` defaults to the client id. When `allowed_domains` or `allowed_emails` is set, Grove refuses any ID token whose `email` claim is missing, not marked `email_verified: true`, or does not match either list. Leaving both lists empty permits anyone the issuer signs in. Every field is in the [Configuration Reference](configure-reference.md).

## See also

- [Federation](features-federation.md): how daemons trust each other.
- [Web dashboard](use-webapp.md): what the paired session unlocks.
- [CLI](use-cli.md#grove-auth): the `grove auth` command group.
