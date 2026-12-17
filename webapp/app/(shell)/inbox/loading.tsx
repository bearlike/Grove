import { MailIndexSkeleton } from "@/components/grove/inbox/mail-index";
import { ShellHeader } from "@/components/grove/shell/shell-header";

/** Loading skeleton mirroring `./page.tsx`: shell header and conversation list rows. */
export default function Loading(): React.ReactNode {
  return (
    <>
      <ShellHeader title="Inbox" />
      <MailIndexSkeleton />
    </>
  );
}
