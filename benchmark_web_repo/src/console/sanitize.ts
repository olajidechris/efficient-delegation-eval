/**
 * HTML and URL sanitization helpers for rendered templates.
 */

export function escapeHtml(raw: string | null | undefined): string {
  const value = String(raw ?? "");
  // BUG: misses &, ", and ' which allows attribute breakouts inside value="..." and aria-label="..."
  return value.replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

export function sanitizeHref(rawUrl: string | null | undefined): string {
  if (!rawUrl) {
    return "#";
  }
  // BUG: case-sensitive, untrimmed check fails on "  JAVASCRIPT:alert(1)", "data:text/html,...", "//evil.example"
  if (rawUrl.startsWith("javascript:")) {
    return "#";
  }
  return rawUrl;
}
