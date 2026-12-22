const ANSI_ESCAPE_RE = /\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])/g;
const LOGURU_PREFIX_RE =
  /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*\|\s*(?:TRACE|DEBUG|INFO|SUCCESS|WARNING|WARN|ERROR|CRITICAL)\s*(?:\|[^:]*?)?:\s*([\s\S]*)$/i;

/** Remove ANSI escape sequences (CSI, OSC, and 2-byte escapes). */
export function stripAnsi(input: string | null | undefined): string {
  if (!input) return "";
  return String(input).replace(ANSI_ESCAPE_RE, "");
}

/** Strip ANSI escape sequences and redundant leading loguru timestamp/level prefix. */
export function formatLogMessage(input: string | null | undefined): string {
  const cleaned = stripAnsi(input);
  const trimmed = cleaned.trim();
  if (!trimmed) return "";
  const match = LOGURU_PREFIX_RE.exec(trimmed);
  if (match) {
    return match[1].trim() || trimmed;
  }
  return trimmed;
}

/** Strip ANSI escape sequences while preserving multiline formatting and indentation. */
export function formatLogDetail(input: string | null | undefined): string {
  return stripAnsi(input);
}
