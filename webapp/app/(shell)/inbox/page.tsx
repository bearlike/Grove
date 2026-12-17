import { Suspense } from "react";
import type { Metadata } from "next";

import { InboxPage } from "@/components/grove/inbox/inbox-page";
import { MailIndexSkeleton } from "@/components/grove/inbox/mail-index";
import { sectionFor } from "@/components/grove/shell/nav";
import { ShellHeader } from "@/components/grove/shell/shell-header";

/** Page title derived from `NAV_ITEMS`, matching every other shell route. */
export const metadata: Metadata = { title: sectionFor("/inbox").label };

/** Grove Inbox route: read agent mail, answer questions, and compose messages. */
export default function Page(): React.ReactNode {
  return (
    <Suspense
      fallback={
        <>
          <ShellHeader title="Inbox" />
          <MailIndexSkeleton />
        </>
      }
    >
      <InboxPage />
    </Suspense>
  );
}
