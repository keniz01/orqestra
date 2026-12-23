import { FormEvent, useEffect, useState } from "react";
import Approvals from "./Approvals";
import ApprovalsAudit from "./ApprovalsAudit";
import EvidencePanel, {
  EvidenceItem,
  PlanProvenance,
} from "./EvidencePanel";
import Memory from "./Memory";
import PlanTimeline from "./PlanTimeline";
import Schedules from "./Schedules";
import SqlWorkspace from "./SqlWorkspace";
import { apiBase, csrfToken } from "./api";
import { useWorkflowTimeline } from "./useWorkflowTimeline";

type WorkflowReport = {
  goal: string;
  state: string;
  values: Record<string, unknown>;
  citations: string[];
  query_hashes: string[];
  confidence: number | null;
  trace_id: string;
  critique: {
    state: string;
    reason: string;
    confidence: number | null;
  } | null;
  evidence?: EvidenceItem[];
  plan_provenance?: PlanProvenance | null;
};

type ExportFormat = "json" | "csv" | "markdown";
type WorkspaceMode = "goal" | "sql";

type WorkflowResponse = {
  trace_id: string;
  report: WorkflowReport;
};

type AuditEvent = {
  event_id: string;
  event_type: string;
  decision: string;
  reason: string;
  capability: string | null;
  occurred_at: string;
};

const suggestedGoals = [
  "Compare monthly revenue for the last six months",
  "Which customer segments changed the most this quarter?",
  "Show the strongest drivers of the latest revenue change",
];

