"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api, patch, post, type Project } from "@/lib/api";
import { dateTime } from "@/lib/format";

interface Wake {
  id: string;
  status: string;
  trigger: string;
  steps: { name: string; status: string; detail?: string }[];
  detail: string | null;
  started_at: string;
  seconds: number | null;
}

interface Analytics {
  days: number;
  visits: number;
  bot_warmups: number;
  left_during_wake: number;
  reached_demo: number;
  median_wait_seconds: number | null;
  wakes: number;
  median_wake_seconds: number | null;
  failed_wakes: number;
}

interface Check {
  ok: boolean;
  detail: string;
  status: number | null;
  seconds: number;
  configured: boolean;
}

export default function DemoPanel({ project, onSaved }: { project: Project; onSaved: () => void }) {
  const [form, setForm] = useState({
    smart_link_slug: project.smart_link_slug ?? "",
    redirect_url: project.redirect_url ?? "",
    fallback_url: project.fallback_url ?? "",
    health_check: JSON.stringify(project.health_check ?? {}, null, 2),
  });
  const [wakes, setWakes] = useState<Wake[]>([]);
  const [stats, setStats] = useState<Analytics | null>(null);
  const [check, setCheck] = useState<Check | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<Wake[]>(`/projects/${project.id}/wakes`).then(setWakes);
    api<Analytics>(`/projects/${project.id}/analytics`).then(setStats);
  }, [project.id]);
  useEffect(load, [load]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setError(null);
    let health: unknown;
    try {
      health = JSON.parse(form.health_check || "{}");
    } catch {
      setError("Health check must be valid JSON");
      return;
    }
    try {
      await patch(`/projects/${project.id}`, {
        smart_link_slug: form.smart_link_slug || null,
        redirect_url: form.redirect_url || null,
        fallback_url: form.fallback_url || null,
        health_check: health,
      });
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    }
  }

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    } finally {
      setBusy(false);
      load();
    }
  }

  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <h2 style={{ marginTop: 0 }}>Demo link and health check</h2>
      <form onSubmit={save}>
        <div className="grid">
          <div>
            <label>Smart link slug</label>
            <input
              value={form.smart_link_slug}
              placeholder="rag"
              onChange={(e) => setForm({ ...form, smart_link_slug: e.target.value })}
            />
          </div>
          <div>
            <label>Send visitors to</label>
            <input
              value={form.redirect_url}
              placeholder="https://rag.vercel.app"
              onChange={(e) => setForm({ ...form, redirect_url: e.target.value })}
            />
          </div>
          <div>
            <label>Fallback (video or screenshots)</label>
            <input
              value={form.fallback_url}
              placeholder="https://youtu.be/…"
              onChange={(e) => setForm({ ...form, fallback_url: e.target.value })}
            />
          </div>
        </div>
        <label>End-to-end check (JSON)</label>
        <textarea
          rows={6}
          style={{ fontFamily: "ui-monospace, monospace" }}
          value={form.health_check}
          placeholder='{"url": "https://api.example.com/ask", "method": "POST", "json": {"q": "hi"}, "expect_text": "answer"}'
          onChange={(e) => setForm({ ...form, health_check: e.target.value })}
        />
        <p className="muted">
          A real request through the whole chain. Use <code>expect_text</code> for a field only a real answer
          has, <code>reject_text</code> for errors that arrive with HTTP 200, and <code>interval_hours</code>{" "}
          to run it on a schedule.
        </p>
        <div className="row">
          <button className="primary">Save</button>
          <button
            type="button"
            disabled={busy}
            onClick={() => run(async () => setCheck(await post<Check>(`/projects/${project.id}/check`)))}
          >
            Run check
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => run(async () => void (await post(`/projects/${project.id}/wake`)))}
          >
            Wake chain now
          </button>
          {project.smart_link_slug && (
            <a href={`/p/${project.smart_link_slug}`} target="_blank" rel="noreferrer">
              /p/{project.smart_link_slug}
            </a>
          )}
        </div>
      </form>
      {check && (
        <p className={check.ok ? "" : "error"}>
          {check.ok ? "✓" : "✗"} {check.detail}
        </p>
      )}
      {error && <p className="error">{error}</p>}

      {stats && (
        <div className="grid" style={{ marginTop: 16 }}>
          <div>
            <div className="stat">{stats.visits}</div>
            <div className="muted">visits in {stats.days} days</div>
          </div>
          <div>
            <div className="stat">{stats.median_wake_seconds ?? "—"}</div>
            <div className="muted">median seconds to a passing check</div>
          </div>
          <div>
            <div className="stat">{stats.left_during_wake}</div>
            <div className="muted">left while waiting</div>
          </div>
          <div>
            <div className="stat">{stats.bot_warmups}</div>
            <div className="muted">bot and preview opens (not counted)</div>
          </div>
        </div>
      )}

      <h2>Recent wakes</h2>
      <table>
        <thead>
          <tr>
            <th>Started</th>
            <th>Trigger</th>
            <th>Result</th>
            <th>Steps</th>
          </tr>
        </thead>
        <tbody>
          {wakes.map((w) => (
            <tr key={w.id}>
              <td className="muted">{dateTime(w.started_at)}</td>
              <td>{w.trigger}</td>
              <td className={w.status === "ready" ? "" : w.status === "waking" ? "muted" : "risk-danger"}>
                {w.status}
                {w.seconds !== null && ` in ${w.seconds}s`}
              </td>
              <td className="muted">{w.steps.map((s) => `${s.name}: ${s.status}`).join(" → ")}</td>
            </tr>
          ))}
          {wakes.length === 0 && (
            <tr>
              <td colSpan={4} className="muted">
                No wakes yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
