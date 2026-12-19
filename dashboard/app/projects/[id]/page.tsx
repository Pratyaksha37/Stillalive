"use client";

import { useParams, useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import DemoPanel from "@/components/DemoPanel";
import ResourceTable from "@/components/ResourceTable";
import WarmWindows from "@/components/WarmWindows";
import Shell from "@/components/Shell";
import {
  ApiError,
  api,
  type Connection,
  del,
  type Discovered,
  type Project,
  type Provider,
  patch,
  post,
} from "@/lib/api";

export default function ProjectPage() {
  return (
    <Shell>
      <ProjectView />
    </Shell>
  );
}

function ProjectView() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Project>(`/projects/${id}`).then(setProject).catch((e) => setError(e.message));
  }, [id]);
  useEffect(load, [load]);

  if (!project) return <p className="muted">{error ?? "Loading…"}</p>;

  async function toggleArchive() {
    if (project!.archived) {
      await patch(`/projects/${id}`, { archived: false });
    } else {
      if (!confirm("Archive this project? Databases are snapshotted and all automated actions stop.")) return;
      await post(`/projects/${id}/archive`);
    }
    load();
  }

  async function remove() {
    if (!confirm(`Delete project ${project!.name}? Resources on the platforms are not touched.`)) return;
    await del(`/projects/${id}`);
    router.replace("/");
  }

  return (
    <>
      <div className="row">
        <h1 style={{ marginRight: "auto" }}>{project.name}</h1>
        <button onClick={toggleArchive}>{project.archived ? "Unarchive" : "Archive"}</button>
        <button onClick={remove}>Delete</button>
      </div>
      {project.archived && <p className="muted">Archived: all automated actions are stopped.</p>}
      <ResourceTable resources={project.resources} />
      <AddResource project={project} onAdded={load} />
      <Dependencies project={project} onChanged={load} />
      <DemoPanel key={project.id} project={project} onSaved={load} />
      <WarmWindows projectId={project.id} />
      <ColdStarts projectId={project.id} />
      {project.smart_link_slug && <BadgeSnippet slug={project.smart_link_slug} />}
      {error && <p className="error">{error}</p>}
    </>
  );
}

function AddResource({ project, onAdded }: { project: Project; onAdded: () => void }) {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [discovered, setDiscovered] = useState<Discovered[] | null>(null);
  const [form, setForm] = useState({
    provider: "render",
    kind: "web_service",
    name: "",
    connection_id: "",
    external_id: "",
    url: "",
  });
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<Provider[]>("/providers").then(setProviders);
    api<Connection[]>("/connections").then(setConnections);
  }, []);

  const kinds = providers.find((p) => p.provider === form.provider)?.kinds ?? [];
  const matching = connections.filter((c) => c.provider === form.provider);

  async function discover() {
    if (!form.connection_id) return;
    setError(null);
    try {
      setDiscovered(await api<Discovered[]>(`/connections/${form.connection_id}/discover`));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Discovery failed");
    }
  }

  async function submit(e: FormEvent, preset?: Discovered) {
    e.preventDefault();
    setError(null);
    const body = preset
      ? {
          provider: form.provider,
          kind: preset.kind,
          name: preset.name,
          connection_id: form.connection_id,
          external_id: preset.external_id,
          url: preset.url,
        }
      : {
          ...form,
          connection_id: form.connection_id || null,
          external_id: form.external_id || null,
          url: form.url || null,
        };
    try {
      await post(`/projects/${project.id}/resources`, body);
      setForm({ ...form, name: "", external_id: "", url: "" });
      setDiscovered(null);
      onAdded();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    }
  }

  return (
    <form className="panel" style={{ marginTop: 24 }} onSubmit={(e) => submit(e)}>
      <h2 style={{ marginTop: 0 }}>Add a resource</h2>
      <div className="grid">
        <div>
          <label>Provider</label>
          <select
            value={form.provider}
            onChange={(e) => {
              const p = providers.find((x) => x.provider === e.target.value);
              setForm({ ...form, provider: e.target.value, kind: p?.kinds[0] ?? "", connection_id: "" });
              setDiscovered(null);
            }}
          >
            {providers.map((p) => (
              <option key={p.provider}>{p.provider}</option>
            ))}
          </select>
        </div>
        <div>
          <label>Kind</label>
          <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
            {kinds.map((k) => (
              <option key={k}>{k}</option>
            ))}
          </select>
        </div>
        <div>
          <label>Connection</label>
          <select
            value={form.connection_id}
            onChange={(e) => setForm({ ...form, connection_id: e.target.value })}
          >
            <option value="">None (URL only)</option>
            {matching.map((c) => (
              <option key={c.id} value={c.id}>
                {c.label}
              </option>
            ))}
          </select>
        </div>
      </div>
      {form.connection_id && (
        <p>
          <button type="button" onClick={discover}>
            Discover resources in this account
          </button>
        </p>
      )}
      {discovered && (
        <ul className="log">
          {discovered.map((d) => (
            <li key={d.external_id} className="row">
              <span style={{ marginRight: "auto" }}>
                {d.name} <span className="muted">({d.kind})</span>
              </span>
              {d.already_added ? (
                <span className="muted">added</span>
              ) : (
                <button type="button" onClick={(e) => submit(e, d)}>
                  Add
                </button>
              )}
            </li>
          ))}
          {discovered.length === 0 && <li className="muted">Nothing found.</li>}
        </ul>
      )}
      <div className="grid">
        <div>
          <label>Name</label>
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
        </div>
        <div>
          <label>Platform ID</label>
          <input
            value={form.external_id}
            placeholder="srv-…, dpg-…, project ref"
            onChange={(e) => setForm({ ...form, external_id: e.target.value })}
          />
        </div>
        <div>
          <label>URL</label>
          <input
            value={form.url}
            placeholder="https://…"
            onChange={(e) => setForm({ ...form, url: e.target.value })}
          />
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      <p>
        <button className="primary">Add resource</button>
      </p>
    </form>
  );
}

