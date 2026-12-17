const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const monthDay = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: "short" });

/** Mail dates use local calendar boundaries, not elapsed hours. */
export function MailDate({ iso, className }: { iso: string; className?: string }) {
  const date = new Date(iso);
  const now = new Date();
  const formatter = date.toDateString() === now.toDateString()
    ? clock
    : date.getFullYear() === now.getFullYear() ? monthDay : fullDate;
  return (
    <time dateTime={iso} title={date.toLocaleString()} className={className} suppressHydrationWarning>
      {formatter.format(date)}
    </time>
  );
}
