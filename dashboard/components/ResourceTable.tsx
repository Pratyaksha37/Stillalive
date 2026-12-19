import Link from "next/link";
import type { Resource } from "@/lib/api";
import { relative, riskSentence, urgency } from "@/lib/format";

export function StateBadge({ state }: { state: string }) {
  return <span className={`badge state-${state}`}>{state}</span>;
}

export default function ResourceTable({ resources }: { resources: Resource[] }) {
  if (resources.length === 0) {
    return <p className="muted">No resources yet.</p>;
  }
  const names = Object.fromEntries(resources.map((r) => [r.id, r.name]));
  return (
    <table>
      <thead>
        <tr>
          <th>Resource</th>
          <th>State</th>
          <th>Next risk</th>
          <th>Last action</th>
        </tr>
      </thead>
      <tbody>
        {resources.map((r) => {
          const st = r.state;
          const level = urgency(st?.next_risk ?? null, st?.next_risk_at ?? null);
          return (
            <tr key={r.id}>
              <td>
                <Link href={`/resources/${r.id}`}>{r.name}</Link>
                <div className="muted">
                  {r.provider} · {r.kind.replace(/_/g, " ")}
                  {r.depends_on.length > 0 &&
                    ` · needs ${r.depends_on.map((d) => names[d] ?? d).join(", ")}`}
                  {r.actions_paused && " · paused"}
                </div>
              </td>
              <td>
                <StateBadge state={st?.state ?? "unknown"} />
              </td>
              <td className={`risk-${level}`}>
                {riskSentence(r.name, st?.next_risk ?? null, st?.next_risk_at ?? null)}
                {st?.next_risk_at && st.next_risk !== "sleep" && (
                  <div className="muted">{new Date(st.next_risk_at).toUTCString()}</div>
                )}
              </td>
              <td>
                {r.last_action ? (
                  <>
                    <div>{r.last_action.summary}</div>
                    <div className="muted">{relative(r.last_action.at)}</div>
                  </>
                ) : (
                  <span className="muted">none yet</span>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