function Dependencies({ project, onChanged }: { project: Project; onChanged: () => void }) {
  const [error, setError] = useState<string | null>(null);
  if (project.resources.length < 2) return null;

  async function toggle(resourceId: string, dep: string, on: boolean) {
    const r = project.resources.find((x) => x.id === resourceId)!;
    const next = on ? [...r.depends_on, dep] : r.depends_on.filter((d) => d !== dep);
    try {
      setError(null);
      await patch(`/resources/${resourceId}`, { depends_on: next });
      onChanged();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed");
    }
  }

  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <h2 style={{ marginTop: 0 }}>Dependencies</h2>
      <p className="muted">Tick what each resource needs. Wake-ups follow this order.</p>
      <table>
        <thead>
          <tr>
            <th>Resource</th>
            {project.resources.map((r) => (
              <th key={r.id}>needs {r.name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {project.resources.map((r) => (
            <tr key={r.id}>
              <td>{r.name}</td>
              {project.resources.map((d) => (
                <td key={d.id}>
                  {d.id !== r.id && (
                    <input
                      type="checkbox"
                      style={{ width: "auto" }}
                      checked={r.depends_on.includes(d.id)}
                      onChange={(e) => toggle(r.id, d.id, e.target.checked)}
                    />
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {error && <p className="error">{error}</p>}
    </div>
  );
}

interface ColdStart {
  resource: string;
  deploy_id: string;
  commit: string;
  first_seen: string;
  wakes: number;
  median_seconds: number;
  regression: boolean;
}

function ColdStarts({ projectId }: { projectId: string }) {
  const [rows, setRows] = useState<ColdStart[]>([]);
  useEffect(() => {
    api<ColdStart[]>(`/projects/${projectId}/cold-starts`).then(setRows);
  }, [projectId]);
  if (rows.length === 0) return null;
  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <h2 style={{ marginTop: 0 }}>Cold-start time per deploy</h2>
      <table>
        <thead>
          <tr>
            <th>Service</th>
            <th>Deploy</th>
            <th>Wakes</th>
            <th>Median</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.resource}-${r.deploy_id}`}>
              <td>{r.resource}</td>
              <td className="muted">
                {r.commit || r.deploy_id} · {new Date(r.first_seen).toLocaleDateString()}
              </td>
              <td>{r.wakes}</td>
              <td className={r.regression ? "risk-danger" : ""}>
                {r.median_seconds}s{r.regression && " · slower than the previous deploy"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BadgeSnippet({ slug }: { slug: string }) {
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const markdown = `[![demo status](${origin}/badge/${slug}.svg)](${origin}/p/${slug})`;
  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <h2 style={{ marginTop: 0 }}>README badge</h2>
      <p>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={`/badge/${slug}.svg`} alt="demo status" />
      </p>
      <input readOnly value={markdown} onFocus={(e) => e.target.select()} />
    </div>
  );
}
