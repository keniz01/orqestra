# Orqestra experience web

This React/Vite app is the first goal-oriented experience for the governed
read workflow. It submits a natural-language goal to `POST /api/workflows` and
renders the evidence-backed report returned by the control boundary. The
Expert SQL mode posts statements to `POST /api/query`, where the execution
kernel applies read-only validation, tenant policy, masking, limits, and audit.

The Ask a question workspace is domain-neutral. Its examples describe record
search, relationships, and change analysis; the server-side planner resolves
those intents against the authenticated tenant's semantic catalog. It does not
assume a customer, revenue, or music dataset.

The browser sends credentials only through the authenticated session
(`credentials: "include"`). It never sends connector targets or database
credentials; SQL is sent only from the explicit Expert SQL workspace. Set
`VITE_CONTROL_API_BASE_URL` when the control API is hosted on another origin.

```bash
npm install
npm run dev
npm run build
```

The development server runs on `http://localhost:5173` by default. The local
Vite proxy forwards `/api` and `/auth` to the control API on
`http://127.0.0.1:8000`. In a production-like deployment, the web container
serves HTTP inside the Docker network and Caddy terminates HTTPS at the edge.

OIDC login begins at `/auth/login?tenant=org-1`. The configured redirect URI
must use the externally visible origin, such as
`https://orqestra-staging.test/auth/callback` behind Caddy. The browser receives
only opaque session and CSRF cookies; tenant database targets and credentials
remain server-owned.

The repository-level Chromium smoke test is configured in
`playwright.config.ts`:

```bash
npx playwright test --project=chromium
```
