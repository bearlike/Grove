"use client";

import { useEffect, useRef, useState } from "react";
import { TextMessagePartProvider } from "@assistant-ui/react";

import { MarkdownText } from "@/components/grove/workspace/markdown-text";
import { NewTabLinks } from "@/components/grove/workspace/new-tab-links";
import { cn } from "@/lib/utils";

/** Skip an opening Markdown heading only when the subject already says it. */
function withoutSubject(body: string, subject?: string) {
  const heading = body.match(/^\s*#{1,6}[ \t]+(.+?)\r?\n/);
  if (!heading || !subject) return body;
  const title = heading[1]!.trim().toLowerCase();
  const topic = subject.trim().toLowerCase();
  if (topic !== title && !topic.startsWith(`${title}:`)) return body;
  return body.slice(heading[0].length).trimStart() || body;
}

/** Measure the rendered output, so code, tables and diagrams stay intact when unfolded. */
export function LetterBody({ body, subject, className }: {
  body: string;
  subject?: string;
  className?: string;
}) {
  const content = useRef<HTMLDivElement>(null);
  const [long, setLong] = useState(false);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const node = content.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setLong((entry?.contentRect.height ?? 0) > 560));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const label = open ? "Show less" : "Show full message";
  return (
    <div className="mail-prose" data-folded={long && !open}>
      <div className="mail-prose-viewport" onFocusCapture={() => setOpen(true)}>
        <div ref={content}>
          <NewTabLinks className={cn("min-w-0 break-words text-sm text-content-primary", className)}
            data-testid="mail-letter-body">
            <TextMessagePartProvider text={withoutSubject(body, subject)}>
              <MarkdownText />
            </TextMessagePartProvider>
          </NewTabLinks>
        </div>
      </div>
      {long && (
        <button type="button" aria-expanded={open} aria-label={label} title={label}
          className="mail-ellipsis-btn" data-testid="mail-body-fold" onClick={() => setOpen(!open)}>
          {open ? label : "•••"}
        </button>
      )}
    </div>
  );
}
