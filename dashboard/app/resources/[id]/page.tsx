"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import MigrationPanel from "@/components/MigrationPanel";
import { StateBadge } from "@/components/ResourceTable";
import Shell from "@/components/Shell";
import { ApiError, api, del, type EventItem, patch, post, type Resource } from "@/lib/api";
import { dateTime, eventSummary, relative, riskSentence, urgency } from "@/lib/format";

export default function ResourcePage() {
  return (
    <Shell>
      <ResourceView />
    </Shell>
  );
}

function ResourceView() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [resource, setResource] = useState<Resource | null>(null);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Resource>(`/resources/${id}`).then(setResource).catch((e) => setError(e.message));
    api<EventItem[]>(`/events?resource_id=${id}`).then(setEvents);
  }, [id]);
  useEffect(load, [load]);

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label);
    setError(null);
    try {
      await fn();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed");
    } finally {
      setBusy(null);
    }
  }

  if (!resource) return <p className="muted">{error ?? "Loading…"}</p>;
  const st = resource.state;
  const level = urgency(st?.next_risk ?? null, st?.next_risk_at ?? null);

  return (
    <>
      <p>
        <Link href={`/projects/${resource.project_id}`}>← Project</Link>
      </p>
      <div className="row">
        <h1 style={{ marginRight: "auto" }}>{resource.name}</h1>
        <StateBadge state={st?.state ?? "unknown"} />
      </div>
      <p className="muted">
        {resource.provider} · {resource.kind.replace(/_/g, " ")}
        {resource.url && (
          <>
            {" · "}
            <a href={resource.url} target="_blank" rel="noreferrer">
              {resource.url}
            </a>
          </>
        )}
      </p>
      <div className="grid">
        <div className="panel">
          <div className="muted">Next risk</div>
          <div className={`risk-${level}`}>
            {riskSentence(resource.name, st?.next_risk ?? null, st?.next_risk_at ?? null)}
          </div>
          <div className="muted">{dateTime(st?.next_risk_at)}</div>
        </div>
        <div className="panel">
          <div className="muted">Last real activity</div>
          <div>{relative(st?.last_activity_at)}</div>
          <div className="muted">checked {relative(st?.last_checked_at)}</div>
        </div>
        <div className="panel">
          <div className="muted">Why</div>
          <div>{st?.detail ?? "Not checked yet."}</div>
          <div className="muted">rule v{st?.rule_version ?? "—"}</div>
        </div>
      </div>
      <div className="row" style={{ margin: "16px 0" }}>
        <button disabled={!!busy} onClick={() => act("refresh", () => post(`/resources/${id}/refresh`))}>
          {busy === "refresh" ? "Checking…" : "Check now"}
        </button>
        <button
          disabled={!!busy || resource.actions_paused}
          onClick={() => act("keep", () => post(`/resources/${id}/keep-safe`))}
        >
          {busy === "keep" ? "Running…" : "Run keep-safe now"}
        </button>
        <button
          disabled={!!busy}
          onClick={() =>
            act("pause", () => patch(`/resources/${id}`, { actions_paused: !resource.actions_paused }))
          }
        >
          {resource.actions_paused ? "Resume actions" : "Pause actions"}
        </button>
        {st?.state === "suspended" && ["supabase", "mongodb_atlas"].includes(resource.provider) && (
          <button
            className="primary"
            disabled={!!busy}
            onClick={() => act("recover", () => post(`/resources/${id}/recover`))}
          >
            {busy === "recover" ? "Requesting…" : "Restore it"}
          </button>
        )}
        <button
          disabled={!!busy}
          onClick={() =>
            confirm("Stop watching this resource? Nothing changes on the platform.") &&
            act("delete", async () => {
              await del(`/resources/${id}`);
              router.replace(`/projects/${resource.project_id}`);
            })
          }
        >
          Remove
        </button>
      </div>
      {error && <p className="error">{error}</p>}
      {resource.provider === "render" && resource.kind === "postgres" && resource.connection_id && (
        <MigrationPanel resourceId={resource.id} />
      )}
      <h2>Event log</h2>
      <ul className="log panel">
        {events.map((e) => (
          <li key={e.id}>
            <div>{eventSummary(e.type, e.payload)}</div>
            <div className="muted">
              {dateTime(e.created_at)} · {e.actor}
              {typeof e.payload.undo === "string" && ` · undo: ${e.payload.undo}`}
            </div>
          </li>
        ))}
        {events.length === 0 && <li className="muted">No events yet.</li>}
      </ul>
    </>
  );
}
