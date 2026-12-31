import { FormEvent, useEffect, useState } from "react";
import { apiBase, csrfToken } from "./api";

type WorkflowSchedule = {
  schedule_id: string;
  goal: string | null;
  cron: string;
  time_zone: string;
  enabled: boolean;
  version: number;
};

type ScheduleList = { schedules?: WorkflowSchedule[] };
type ErrorPayload = { error?: string };

async function responsePayload(response: Response): Promise<ErrorPayload> {
  try {
    const payload = (await response.json()) as unknown;
    if (typeof payload === "object" && payload !== null) {
      const error = (payload as { error?: unknown }).error;
      return typeof error === "string" ? { error } : {};
    }
  } catch {
    // Use the stable fallback below for non-JSON proxy or server responses.
  }
  return {};
}

export default function Schedules() {
  const [schedules, setSchedules] = useState<WorkflowSchedule[]>([]);
  const [goal, setGoal] = useState("");
  const [cron, setCron] = useState("0 9 * * 1-5");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  async function loadSchedules() {
    try {
      const response = await fetch(`${apiBase}/api/schedules?limit=20`, {
        credentials: "include",
      });
      if (!response.ok) {
        setError("Saved workflows could not be loaded.");
        return;
      }
      const payload = (await response.json()) as unknown;
      if (
        typeof payload === "object" &&
        payload !== null &&
        Array.isArray((payload as ScheduleList).schedules)
      ) {
        setSchedules((payload as ScheduleList).schedules ?? []);
      } else {
        setError("Saved workflows could not be loaded.");
      }
    } catch {
      setError("Saved workflows could not be loaded.");
    }
  }

  useEffect(() => {
    void loadSchedules();
  }, []);

  async function saveWorkflow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setSaving(true);
    try {
      const response = await fetch(`${apiBase}/api/schedules`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
          "X-CSRF-Token": csrfToken(),
        },
        credentials: "include",
        body: JSON.stringify({
          kind: "governed_read",
          goal,
          cron,
          time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
        }),
      });
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(payload.error ?? "Saved workflow could not be created.");
      }
      setGoal("");
      await loadSchedules();
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "Saved workflow could not be created.",
      );
    } finally {
      setSaving(false);
    }
  }

  async function toggleSchedule(schedule: WorkflowSchedule) {
    setError("");
    const action = schedule.enabled ? "pause" : "resume";
    try {
      const response = await fetch(
        `${apiBase}/api/schedules/${encodeURIComponent(schedule.schedule_id)}/${action}`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRF-Token": csrfToken(),
          },
          credentials: "include",
          body: JSON.stringify({ version: schedule.version }),
        },
      );
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(payload.error ?? "Saved workflow could not be updated.");
      }
      await loadSchedules();
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "Saved workflow could not be updated.",
      );
    }
  }

  async function deleteSchedule(schedule: WorkflowSchedule) {
    setError("");
    try {
      const response = await fetch(
        `${apiBase}/api/schedules/${encodeURIComponent(schedule.schedule_id)}`,
        {
          method: "DELETE",
          headers: {
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRF-Token": csrfToken(),
          },
          credentials: "include",
        },
      );
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(payload.error ?? "Saved workflow could not be deleted.");
      }
      await loadSchedules();
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "Saved workflow could not be deleted.",
      );
    }
  }

  return (
    <section className="card schedules" aria-labelledby="schedules-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Saved workflows</p>
          <h2 id="schedules-heading">Run a governed goal on a schedule</h2>
        </div>
        <span className="history-count">{schedules.length}</span>
      </div>
      <p className="section-intro">
        Saved workflows retain the goal, not credentials or caller-supplied SQL.
      </p>
      <form onSubmit={saveWorkflow} className="schedule-form">
        <label htmlFor="saved-goal">Goal to save</label>
        <input
          id="saved-goal"
          value={goal}
          onChange={(event) => setGoal(event.target.value)}
          placeholder="Find records, relationships, or changes in your data"
          required
        />
        <label htmlFor="saved-cron">Cron schedule</label>
        <input
          id="saved-cron"
          value={cron}
          onChange={(event) => setCron(event.target.value)}
          aria-describedby="saved-cron-help"
          required
        />
        <p className="field-help" id="saved-cron-help">
          Five fields, for example <code>0 9 * * 1-5</code> for weekdays at 09:00.
        </p>
        <button type="submit" disabled={saving || !goal.trim()}>
          {saving ? "Saving…" : "Save workflow"}
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {schedules.length > 0 && (
        <ul className="schedule-list">
          {schedules.map((schedule) => (
            <li key={schedule.schedule_id} className="schedule-item">
              <div>
                <strong>{schedule.goal ?? "Operational workflow"}</strong>
                <small>
                  {schedule.cron} · {schedule.time_zone} ·{" "}
                  {schedule.enabled ? "enabled" : "paused"}
                </small>
              </div>
              <div className="schedule-actions">
                <button type="button" onClick={() => void toggleSchedule(schedule)}>
                  {schedule.enabled ? "Pause" : "Resume"}
                </button>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => void deleteSchedule(schedule)}
                >
                  Delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
