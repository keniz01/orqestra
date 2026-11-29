"""Small deterministic HTTP provider for local staging smoke tests."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_REQUEST_BYTES = 64 * 1024


def build_plan(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise ValueError("request must be an object")
    goal = payload.get("goal")
    capabilities = payload.get("allowed_capabilities")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal must be a non-empty string")
    if (
        not isinstance(capabilities, list)
        or not capabilities
        or not all(isinstance(capability, str) and capability for capability in capabilities)
    ):
        raise ValueError("allowed_capabilities must be a non-empty list")
    return {
        "goal": goal.strip(),
        "steps": [
            {
                "step_id": "mock-step-1",
                "capability": capabilities[0],
                "arguments": {},
            }
        ],
    }


class _Handler(BaseHTTPRequestHandler):
    server_version = "orqestra-mock-llm"

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        if self.path != "/plan":
            self._send_json(404, {"error": "Not found."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > MAX_REQUEST_BYTES:
                raise ValueError("request body is too large")
            payload = json.loads(self.rfile.read(length))
            response = build_plan(payload)
        except (ValueError, TypeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid provider request."})
            return
        self._send_json(200, response)

    def log_message(self, format: str, *args: Any) -> None:
        del format, args

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    ThreadingHTTPServer(("0.0.0.0", 8080), _Handler).serve_forever()


if __name__ == "__main__":
    main()