export default function App() {
  const [goal, setGoal] = useState("");
  const [report, setReport] = useState<WorkflowReport | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [history, setHistory] = useState<WorkflowReport[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEvent[]>([]);
  const [exportFormat, setExportFormat] = useState<ExportFormat>("json");
  const [mode, setMode] = useState<WorkspaceMode>("goal");
  const { timeline, error: timelineError } = useWorkflowTimeline(
    report?.trace_id ?? null,
  );

  useEffect(() => {
    let active = true;
    fetch(`${apiBase}/api/workflows?limit=5`, {
      credentials: "include",
    })
      .then(async (response) => {
        if (!response.ok) {
          return null;
        }
        return (await response.json()) as { reports?: WorkflowReport[] };
      })
      .then((payload) => {
        if (active && payload?.reports) {
          setHistory(payload.reports);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    fetch(`${apiBase}/api/audit?limit=10`, { credentials: "include" })
      .then(async (response) => {
        if (!response.ok) {
          return null;
        }
        return (await response.json()) as { events?: AuditEvent[] };
      })
      .then((payload) => {
        if (active && payload?.events) {
          setAuditEvents(payload.events);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  async function downloadAudit() {
    setError("");
    try {
      const response = await fetch(`${apiBase}/api/audit?limit=500`, {
        credentials: "include",
      });
      if (!response.ok) {
        throw new Error("Audit export failed.");
      }

      const payload = (await response.json()) as unknown;
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "orqestra-audit.json";
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Audit export failed.");
    }
  }

  function saveBlob(blob: Blob, filename: string) {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  async function downloadReport() {
    if (!report) {
      return;
    }
    setError("");
    try {
      if (exportFormat === "json") {
        saveBlob(
          new Blob([JSON.stringify(report, null, 2)], {
            type: "application/json",
          }),
          `${report.trace_id}.json`,
        );
        return;
      }
      const response = await fetch(
        `${apiBase}/api/workflows/${encodeURIComponent(report.trace_id)}/export?format=${exportFormat}`,
        { credentials: "include" },
      );
      if (!response.ok) {
        throw new Error("Report export failed.");
      }
      const disposition = response.headers.get("Content-Disposition") ?? "";
      const match = /filename="([^"]+)"/.exec(disposition);
      saveBlob(
        await response.blob(),
        match?.[1] ??
          `${report.trace_id}.${exportFormat === "markdown" ? "md" : exportFormat}`,
      );
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Report export failed.");
    }
  }

  async function submitGoal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setReport(null);
    setSubmitting(true);
    try {
      const response = await fetch(`${apiBase}/api/workflows`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
          "X-CSRF-Token": csrfToken(),
        },
        credentials: "include",
        body: JSON.stringify({ goal }),
      });
      const payload = (await response.json()) as
        | WorkflowResponse
        | { error?: string };
      if (!response.ok) {
        throw new Error("error" in payload ? payload.error : "Workflow failed.");
      }
      setReport((payload as WorkflowResponse).report);
      setHistory((current) => [
        (payload as WorkflowResponse).report,
        ...current.filter(
          (item) => item.trace_id !== (payload as WorkflowResponse).report.trace_id,
        ),
      ].slice(0, 5));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Workflow failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="shell">
      <header className="hero">
        <p className="eyebrow">Governed data workspace</p>
        <h1>Ask a question. Get an evidence-backed answer.</h1>
        <p className="lede">
          Orqestra plans and executes read-only workflows through tenant policy,
          budgets, masking, and audit controls.
        </p>
      </header>

      <div className="mode-switch" role="tablist" aria-label="Workspace mode">
        <button
          type="button"
          role="tab"
          aria-selected={mode === "goal"}
          className={mode === "goal" ? "suggestion mode-active" : "suggestion"}
          onClick={() => setMode("goal")}
        >
          Ask a question
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === "sql"}
          className={mode === "sql" ? "suggestion mode-active" : "suggestion"}
          onClick={() => setMode("sql")}
        >
          Expert SQL
        </button>
      </div>

      {mode === "goal" ? (
      <section className="card" aria-labelledby="goal-heading">
        <div className="section-heading">
          <div>
            <p className="eyebrow">Goal workspace</p>
            <h2 id="goal-heading">What do you want to understand?</h2>
          </div>
          <span className="workspace-badge">Read-only</span>
        </div>
        <p className="section-intro">
          Describe the outcome in plain language. The governed workflow chooses
          the available read capabilities for you.
        </p>
        <div className="suggestions" aria-label="Suggested goals">
          {suggestedGoals.map((suggestion) => (
            <button
              className="suggestion"
              key={suggestion}
              type="button"
              onClick={() => setGoal(suggestion)}
            >
              {suggestion}
            </button>
          ))}
        </div>
        <form onSubmit={submitGoal}>
          <label htmlFor="goal">Your goal</label>
          <textarea
            id="goal"
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            placeholder="Compare monthly revenue for the last six months"
            aria-describedby="goal-help"
            required
            rows={4}
          />
          <p className="field-help" id="goal-help">
            No SQL, credentials, or connector details are sent from the
            browser.
          </p>
          <button type="submit" disabled={submitting || !goal.trim()}>
            {submitting ? "Running governed workflow…" : "Run workflow"}
          </button>
        </form>
        {submitting && (
          <p className="workflow-status" role="status">
            Planning and executing a tenant-scoped read workflow…
          </p>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </section>
      ) : (
        <SqlWorkspace />
      )}

      <Approvals />
      <ApprovalsAudit />
      <Schedules />
      <Memory />

      <section className="card" aria-labelledby="audit-heading">
        <div className="section-heading">
          <div>
            <p className="eyebrow">Audit</p>
            <h2 id="audit-heading">Tenant audit trail</h2>
          </div>
          <button className="suggestion" type="button" onClick={downloadAudit}>
            Export audit trail
          </button>
        </div>
        <p className="section-intro">
          Download this tenant's recorded governance events as JSON.
        </p>
      </section>

      {auditEvents.length > 0 && (
        <section className="card governance" aria-labelledby="governance-heading">
          <div className="section-heading">
            <div>
              <p className="eyebrow">Policy explanations</p>
              <h2 id="governance-heading">Recent governance decisions</h2>
            </div>
            <span className="history-count">{auditEvents.length}</span>
          </div>
          <ul className="governance-list">
            {auditEvents.map((event) => (
              <li key={event.event_id}>
                <div>
                  <strong>{event.event_type.replaceAll("_", " ")}</strong>
                  <small>
                    {event.capability ?? "workflow"} · {event.decision}
                  </small>
                </div>
                <p>{event.reason}</p>
              </li>
            ))}
          </ul>
        </section>
      )}

      {history.length > 0 && (
        <section className="card history" aria-labelledby="history-heading">
          <div className="section-heading">
            <div>
              <p className="eyebrow">Saved reports</p>
              <h2 id="history-heading">Recent governed work</h2>
            </div>
            <span className="history-count">{history.length}</span>
          </div>
          <ul>
            {history.map((item) => (
              <li key={item.trace_id}>
                <button
                  className="history-item"
                  type="button"
                  onClick={() => setReport(item)}
                >
                  <span>{item.goal}</span>
                  <small>
                    {item.state} · {item.trace_id}
                  </small>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {report && (
        <section className="card report" aria-labelledby="report-heading">
          <div className="report-heading">
            <div>
              <p className="eyebrow">Evidence-backed report</p>
              <h2 id="report-heading">{report.goal}</h2>
            </div>
            <span className={`status status-${report.state}`}>
              {report.state}
            </span>
          </div>
          <div className="report-actions">
            <label className="export-format" htmlFor="export-format">
              Format
            </label>
            <select
              id="export-format"
              value={exportFormat}
              onChange={(event) =>
                setExportFormat(event.target.value as ExportFormat)
              }
            >
              <option value="json">JSON</option>
              <option value="csv">CSV</option>
              <option value="markdown">Markdown</option>
            </select>
            <button
              type="button"
              className="secondary report-export"
              onClick={downloadReport}
            >
              Export report
            </button>
          </div>
          <dl className="metrics">
            {Object.entries(report.values).map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>
                  {typeof value === "string" ? value : JSON.stringify(value)}
                </dd>
              </div>
            ))}
            <div>
              <dt>Confidence</dt>
              <dd>
                {report.confidence === null
                  ? "Not available"
                  : `${Math.round(report.confidence * 100)}%`}
              </dd>
            </div>
          </dl>
          <h3>Evidence</h3>
          <div className="evidence-grid">
            <div>
              <h4>Sources and citations</h4>
              {report.citations.length > 0 ? (
                <ul>
                  {report.citations.map((citation) => (
                    <li key={citation}>{citation}</li>
                  ))}
                </ul>
              ) : (
                <p className="muted">No citations were returned.</p>
              )}
            </div>
            <div>
              <h4>Governed query hashes</h4>
              {report.query_hashes.length > 0 ? (
                <ul className="hash-list">
                  {report.query_hashes.map((queryHash) => (
                    <li key={queryHash}>{queryHash}</li>
                  ))}
                </ul>
              ) : (
                <p className="muted">No query hashes were returned.</p>
              )}
            </div>
          </div>
          <EvidencePanel
            evidence={report.evidence ?? []}
            planProvenance={report.plan_provenance ?? null}
          />
          <PlanTimeline timeline={timeline} reportState={report.state} />
          {timelineError && <p className="muted">{timelineError}</p>}
          {report.critique && (
            <div className="critique">
              <h3>Review outcome</h3>
              <p>
                <strong>{report.critique.state.replace("_", " ")}</strong>
                {report.critique.reason ? ` ${report.critique.reason}` : null}
              </p>
            </div>
          )}
          <p className="trace">Trace ID: {report.trace_id}</p>
        </section>
      )}
    </main>
  );
}
