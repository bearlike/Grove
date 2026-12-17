"use client";

import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { CircleAlertIcon, CheckCircle2Icon } from "lucide-react";

import { AppLogo } from "@/components/grove/app-logo";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

type Challenge = {
  challenge_id: string;
  label: string;
  code: string;
  state: "pending" | "approved" | "denied" | "consumed" | "expired";
};

type Me = {
  subject: string;
  email?: string | null;
};

type ViewState =
  | { kind: "loading" }
  | { kind: "ready"; challenge: Challenge; person: string | null }
  | { kind: "submitting"; challenge: Challenge; person: string | null }
  | { kind: "approved"; label: string }
  | { kind: "denied"; label: string }
  | { kind: "error"; message: string };

/**
 * Browser confirmation page for `grove auth login`.
 *
 * Sits behind `middleware.ts`: an unauthenticated visit redirects to `/login`
 * with `?next=/auth/cli?challenge=...`, completes the existing OIDC browser
 * sign-in, and returns here so the signed-in person confirms the code.
 */
export default function CliLoginPage(): React.ReactNode {
  return (
    <Suspense>
      <CliLoginCard />
    </Suspense>
  );
}

function CliLoginCard(): React.ReactNode {
  const search = useSearchParams();
  const challengeId = search.get("challenge")?.trim() ?? "";
  const [state, setState] = useState<ViewState>(() =>
    challengeId
      ? { kind: "loading" }
      : { kind: "error", message: "Missing sign-in challenge id." },
  );

  useEffect(() => {
    if (!challengeId) return;
    let cancelled = false;
    void (async () => {
      try {
        const [challengeRes, meRes] = await Promise.all([
          fetch(`/api/grove/auth/login/${encodeURIComponent(challengeId)}`, {
            cache: "no-store",
          }),
          fetch("/api/grove/auth/sessions/me", { cache: "no-store" }),
        ]);
        if (cancelled) return;
        if (!challengeRes.ok) {
          setState({
            kind: "error",
            message:
              challengeRes.status === 404
                ? "This sign-in code was not found or has expired."
                : `Could not load sign-in challenge (${challengeRes.status}).`,
          });
          return;
        }
        const challenge = (await challengeRes.json()) as Challenge;
        const me = meRes.ok ? ((await meRes.json()) as Me) : null;
        const person =
          me && me.subject !== "local" ? (me.email || me.subject) : null;
        if (challenge.state === "expired") {
          setState({ kind: "error", message: "This sign-in code has expired." });
          return;
        }
        if (challenge.state === "denied") {
          setState({ kind: "denied", label: challenge.label });
          return;
        }
        if (challenge.state === "approved" || challenge.state === "consumed") {
          setState({ kind: "approved", label: challenge.label });
          return;
        }
        setState({ kind: "ready", challenge, person });
      } catch (error: unknown) {
        if (!cancelled) {
          setState({
            kind: "error",
            message:
              error instanceof Error
                ? error.message
                : "Could not reach the Grove daemon.",
          });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [challengeId]);

  async function decide(action: "approve" | "deny"): Promise<void> {
    if (state.kind !== "ready") return;
    const { challenge, person } = state;
    setState({ kind: "submitting", challenge, person });
    const path =
      action === "approve"
        ? `/api/grove/auth/login/${encodeURIComponent(challenge.challenge_id)}/approve`
        : `/api/grove/auth/pair/${encodeURIComponent(challenge.challenge_id)}/deny`;
    try {
      const response = await fetch(path, { method: "POST" });
      if (!response.ok) {
        let message = `Could not ${action} sign-in (${response.status}).`;
        try {
          const body = (await response.json()) as {
            detail?: { message?: string };
          };
          if (body.detail?.message) message = body.detail.message;
        } catch {
          // Keep status message.
        }
        setState({ kind: "error", message });
        return;
      }
      setState(
        action === "approve"
          ? { kind: "approved", label: challenge.label }
          : { kind: "denied", label: challenge.label },
      );
    } catch (error: unknown) {
      setState({
        kind: "error",
        message:
          error instanceof Error
            ? error.message
            : "Could not reach the Grove daemon.",
      });
    }
  }

  return (
    <main
      className="flex min-h-dvh flex-col items-center justify-center gap-6 p-6"
      data-testid="cli-login-page"
    >
      <AppLogo label="Grove" className="size-14" />

      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle className="text-lg">Confirm terminal sign-in</CardTitle>
          <CardDescription>
            Check that this code matches the one printed by your terminal.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {state.kind === "loading" ? (
            <p role="status" className="text-sm text-content-secondary">
              Loading sign-in request…
            </p>
          ) : state.kind === "ready" || state.kind === "submitting" ? (
            <div className="flex flex-col items-center gap-3">
              <output
                className="font-mono text-3xl"
                data-testid="cli-login-code"
              >
                {state.challenge.code}
              </output>
              <p className="text-sm text-content-secondary">
                Client:{" "}
                <span className="font-medium text-content-primary">
                  {state.challenge.label}
                </span>
              </p>
              {state.person ? (
                <p className="text-xs text-content-tertiary">
                  Signing in as {state.person}
                </p>
              ) : null}
            </div>
          ) : state.kind === "approved" ? (
            <div className="flex items-center gap-2 text-sm text-content-secondary">
              <CheckCircle2Icon
                aria-hidden
                className="size-4 shrink-0 text-success"
              />
              <span>
                Approved for{" "}
                <span className="font-medium text-content-primary">
                  {state.label}
                </span>
                . You can return to your terminal.
              </span>
            </div>
          ) : state.kind === "denied" ? (
            <p className="text-sm text-content-secondary">
              Sign-in denied for{" "}
              <span className="font-medium text-content-primary">
                {state.label}
              </span>
              .
            </p>
          ) : (
            <p
              role="alert"
              className="flex items-start gap-2 text-sm text-content-secondary"
            >
              <CircleAlertIcon
                aria-hidden
                className="mt-0.5 size-4 shrink-0 text-destructive"
              />
              <span>{state.message}</span>
            </p>
          )}
        </CardContent>
        {state.kind === "ready" || state.kind === "submitting" ? (
          <CardFooter className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={state.kind === "submitting"}
              onClick={() => void decide("deny")}
            >
              Deny
            </Button>
            <Button
              disabled={state.kind === "submitting"}
              onClick={() => void decide("approve")}
            >
              Approve sign-in
            </Button>
          </CardFooter>
        ) : null}
      </Card>
    </main>
  );
}
