import { useEffect, useState } from "react";
import { apiBase } from "./api";

type ApprovalAuditEvent = {
  event_id: string;
  event_type: string;
  decision: string;
  reason: string;
  capability: string | null;
  task_id: string | null;
  approval_id: string | null;
  occurred_at: string;
  payload: Record<string, unknown>;
};

const approvalEventTypes = new Set([
  "approval.created",
  "approval.decided",
  "approval.expired",
  "workflow.awaiting_approval",
]);

function isApprovalEvent(event: ApprovalAuditEvent): boolean {
  return approvalEventTypes.has(event.event_type);
}

export default function ApprovalsAudit() {
  const [events, setEvents] = useState<ApprovalAuditEvent[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    fetch(`${apiBase}/api/audit?limit=500`, { credentials: "include" })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error("Approval history is unavailable.");
        }
        return (await response.json()) as { events?: ApprovalAuditEvent[] };
      })
      .then((payload) => {
        if (active && payload.events) {
          setEvents(payload.events.filter(isApprovalEvent));
        }
      })
      .catch((caught) => {
        if (active) {
          setError(
            caught instanceof Error
              ? caught.message
              : "Approval history is unavailable.",
          );
        }
      });
    return () => {
      active = false;
    };
  }, []);

  function exportHistory() {
    const blob = new Blob([JSON.stringify(events, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "orqestra-approval-history.json";
    anchor.click();
    URL.revokeObjectURL(url);
  }

  const decided = events.filter(
    (event) => event.event_type === "approval.decided",
  ).length;
  const expired = events.filter(
    (event) => event.event_type === "approval.expired",
  ).length;

  return (
    <section className="card approvals" aria-labelledby="approvals-audit-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Approval audit</p>
          <h2 id="approvals-audit-heading">Approval history</h2>
        </div>
        <button
          className="suggestion"
          type="button"
          onClick={exportHistory}
          disabled={events.length === 0}
        >
          Export history
        </button>
      </div>
      <p className="section-intro">
        Every approval event recorded in this tenant's immutable audit ledger:
        requests, decisions, and expirations.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {events.length > 0 && (
        <p className="muted">
          {decided} decided · {expired} expired · {events.length} recorded
          events
        </p>
      )}
      {events.length > 0 ? (
        <ul>
          {events.map((event) => (
            <li key={event.event_id} className="approval-item">
              <div>
                <strong>
                  {event.capability ?? event.event_type.replaceAll("_", " ")}
                </strong>
                <small>
                  {event.event_type} · {event.decision}
                  {event.approval_id ? ` · ${event.approval_id}` : ""}
                </small>
                <small>
                  {event.task_id ? `task ${event.task_id} · ` : ""}
                  {new Date(event.occurred_at).toLocaleString()}
                </small>
              </div>
              <p>{event.reason}</p>
            </li>
          ))}
        </ul>
      ) : (
        !error && <p className="muted">No approval events recorded yet.</p>
      )}
    </section>
  );
}
