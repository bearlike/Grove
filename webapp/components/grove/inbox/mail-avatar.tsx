"use client";

import type { ReactNode } from "react";

import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { senderInitials, senderToneIndex } from "@/lib/grove/adapters/inbox";
import { cn } from "@/lib/utils";

/**
 * Circular initials badge for a workspace sender or the signed-in person.
 *
 * Args:
 *   name: Display name used to compute up to two initials.
 *   toneKey: Stable key (address or name) mapped to a deterministic tone bucket.
 *   self: True when representing the signed-in user.
 *   size: Avatar size variant forwarded to `ui/avatar`.
 *   className: Optional layout classes.
 * Returns:
 *   Rendered `Avatar` with `AvatarFallback`.
 */
export function MailAvatar({
  name,
  toneKey,
  self = false,
  size = "default",
  className,
}: {
  readonly name: string;
  readonly toneKey?: string;
  readonly self?: boolean;
  readonly size?: "sm" | "default" | "lg";
  readonly className?: string;
}): ReactNode {
  const initials = senderInitials(name);
  const tone = self ? undefined : senderToneIndex(toneKey ?? name);

  return (
    <Avatar
      aria-hidden
      size={size}
      data-tone={tone}
      data-self={self ? "true" : undefined}
      className={cn("mail-avatar shrink-0", className)}
    >
      <AvatarFallback>{initials}</AvatarFallback>
    </Avatar>
  );
}
