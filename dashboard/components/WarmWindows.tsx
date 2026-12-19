"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, api, del, patch, post } from "@/lib/api";
import { dateTime } from "@/lib/format";

interface Window {
  id: string;
  kind: string;
  label: string;
  days: number[];
  start_local: string;
  end_local: string;
  starts_at: string | null;
  ends_at: string | null;
  enabled: boolean;
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export default function WarmWindows({ projectId }: { projectId: string }) {
  const [windows, setWindows] = useState<Window[]>([]);
  const [form, setForm] = useState({ label: "", start_local: "09:00", end_local: "18:00", days: [0, 1, 2, 3, 4] });
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Window[]>(`/projects/${projectId}/windows`).then(setWindows);
  }, [projectId]);
  useEffect(load, [load]);

  async function guarded(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed");
    }
  }

  function add(e: FormEvent) {
    e.preventDefault();
    guarded(() => post(`/projects/${projectId}/windows`, form));
  }

  return (
    <div className="panel" style={{ marginTop: 24 }}>
      <div className="row">
        <h2 style={{ margin: 0, marginRight: "auto" }}>Warm windows</h2>
        <button className="primary" onClick={() => guarded(() => post(`/projects/${projectId}/boost`))}>
          Applied today
        </button>
      </div>
      <p className="muted">
        Opt-in times when sleeping services are kept awake, planned against the monthly free hours. &quot;Applied
        today&quot; keeps the project warm 09:00–18:00 for the next 72 hours.
      </p>
      <table>
        <tbody>
          {windows.map((w) => (
            <tr key={w.id}>
              <td>
                {w.label || w.kind}
                {w.kind === "boost" && w.ends_at && <div className="muted">until {dateTime(w.ends_at)}</div>}
              </td>
              <td>
                {w.days.map((d) => DAYS[d]).join(", ")} · {w.start_local}–{w.end_local}
              </td>
              <td>
                <button
                  onClick={() =>
                    guarded(() =>
                      patch(`/windows/${w.id}`, {
                        days: w.days,
                        start_local: w.start_local,
                        end_local: w.end_local,
                        enabled: !w.enabled,
                      }),
                    )
                  }
                >
                  {w.enabled ? "Disable" : "Enable"}
                </button>{" "}
                <button onClick={() => guarded(() => del(`/windows/${w.id}`))}>Delete</button>
              </td>
            </tr>
          ))}
          {windows.length === 0 && (
            <tr>
              <td className="muted">No warm windows. Services wake on demand only.</td>
            </tr>
          )}
        </tbody>
      </table>
      <form onSubmit={add} className="row" style={{ marginTop: 12 }}>
        <input
          style={{ width: 160 }}
          placeholder="Interview week"
          value={form.label}
          onChange={(e) => setForm({ ...form, label: e.target.value })}
        />
        <input
          style={{ width: 90 }}
          type="time"
          value={form.start_local}
          onChange={(e) => setForm({ ...form, start_local: e.target.value })}
        />
        <input
          style={{ width: 90 }}
          type="time"
          value={form.end_local}
          onChange={(e) => setForm({ ...form, end_local: e.target.value })}
        />
        {DAYS.map((d, i) => (
          <label key={d} style={{ display: "inline", margin: 0, fontWeight: 400 }}>
            <input
              type="checkbox"
              style={{ width: "auto" }}
              checked={form.days.includes(i)}
              onChange={(e) =>
                setForm({
                  ...form,
                  days: e.target.checked ? [...form.days, i] : form.days.filter((x) => x !== i),
                })
              }
            />{" "}
            {d}
          </label>
        ))}
        <button>Add window</button>
      </form>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
