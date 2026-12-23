import { useEffect, useState } from "react";
import { apiBase } from "./api";

type MemoryRecord = {
  memory_id: string;
  scope: string;
  classification: string;
  content: string;
  provenance: {
    source: string;
    source_id: string;
    recorded_by: string;
    reason: string;
  };
  created_at: string;
};

type MemoryResponse = { memories?: MemoryRecord[] };

export default function Memory() {
  const [memories, setMemories] = useState<MemoryRecord[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    fetch(`${apiBase}/api/memory?limit=20`, { credentials: "include" })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error("Organizational memory is unavailable.");
        }
        return (await response.json()) as MemoryResponse;
      })
      .then((payload) => {
        if (active) {
          setMemories(payload.memories ?? []);
        }
      })
      .catch((caught) => {
        if (active) {
          setError(
            caught instanceof Error
              ? caught.message
              : "Organizational memory is unavailable.",
          );
        }
      });
    return () => {
      active = false;
    };
  }, []);

  if (error) {
    return (
      <section className="card" aria-labelledby="memory-heading">
        <p className="eyebrow">Organizational memory</p>
        <h2 id="memory-heading">Tenant context</h2>
        <p className="muted">{error}</p>
      </section>
    );
  }

  return (
    <section className="card memory" aria-labelledby="memory-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Organizational memory</p>
          <h2 id="memory-heading">Tenant context</h2>
        </div>
        <span className="history-count">{memories.length}</span>
      </div>
      <p className="section-intro">
        Policy-filtered context available to governed workflows in this tenant.
      </p>
      {memories.length === 0 ? (
        <p className="muted">No active memory records are available.</p>
      ) : (
        <ul className="memory-list">
          {memories.map((memory) => (
            <li key={memory.memory_id} className="memory-item">
              <div className="memory-meta">
                <span className="memory-classification">
                  {memory.classification}
                </span>
                <span>{memory.scope} scope</span>
              </div>
              <p>{memory.content}</p>
              <small>
                {memory.provenance.source} · {memory.provenance.reason}
              </small>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
