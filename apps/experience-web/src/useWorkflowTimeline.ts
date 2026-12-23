import { useEffect, useState } from "react";
import { apiBase } from "./api";

export type TimelineStep = {
  step_id: string;
  capability: string;
  status: string;
  observed_at: string | null;
};

export type WorkflowTimeline = {
  trace_id: string;
  task_status: string;
  version: number;
  report_state: string | null;
  updated_at: string;
  steps: TimelineStep[];
};

const terminalTaskStates = new Set(["completed", "failed", "cancelled"]);
const pollIntervalMs = 4_000;

export function useWorkflowTimeline(traceId: string | null) {
  const [timeline, setTimeline] = useState<WorkflowTimeline | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    setTimeline(null);
    setError("");
    if (!traceId) {
      return;
    }
    const id = traceId;
    let active = true;
    let timer: number | undefined;

    async function load() {
      let keepPolling = true;
      try {
        const response = await fetch(
          `${apiBase}/api/workflows/${encodeURIComponent(id)}/timeline`,
          { credentials: "include" },
        );
        if (response.ok) {
          const payload = (await response.json()) as {
            timeline?: WorkflowTimeline;
          };
          if (active && payload.timeline) {
            setTimeline(payload.timeline);
            keepPolling = !terminalTaskStates.has(payload.timeline.task_status);
          }
        }
      } catch {
        if (active) {
          setError("Timeline is unavailable.");
        }
      }
      if (active && keepPolling) {
        timer = window.setTimeout(load, pollIntervalMs);
      }
    }

    void load();
    return () => {
      active = false;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, [traceId]);

  return { timeline, error };
}
