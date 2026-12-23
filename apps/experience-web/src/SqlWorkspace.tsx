import { FormEvent, useState } from "react";
import { apiBase, csrfToken } from "./api";

type QueryResult = {
  database_id: string;
  query_hash: string;
  rows: Record<string, unknown>[];
  truncated: boolean;
  result_bytes: number;
};

function renderCell(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  return JSON.stringify(value);
}

export default function SqlWorkspace() {
  const [databaseId, setDatabaseId] = useState("");
  const [sql, setSql] = useState("");
  const [params, setParams] = useState("");
  const [result, setResult] = useState<QueryResult | null>(null);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setResult(null);
    setRunning(true);
    try {
      let parsedParams: Record<string, unknown> = {};
      if (params.trim()) {
        const candidate = JSON.parse(params) as unknown;
        if (
          typeof candidate !== "object" ||
          candidate === null ||
          Array.isArray(candidate)
        ) {
          throw new Error("Parameters must be a JSON object.");
        }
        parsedParams = candidate as Record<string, unknown>;
      }
      const response = await fetch(`${apiBase}/api/query`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
          "X-CSRF-Token": csrfToken(),
        },
        credentials: "include",
        body: JSON.stringify({
          database_id: databaseId,
          sql,
          params: parsedParams,
        }),
      });
      const payload = (await response.json()) as {
        result?: QueryResult;
        error?: string;
      };
      if (!response.ok || !payload.result) {
        throw new Error(payload.error ?? "Query failed.");
      }
      setResult(payload.result);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Query failed.");
    } finally {
      setRunning(false);
    }
  }

  const columns = result
    ? Array.from(new Set(result.rows.flatMap((row) => Object.keys(row))))
    : [];

  return (
    <section className="card sql-workspace" aria-labelledby="sql-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Expert SQL</p>
          <h2 id="sql-heading">Governed SQL workspace</h2>
        </div>
        <span className="workspace-badge">Read-only</span>
      </div>
      <p className="section-intro">
        SQL still runs through the execution kernel: read-only validation,
        tenant policy, masking, row limits, and audit. Choose a tenant database
        you are bound to.
      </p>
      <form onSubmit={run}>
        <label htmlFor="database-id">Database</label>
        <input
          id="database-id"
          value={databaseId}
          onChange={(event) => setDatabaseId(event.target.value)}
          placeholder="analytics"
          required
        />
        <label htmlFor="expert-sql">SQL</label>
        <textarea
          id="expert-sql"
          value={sql}
          onChange={(event) => setSql(event.target.value)}
          placeholder="SELECT id, amount FROM orders LIMIT 10"
          rows={6}
          required
        />
        <label htmlFor="expert-params">Parameters (JSON object, optional)</label>
        <textarea
          id="expert-params"
          value={params}
          onChange={(event) => setParams(event.target.value)}
          placeholder='{"limit": 10}'
          rows={3}
        />
        <button
          type="submit"
          disabled={running || !databaseId.trim() || !sql.trim()}
        >
          {running ? "Running governed query…" : "Run query"}
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div className="query-result">
          <p className="hash-list">Query hash: {result.query_hash}</p>
          <p className="muted">
            {result.rows.length} row(s) · {result.result_bytes} bytes
            {result.truncated ? " · truncated" : ""}
          </p>
          {columns.length > 0 ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    {columns.map((column) => (
                      <th key={column}>{column}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.rows.map((row, index) => (
                    <tr key={index}>
                      {columns.map((column) => (
                        <td key={column}>{renderCell(row[column])}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted">The query returned no rows.</p>
          )}
        </div>
      )}
    </section>
  );
}
