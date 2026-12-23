# Orqestra experience web

This React/Vite app is the first goal-oriented experience for the governed
read workflow. It submits a natural-language goal to `POST /api/workflows` and
renders the evidence-backed report returned by the control boundary. The
Expert SQL mode posts statements to `POST /api/query`, where the execution
kernel applies read-only validation, tenant policy, masking, limits, and audit.

The browser sends credentials only through the authenticated session
(`credentials: "include"`). It never sends connector targets or database
credentials; SQL is sent only from the explicit Expert SQL workspace. Set
`VITE_CONTROL_API_BASE_URL` when the control API is hosted on another origin.

```bash
npm install
npm run dev
npm run build
```
