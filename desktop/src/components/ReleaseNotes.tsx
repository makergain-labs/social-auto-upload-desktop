import { MarkdownPreview } from "@/components/MarkdownPreview";
import { releaseNotesBody } from "@/lib/releaseNotes";
import { cn } from "@/lib/utils";

/** What changed in a version, as plain text without a frame of its own. */
export function ReleaseNotes({ notes, className }: { notes: string; className?: string }) {
  const body = releaseNotesBody(notes);
  if (!body) return null;
  return (
    <MarkdownPreview
      content={body}
      theme="plain"
      className={cn("rounded-none border-0 bg-transparent p-0 text-[13px]", className)}
    />
  );
}
