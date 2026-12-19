"use client";

import { useEffect, useState } from "react";
import Shell from "@/components/Shell";
import { api, type EventItem } from "@/lib/api";
import { dateTime, eventSummary } from "@/lib/format";

export default function EventsPage() {
  return (
    <Shell>
      <Events />
    </Shell>
  );
}

function Events() {
  const [events, setEvents] = useState<EventItem[]>([]);
  const [audit, setAudit] = useState(false);

  useEffect(() => {
    api<EventItem[]>(audit ? "/audit" : "/events?limit=300").then(setEvents);
  }, [audit]);

  return (
    <>
      <div className="row">
        <h1 style={{ marginRight: "auto" }}>{audit ? "Credential audit log" : "Event log"}</h1>
        <button onClick={() => setAudit(!audit)}>{audit ? "Show events" : "Show credential use"}</button>
      </div>
      <p className="muted">
        {audit
          ? "Every time a stored credential was decrypted, and why."
          : "Observations, actions, alerts and approvals. Each action records why it ran and how to undo it."}
      </p>
      <table>
        <thead>
          <tr>
            <th>When</th>
            <th>Type</th>
            <th>Detail</th>
            <th>By</th>
          </tr>
        </thead>
        <tbody>
          {events.map((e) => (
            <tr key={e.id}>
              <td className="muted">{dateTime(e.created_at)}</td>
              <td>{e.type.replace(/_/g, " ")}</td>
              <td>
                {audit ? `${e.payload.provider} · ${e.payload.purpose}` : eventSummary(e.type, e.payload)}
              </td>
              <td className="muted">{e.actor}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
