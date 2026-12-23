export type EvidenceItem = {
  source: string;
  reference: string;
  capability: string;
  observed_at: string;
  metadata: Record<string, unknown>;
  query_hash: string | null;
};

export type PlanProvenance = {
  provider: string;
  model: string;
  prompt_version: string;
  context_references: string[];
};

type EvidencePanelProps = {
  evidence: EvidenceItem[];
  planProvenance: PlanProvenance | null;
};

export default function EvidencePanel({
  evidence,
  planProvenance,
}: EvidencePanelProps) {
  return (
    <div className="evidence-panel">
      <h3>Evidence provenance</h3>
      {evidence.length > 0 ? (
        <ul className="evidence-list">
          {evidence.map((item, index) => (
            <li key={`${item.reference}-${index}`}>
              <div className="evidence-header">
                <strong>{item.source}</strong>
                <span className="workspace-badge">{item.capability}</span>
              </div>
              <p className="hash-list">{item.reference}</p>
              <dl className="evidence-meta">
                <div>
                  <dt>Observed</dt>
                  <dd>{item.observed_at}</dd>
                </div>
                {item.query_hash && (
                  <div>
                    <dt>Query hash</dt>
                    <dd className="hash-list">{item.query_hash}</dd>
                  </div>
                )}
                {Object.entries(item.metadata).map(([key, value]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd>
                      {typeof value === "string" ? value : JSON.stringify(value)}
                    </dd>
                  </div>
                ))}
              </dl>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No structured evidence was returned.</p>
      )}
      <h4>Plan provenance</h4>
      {planProvenance ? (
        <>
          <dl className="evidence-meta">
            <div>
              <dt>Provider</dt>
              <dd>{planProvenance.provider}</dd>
            </div>
            <div>
              <dt>Model</dt>
              <dd>{planProvenance.model}</dd>
            </div>
            <div>
              <dt>Prompt version</dt>
              <dd>{planProvenance.prompt_version}</dd>
            </div>
          </dl>
          {planProvenance.context_references.length > 0 && (
            <ul className="hash-list">
              {planProvenance.context_references.map((reference) => (
                <li key={reference}>{reference}</li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p className="muted">Plan provenance was not recorded for this report.</p>
      )}
    </div>
  );
}
