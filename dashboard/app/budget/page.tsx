"use client";

import { useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { api } from "@/lib/api";

interface WindowPlan {
  window_id: string;
  project_name: string;
  label: string;
  kind: string;
  hours: number;
  accepted: boolean;
  reason: string;
}

interface Pool {
  pool: string;
  provider: string;
  allowance_hours: number;
  cap_hours: number;
  used_hours: number;
  background_forecast_hours: number;
  planned_window_hours: number;
  projected_hours: number;
  resources: string[];
  windows: WindowPlan[];
}

export default function BudgetPage() {
  return (
    <Shell>
      <Budget />
    </Shell>
  );
}

function Bar({ pool }: { pool: Pool }) {
  const pct = (v: number) => `${Math.min(100, (v / pool.allowance_hours) * 100)}%`;
  return (
    <div style={{ position: "relative", height: 14, background: "var(--line)", borderRadius: 7, overflow: "hidden" }}>
      <div style={{ position: "absolute", inset: 0, width: pct(pool.projected_hours), background: "var(--warn)", opacity: 0.35 }} />
      <div style={{ position: "absolute", inset: 0, width: pct(pool.used_hours), background: "var(--accent)" }} />
      <div style={{ position: "absolute", top: 0, bottom: 0, left: pct(pool.cap_hours), width: 2, background: "var(--danger)" }} />
    </div>
  );
}

function Budget() {
  const [pools, setPools] = useState<Pool[] | null>(null);
  useEffect(() => {
    api<Pool[]>("/budget").then(setPools);
  }, []);

  if (!pools) return <p className="muted">Loading…</p>;
  return (
    <>
      <h1>Free-hours budget</h1>
      <p className="muted">
        Hours used this month by sleeping services, the forecast to month end, and which warm windows fit. 10% of
        each allowance is held back for visitors we cannot see.
      </p>
      {pools.length === 0 && <p className="muted">No services with a monthly hours allowance yet.</p>}
      {pools.map((p) => (
        <section key={p.pool} className="panel" style={{ marginTop: 16 }}>
          <div className="row">
            <h2 style={{ margin: 0, marginRight: "auto" }}>
              {p.provider} <span className="muted">· {p.resources.length} services</span>
            </h2>
            <span>
              {p.used_hours.toFixed(1)} h used · {p.projected_hours.toFixed(0)} h projected of {p.allowance_hours} h
            </span>
          </div>
          <div style={{ margin: "12px 0" }}>
            <Bar pool={p} />
          </div>
          <p className="muted">
            Visits and wakes forecast {p.background_forecast_hours.toFixed(0)} h more; accepted windows plan{" "}
            {p.planned_window_hours.toFixed(0)} h. Cap: {p.cap_hours.toFixed(0)} h.
          </p>
          <table>
            <thead>
              <tr>
                <th>Window</th>
                <th>Project</th>
                <th>Hours left this month</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {p.windows.map((w) => (
                <tr key={w.window_id}>
                  <td>{w.label}</td>
                  <td>{w.project_name}</td>
                  <td>{w.hours.toFixed(1)}</td>
                  <td className={w.accepted ? "" : "risk-warn"}>{w.accepted ? "runs" : `dropped: ${w.reason}`}</td>
                </tr>
              ))}
              {p.windows.length === 0 && (
                <tr>
                  <td colSpan={4} className="muted">
                    No warm windows.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </section>
      ))}
    </>
  );
}
