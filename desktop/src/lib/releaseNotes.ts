/** Every release opens with "这一版的变化"; next to "发现新版本" that heading says nothing new. */
export function releaseNotesBody(notes: string): string {
  return notes.replace(/^\s*#{1,3}[ \t]*这一版的变化[ \t]*(\r?\n|$)/, "").trim();
}
