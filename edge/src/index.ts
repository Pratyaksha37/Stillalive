/**
 * Smart links at the edge: always on, no cold start. `/p/<slug>` asks the API whether the
 * project is warm; if not, it serves an honest loading page that polls until a real
 * end-to-end check passes, then redirects.
 */
import template from "../../backend/stillalive/templates/waking.html";
import { parseRoute, renderPage } from "./page";

export interface Env {
  API_URL: string;
  EDGE_SHARED_SECRET?: string;
}

interface VisitDecision {
  action: "redirect" | "wait" | "rate_limited" | "not_found" | "unavailable";
  visit_id: string | null;
  redirect_url: string | null;
  fallback_url: string | null;
  project_name: string | null;
  expected_seconds: number;
}

function apiFetch(env: Env, path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  if (env.EDGE_SHARED_SECRET) headers.set("X-Edge-Secret", env.EDGE_SHARED_SECRET);
  return fetch(`${env.API_URL.replace(/\/$/, "")}${path}`, { ...init, headers });
}

const NO_STORE = { "Cache-Control": "no-store", "X-Robots-Tag": "noindex" };

function textPage(status: number, title: string, body: string): Response {
  const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${title}</title><body style="font:15px system-ui;max-width:420px;margin:15vh auto;padding:0 24px"><h1 style="font-size:20px">${title}</h1><p>${body}</p></body>`;
  return new Response(html, { status, headers: { "Content-Type": "text/html; charset=utf-8", ...NO_STORE } });
}

async function open(request: Request, env: Env, slug: string): Promise<Response> {
  let decision: VisitDecision;
  try {
    const resp = await apiFetch(env, `/api/public/links/${slug}/visit`, {
      method: "POST",
      body: JSON.stringify({
        ip: request.headers.get("CF-Connecting-IP") ?? "",
        user_agent: request.headers.get("User-Agent") ?? "",
        method: request.method,
      }),
    });
    if (!resp.ok) throw new Error(`api ${resp.status}`);
    decision = await resp.json();
  } catch {
    return textPage(503, "Temporarily unavailable", "The demo service could not be reached. Please try again shortly.");
  }

  if (decision.action === "not_found") return textPage(404, "Demo not found", "This link does not point to a demo.");
  if (decision.action === "redirect" && decision.redirect_url) {
    return Response.redirect(decision.redirect_url, 302);
  }
  if (request.method === "HEAD") return new Response(null, { status: 200, headers: NO_STORE });

  const html = renderPage(template, {
    project: decision.project_name ?? slug,
    statusUrl: `/p/${slug}/status?visit=${decision.visit_id}`,
    leftUrl: `/p/${slug}/left?visit=${decision.visit_id}`,
    expected: decision.expected_seconds,
    mode: decision.action,
    fallback: decision.fallback_url ?? "",
  });
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", ...NO_STORE } });
}

async function proxy(env: Env, path: string, method: string): Promise<Response> {
  const resp = await apiFetch(env, path, { method });
  return new Response(resp.body, {
    status: resp.status,
    headers: { "Content-Type": resp.headers.get("Content-Type") ?? "application/json", ...NO_STORE },
  });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const badge = /^\/badge\/([a-z0-9][a-z0-9-]{1,62})\.svg$/.exec(url.pathname);
    if (badge) {
      const resp = await apiFetch(env, `/badge/${badge[1]}.svg`);
      return new Response(resp.body, {
        status: resp.status,
        headers: { "Content-Type": "image/svg+xml", "Cache-Control": "max-age=300" },
      });
    }
    const route = parseRoute(url.pathname);
    if (!route) return textPage(404, "Not found", "Nothing here.");
    const visit = url.searchParams.get("visit") ?? "";
    if (route.action !== "open" && !/^[a-f0-9]{32}$/.test(visit)) {
      return new Response("bad visit id", { status: 400 });
    }
    if (route.action === "status") return proxy(env, `/api/public/visits/${visit}`, "GET");
    if (route.action === "left") return proxy(env, `/api/public/visits/${visit}/left`, "POST");
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("method not allowed", { status: 405 });
    }
    return open(request, env, route.slug);
  },
};
