"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { ApiError, api, type Connection, del, post } from "@/lib/api";
import { relative } from "@/lib/format";

// Which credential fields each provider needs. Tokens are encrypted before storage and never shown again.
const FIELDS: Record<string, { key: string; label: string; optional?: boolean }[]> = {
  render: [{ key: "api_key", label: "API key" }],
  supabase: [{ key: "access_token", label: "Personal access token" }],
  qdrant: [
    { key: "api_key", label: "Cluster API key" },
    { key: "management_key", label: "Cloud management key", optional: true },
    { key: "account_id", label: "Cloud account ID", optional: true },
  ],
  railway: [{ key: "token", label: "API token" }],
  mongodb_atlas: [
    { key: "public_key", label: "Public API key" },
    { key: "private_key", label: "Private API key" },
    { key: "group_id", label: "Project (group) ID" },
    { key: "connection_string", label: "Read-only connection string", optional: true },
  ],
  neon: [{ key: "api_key", label: "API key" }],
};

export default function ConnectionsPage() {
  return (
    <Shell>
      <Connections />
    </Shell>
  );
}

function Connections() {
  const [items, setItems] = useState<Connection[]>([]);
  const [provider, setProvider] = useState("render");
  const [label, setLabel] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<Connection[]>("/connections").then(setItems);
  }, []);
  useEffect(load, [load]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const credential = Object.fromEntries(Object.entries(values).filter(([, v]) => v.trim()));
    try {
      await post("/connections", { provider, label, credential });
      setValues({});
      setLabel("");
      load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>Connections</h1>
      <p className="muted">
        Provider tokens are encrypted with a per-credential key and used only by the worker. Use the
        narrowest scope the provider offers.
      </p>
      <table>
        <thead>
          <tr>
            <th>Provider</th>
            <th>Label</th>
            <th>Status</th>
            <th>Added</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {items.map((c) => (
            <tr key={c.id}>
              <td>{c.provider}</td>
              <td>{c.label}</td>
              <td className={c.status === "ok" ? "" : "risk-danger"}>
                {c.status === "ok" ? "working" : `${c.status}: reconnect below`}
              </td>
              <td className="muted">{relative(c.created_at)}</td>
              <td>
                <button
                  onClick={async () => {
                    if (confirm(`Delete the ${c.provider} connection? Its resources stop being protected.`)) {
                      await del(`/connections/${c.id}`);
                      load();
                    }
                  }}
                >
                  Delete
                </button>
              </td>
            </tr>
          ))}
          {items.length === 0 && (
            <tr>
              <td colSpan={5} className="muted">
                No connections yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <form className="panel" style={{ marginTop: 24 }} onSubmit={submit}>
        <h2 style={{ marginTop: 0 }}>Connect a provider</h2>
        <div className="grid">
          <div>
            <label>Provider</label>
            <select
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value);
                setValues({});
              }}
            >
              {Object.keys(FIELDS).map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </div>
          <div>
            <label>Label</label>
            <input value={label} placeholder="personal" onChange={(e) => setLabel(e.target.value)} />
          </div>
        </div>
        <div className="grid">
          {FIELDS[provider].map((f) => (
            <div key={f.key}>
              <label>
                {f.label}
                {f.optional && <span className="muted"> (optional)</span>}
              </label>
              <input
                type="password"
                autoComplete="off"
                value={values[f.key] ?? ""}
                required={!f.optional}
                onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
              />
            </div>
          ))}
        </div>
        {error && <p className="error">{error}</p>}
        <p>
          <button className="primary" disabled={busy}>
            {busy ? "Verifying…" : "Verify and save"}
          </button>
        </p>
      </form>
    </>
  );
}
