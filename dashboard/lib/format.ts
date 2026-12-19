export function relative(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const diff = new Date(iso).getTime() - now;
  const abs = Math.abs(diff);
  const minutes = Math.round(abs / 60000);
  const hours = Math.round(abs / 3600000);
  const days = Math.round(abs / 86400000);
  const text =
    minutes < 1 ? "just now" : minutes < 60 ? `${minutes} min` : hours < 48 ? `${hours} h` : `${days} days`;
  if (text === "just now") return text;
  return diff >= 0 ? `in ${text}` : `${text} ago`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function riskSentence(name: string, risk: string | null, at: string | null): string {
  if (!risk || !at) return "No upcoming risk";
  const label = risk.replace(/_/g, " ");
  if (risk === "sleep") return `Sleeps ${relative(at)} if idle`;
  return `${name}: ${label} ${relative(at)}`;
}

export function urgency(risk: string | null, at: string | null): "ok" | "warn" | "danger" {
  if (!risk || !at || risk === "sleep") return "ok";
  const hours = (new Date(at).getTime() - Date.now()) / 3600000;
  if (hours <= 72) return "danger";
  if (hours <= 24 * 7) return "warn";
  return "ok";
}

export function eventSummary(type: string, payload: Record<string, unknown>): string {
  const p = payload as Record<string, string | undefined>;
  switch (type) {
    case "keep_safe":
      return `Keep-safe: ${p.detail ?? ""}`;
    case "state_changed":
      return `State ${p.previous} → ${p.current}. ${p.detail ?? ""}`;
    case "alert_sent":
      return `Alert sent: ${p.subject}`;
    case "connection_broken":
      return `Credential rejected: ${p.error}`;
    case "job_failed":
      return `${p.job_type} failed after ${p.attempts} attempts: ${p.error}`;
    case "warm_window_dropped":
    case "migration_step":
    case "migration_rolled_back":
    case "migration_refused":
      return p.detail ?? type;
    case "recovery_requested":
    case "expiry_check":
    case "snapshot":
      return p.detail ?? type;
    case "health_check":
      return `${p.ok ? "Check passed" : "Check failed"}: ${p.detail ?? ""}`;
    case "approval_requested":
      return `Approval needed: ${p.step}`;
    case "approval_granted":
      return `Approved: ${p.step}`;
    case "advisor":
      return p.detail ?? "Advice";
    default:
      return (p.detail as string) ?? (p.reason as string) ?? type.replace(/_/g, " ");
  }
}
