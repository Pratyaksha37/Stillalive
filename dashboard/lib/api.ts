export type ResourceState =
  | "active"
  | "sleeping"
  | "suspended"
  | "expiring"
  | "deleted"
  | "unknown";

export interface StateView {
  state: ResourceState;
  state_since: string | null;
  last_activity_at: string | null;
  last_checked_at: string | null;
  next_risk: string | null;
  next_risk_at: string | null;
  expires_at: string | null;
  rule_version: number | null;
  detail: string | null;
}

export interface Resource {
  id: string;
  project_id: string;
  connection_id: string | null;
  provider: string;
  kind: string;
  name: string;
  external_id: string | null;
  url: string | null;
  depends_on: string[];
  settings: Record<string, unknown>;
  actions_paused: boolean;
  state: StateView | null;
  last_action: { type: string; at: string; summary: string } | null;
}

export interface Project {
  id: string;
  name: string;
  smart_link_slug: string | null;
  redirect_url: string | null;
  fallback_url: string | null;
  health_check: Record<string, unknown>;
  priority: number;
  archived: boolean;
  resources: Resource[];
}

export interface Connection {
  id: string;
  provider: string;
  label: string;
  scopes: string[];
  status: "ok" | "broken" | "revoked";
  created_at: string;
}

export interface EventItem {
  id: string;
  resource_id: string | null;
  type: string;
  actor: "system" | "user";
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Discovered {
  kind: string;
  name: string;
  external_id: string;
  url: string | null;
  already_added: boolean;
}

export interface Provider {
  provider: string;
  kinds: string[];
}

const TOKEN_KEY = "stillalive.token";

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null) {
  if (token) window.localStorage.setItem(TOKEN_KEY, token);
  else window.localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const resp = await fetch(`/api${path}`, { ...init, headers });
  if (resp.status === 401 && typeof window !== "undefined" && !path.startsWith("/auth/")) {
    setToken(null);
    window.location.href = "/login";
  }
  if (!resp.ok) {
    let message = resp.statusText;
    try {
      const body = await resp.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* keep status text */
    }
    throw new ApiError(resp.status, message);
  }
  return resp.status === 204 ? (undefined as T) : resp.json();
}

export const post = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const patch = <T>(path: string, body: unknown) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });

export const del = (path: string) => api<void>(path, { method: "DELETE" });
