"use client";

import Link from "next/link";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import ResourceTable from "@/components/ResourceTable";
import Shell from "@/components/Shell";
import { ApiError, api, post, type Project } from "@/lib/api";
import { urgency } from "@/lib/format";

export default function Home() {
  return (
    <Shell>
      <Overview />
    </Shell>
  );
}

function Overview() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Project[]>("/projects").then(setProjects).catch((e) => setError(String(e.message)));
  }, []);

  useEffect(load, [load]);

  async function create(e: FormEvent) {
    e.preventDefault();
    try {
      await post("/projects", { name });
      setName("");
      load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed");
    }
  }

  if (!projects) return <p className="muted">Loading…</p>;
  const resources = projects.flatMap((p) => p.resources);
  const atRisk = resources.filter(
    (r) => urgency(r.state?.next_risk ?? null, r.state?.next_risk_at ?? null) !== "ok",
  );
  const suspended = resources.filter((r) => r.state?.state === "suspended");

  return (
    <>
      <h1>Projects</h1>
      <p className="muted">Every resource, its state and its next risk with a date.</p>
      <div className="grid" style={{ margin: "16px 0" }}>
        <div className="panel">
          <div className="stat">{resources.length}</div>
          <div className="muted">resources watched</div>
        </div>
        <div className="panel">
          <div className={`stat ${atRisk.length ? "risk-warn" : ""}`}>{atRisk.length}</div>
          <div className="muted">at risk within 7 days</div>
        </div>
        <div className="panel">
          <div className={`stat ${suspended.length ? "risk-danger" : ""}`}>{suspended.length}</div>
          <div className="muted">suspended now</div>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {projects.map((p) => (
        <section key={p.id}>
          <h2>
            <Link href={`/projects/${p.id}`}>{p.name}</Link>
            {p.archived && <span className="muted"> · archived</span>}
          </h2>
          <ResourceTable resources={p.resources} />
        </section>
      ))}
      <form onSubmit={create} className="panel" style={{ marginTop: 28 }}>
        <label htmlFor="pname">New project</label>
        <div className="row">
          <input
            id="pname"
            style={{ flex: 1 }}
            placeholder="legal-rag"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
          <button className="primary">Add project</button>
        </div>
      </form>
    </>
  );
}
