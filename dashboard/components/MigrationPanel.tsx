"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api, patch, post } from "@/lib/api";
import { dateTime } from "@/lib/format";

interface Migration {
  id: string;
  state: string;
  target_external_id: string | null;
  switch_target: { provider?: string; service_id?: string; env_key?: string };
  backup_sha256: string | null;
  log: { at: string; message: string }[];
  detail: string | null;
  can_undo: boolean;
  created_at: string;
}

const FINAL = new Set(["completed", "rolled_back", "refused", "failed"]);

export default function MigrationPanel({ resourceId }: { resourceId: string }) {
  const [items, setItems] = useState<Migration[]>([]);
  const [target, setTarget] = useState({ service_id: "", env_key: "DATABASE_URL" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<Migration[]>(`/resources/${resourceId}/migrations`).then(setItems);
  }, [resourceId]);
  useEffect(load, [load]);

  const current = items.find((m) => !FINAL.has(m.state)) ?? items[0];
  useEffect(() => {
    if (current && !FINAL.has(current.state) && !current.state.startsWith("awaiting")) {
      const t = setTimeout(load, 4000);
      return () => clearTimeout(t);
    }
  }, [current, load]);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed");
    } finally {
      setBusy(false);
    }
  }

  const switchTarget = target.service_id
    ? { provider: "render", service_id: target.service_id, env_key: target.env_key }
    : {};

  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <h2 style={{ marginTop: 0 }}>Migrate before expiry</h2>
      <p className="muted">
        Backs up this database, creates a new free one, restores and verifies every table by row count and
        checksum. You approve twice: before anything is created, and before your app is switched. The original is
        never modified.
      </p>
      {(!current || FINAL.has(current.state)) && (
        <>
          <div className="grid">
            <div>
              <label>Render service that uses this database (optional)</label>
              <input
                placeholder="srv-…"
                value={target.service_id}
                onChange={(e) => setTarget({ ...target, service_id: e.target.value })}
              />
            </div>
            <div>
              <label>Environment variable</label>
              <input value={target.env_key} onChange={(e) => setTarget({ ...target, env_key: e.target.value })} />
            </div>
          </div>
          <p>
            <button
              className="primary"
              disabled={busy}
              onClick={() => run(() => post(`/resources/${resourceId}/migrations`, { switch_target: switchTarget }))}
            >
              Check and plan migration
            </button>
          </p>
        </>
      )}
      {current && (
        <>
          <p>
            <strong>{current.state.replace(/_/g, " ")}</strong>
            {current.detail && <span className="muted"> · {current.detail}</span>}
          </p>
          <div className="row">
            {current.state === "awaiting_create_approval" && (
              <button className="primary" disabled={busy} onClick={() => run(() => post(`/migrations/${current.id}/approve`))}>
                Approve backup and new database
              </button>
            )}
            {current.state === "awaiting_switch_approval" && (
              <>
                {!current.switch_target.service_id && (
                  <button
                    disabled={busy || !target.service_id}
                    onClick={() => run(() => patch(`/migrations/${current.id}`, { switch_target: switchTarget }))}
                  >
                    Save service to switch
                  </button>
                )}
                <button className="primary" disabled={busy} onClick={() => run(() => post(`/migrations/${current.id}/approve`))}>
                  Approve switch
                </button>
              </>
            )}
            {!FINAL.has(current.state) && current.state !== "switching" && (
              <button disabled={busy} onClick={() => run(() => post(`/migrations/${current.id}/cancel`))}>
                Cancel
              </button>
            )}
            {current.can_undo && (
              <button disabled={busy} onClick={() => run(() => post(`/migrations/${current.id}/undo`))}>
                Undo switch
              </button>
            )}
          </div>
          {current.state === "awaiting_switch_approval" && !current.switch_target.service_id && (
            <div className="grid" style={{ marginTop: 8 }}>
              <input
                placeholder="srv-… (leave empty to switch manually)"
                value={target.service_id}
                onChange={(e) => setTarget({ ...target, service_id: e.target.value })}
              />
              <input value={target.env_key} onChange={(e) => setTarget({ ...target, env_key: e.target.value })} />
            </div>
          )}
          <ul className="log" style={{ marginTop: 12 }}>
            {current.log
              .slice()
              .reverse()
              .map((entry, i) => (
                <li key={i}>
                  {entry.message} <span className="muted">· {dateTime(entry.at)}</span>
                </li>
              ))}
          </ul>
        </>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}
