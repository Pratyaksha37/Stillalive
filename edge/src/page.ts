export interface PageValues {
  project: string;
  statusUrl: string;
  leftUrl: string;
  expected: number;
  mode: string;
  fallback: string;
}

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function renderPage(template: string, v: PageValues): string {
  return template
    .replaceAll("{{PROJECT}}", escapeHtml(v.project))
    .replaceAll("{{STATUS_URL}}", v.statusUrl)
    .replaceAll("{{LEFT_URL}}", v.leftUrl)
    .replaceAll("{{EXPECTED}}", String(Math.max(1, Math.round(v.expected))))
    .replaceAll("{{MODE}}", v.mode === "wait" ? "wait" : v.mode)
    .replaceAll("{{FALLBACK}}", escapeHtml(v.fallback));
}

export function parseRoute(pathname: string): { slug: string; action: "open" | "status" | "left" } | null {
  const match = /^\/p\/([a-z0-9][a-z0-9-]{1,62})(?:\/(status|left))?\/?$/.exec(pathname);
  if (!match) return null;
  return { slug: match[1], action: (match[2] as "status" | "left") ?? "open" };
}
