import { useEffect, useState } from "react";
import { apiBase, csrfToken } from "./api";

type Approval = {
  approval_id: string;
  task_id: string;
  capability: string;
  requester_id: string;
  reason: string;
  status: string;
  approver_id: string | null;
  expires_at: string;
  created_at: string;
  decided_at: string | null;
  version: number;
};

type ApprovalList = { approvals?: Approval[] };

export default function Approvals() {
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [error, setError] = useState("");
  const [deciding, setDeciding] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let active = true;
    fetch(`${apiBase}/api/approvals?limit=10`, { credentials: "include" })
      .then(async (response) => {
        if (!response.ok) {
          return null;
        }
        return (await response.json()) as ApprovalList;
      })
      .then((payload) => {
        if (active && payload?.approvals) {
          setApprovals(payload.approvals);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [reload]);

  async function decide(approval: Approval, decision: "approve" | "reject") {
    setError("");
    setDeciding(approval.approval_id);
    try {
      const response = await fetch(
        `${apiBase}/api/approvals/${encodeURIComponent(approval.approval_id)}/decide`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRF-Token": csrfToken(),
          },
          credentials: "include",
          body: JSON.stringify({ decision, version: approval.version }),
        },
      );
      if (!response.ok) {
        if (response.status === 409) {
          setReload((current) => current + 1);
        }
        const payload = (await response.json()) as { error?: string };
        throw new Error(payload.error ?? "Approval decision failed.");
      }
      setApprovals((current) =>
        current.filter((item) => item.approval_id !== approval.approval_id),
      );
    } catch (caught) {
      setError(
        caught instanceof Error ? caught.message : "Approval decision failed.",
      );
    } finally {
      setDeciding(null);
    }
  }

  if (approvals.length === 0 && !error) {
    return null;
  }

  return (
    <section className="card approvals" aria-labelledby="approvals-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Approval inbox</p>
          <h2 id="approvals-heading">Pending decisions</h2>
        </div>
        <span className="history-count">{approvals.length}</span>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <ul>
        {approvals.map((approval) => (
          <li key={approval.approval_id}>
            <div className="approval-item">
              <div>
                <strong>{approval.reason}</strong>
                <small>
                  {approval.capability} · task {approval.task_id} · requested by{" "}
                  {approval.requester_id}
                </small>
                <small>
                  Expires {new Date(approval.expires_at).toLocaleString()}
                </small>
              </div>
              <div className="approval-actions">
                <button
                  type="button"
                  onClick={() => decide(approval, "approve")}
                  disabled={deciding === approval.approval_id}
                >
                  Approve
                </button>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => decide(approval, "reject")}
                  disabled={deciding === approval.approval_id}
                >
                  Reject
                </button>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
