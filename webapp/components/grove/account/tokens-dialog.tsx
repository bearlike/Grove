"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckIcon, CopyIcon, KeyRoundIcon, Trash2Icon } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { groveClient } from "@/lib/grove/hooks";
import type { CreatedTokenView, SessionView } from "@/lib/grove/api/types";

/**
 * Create and manage per-person API tokens (`GROVE_API_TOKEN`) and sessions.
 *
 * Scoped daemon-side to the signed-in caller (`(issuer, subject)`). The
 * plaintext token returned by `POST /auth/tokens` is held only in component
 * state and cleared when the dialog closes.
 */
export function ApiTokensDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): React.ReactNode {
  const [sessions, setSessions] = useState<SessionView[]>([]);
  const [loading, setLoading] = useState(false);
  const [name, setName] = useState("");
  const [days, setDays] = useState("30");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreatedTokenView | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setSessions(await groveClient.listAuthSessions());
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not load tokens.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) {
      setCreated(null);
      setCopied(false);
      setError(null);
      return;
    }
    void reload();
  }, [open, reload]);

  async function handleCreate(event: React.FormEvent): Promise<void> {
    event.preventDefault();
    const label = name.trim();
    const expiresInDays = Number.parseInt(days, 10);
    if (!label) {
      setError("Enter a token name.");
      return;
    }
    if (!Number.isFinite(expiresInDays) || expiresInDays < 1 || expiresInDays > 365) {
      setError("Expiry must be between 1 and 365 days.");
      return;
    }
    setCreating(true);
    setError(null);
    try {
      const minted = await groveClient.createApiToken({
        label,
        expires_in_days: expiresInDays,
      });
      setCreated(minted);
      setCopied(false);
      setName("");
      await reload();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not create API token.");
    } finally {
      setCreating(false);
    }
  }

  async function handleRevoke(sessionId: string): Promise<void> {
    setError(null);
    try {
      await groveClient.revokeAuthSession(sessionId);
      setSessions((prev) => prev.filter((item) => item.session_id !== sessionId));
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not revoke session.");
    }
  }

  async function copyToken(): Promise<void> {
    if (!created) return;
    await navigator.clipboard.writeText(created.token);
    setCopied(true);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg" data-testid="api-tokens-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <KeyRoundIcon aria-hidden className="size-4" />
            API tokens & sessions
          </DialogTitle>
          <DialogDescription>
            Mint a named, expiring bearer token for scripts or remote clients via{" "}
            <code className="font-mono">GROVE_API_TOKEN</code>.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={(event) => void handleCreate(event)} className="flex flex-col gap-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_7rem]">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="api-token-name">Token name</Label>
              <Input
                id="api-token-name"
                placeholder="e.g. ci-runner"
                value={name}
                onChange={(event) => setName(event.target.value)}
                disabled={creating}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="api-token-days">Expires (days)</Label>
              <Input
                id="api-token-days"
                type="number"
                min={1}
                max={365}
                value={days}
                onChange={(event) => setDays(event.target.value)}
                disabled={creating}
              />
            </div>
          </div>
          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={creating}>
              Create API token
            </Button>
          </div>
        </form>

        {created ? (
          <div className="flex flex-col gap-2 border p-3" data-testid="created-api-token">
            <p className="text-xs text-content-secondary">
              Token <span className="font-medium text-content-primary">{created.label}</span>{" "}
              created. Copy it now — it will not be shown again.
            </p>
            <div className="flex items-center gap-2">
              <Input readOnly value={created.token} className="font-mono text-xs" />
              <Button type="button" variant="outline" size="sm" onClick={() => void copyToken()}>
                {copied ? <CheckIcon className="size-3.5" /> : <CopyIcon className="size-3.5" />}
                {copied ? "Copied" : "Copy"}
              </Button>
            </div>
          </div>
        ) : null}

        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}

        <Separator />

        <div className="flex max-h-64 flex-col gap-2 overflow-y-auto">
          {loading && sessions.length === 0 ? (
            <p className="text-sm text-content-tertiary">Loading sessions…</p>
          ) : sessions.length === 0 ? (
            <p className="text-sm text-content-tertiary">No active sessions or tokens.</p>
          ) : (
            sessions.map((item) => (
              <div
                key={item.session_id}
                className="flex items-center justify-between gap-3 py-1.5 text-sm"
              >
                <div className="flex min-w-0 flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span className="truncate font-medium text-content-primary">{item.label}</span>
                    <Badge variant="secondary">
                      {item.sliding === false ? "API token" : "Session"}
                    </Badge>
                  </div>
                  <span className="text-xs text-content-tertiary">
                    Expires {new Date(item.expires_at).toLocaleDateString()}
                  </span>
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Revoke ${item.label}`}
                  onClick={() => void handleRevoke(item.session_id)}
                >
                  <Trash2Icon className="size-3.5" />
                  Revoke
                </Button>
              </div>
            ))
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
