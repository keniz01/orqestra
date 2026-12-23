import type { WorkflowTimeline } from "./useWorkflowTimeline";

type PlanTimelineProps = {
  timeline: WorkflowTimeline | null;
  reportState: string;
};

function statusClass(status: string): string {
  if (status === "completed") {
    return "timeline-complete";
  }
  if (status === "failed") {
    return "timeline-failed";
  }
  if (status === "running") {
    return "timeline-current";
  }
  return "timeline-pending";
}

export default function PlanTimeline({
  timeline,
  reportState,
}: PlanTimelineProps) {
  if (timeline) {
    return (
      <div className="timeline" aria-label="Workflow timeline">
        <h3>Workflow trace</h3>
        <p className="timeline-meta">
          Task {timeline.task_status} · updated{" "}
          {new Date(timeline.updated_at).toLocaleString()}
        </p>
        <ol>
          {timeline.steps.map((step) => (
            <li key={step.step_id} className={statusClass(step.status)}>
              <strong>{step.capability}</strong>
              <span>
                {step.step_id} · {step.status}
                {step.observed_at
                  ? ` · ${new Date(step.observed_at).toLocaleString()}`
                  : ""}
              </span>
            </li>
          ))}
        </ol>
      </div>
    );
  }
  return (
    <div className="timeline" aria-label="Workflow timeline">
      <h3>Workflow trace</h3>
      <ol>
        <li className="timeline-complete">
          <strong>Goal received</strong>
          <span>Natural-language intent captured.</span>
        </li>
        <li
          className={
            reportState === "completed" ? "timeline-complete" : "timeline-current"
          }
        >
          <strong>Governed read executed</strong>
          <span>Tenant policy and read-only controls applied.</span>
        </li>
        <li
          className={
            reportState === "completed" ? "timeline-complete" : "timeline-current"
          }
        >
          <strong>Evidence reviewed</strong>
          <span>Confidence and provenance attached to the result.</span>
        </li>
      </ol>
    </div>
  );
}
