"""Capacity smoke: submit concurrent governed reads and report latency.

This is an operator smoke check, not a benchmark. It logs in through the
deployment's OIDC flow, submits ``--count`` goals with ``--concurrency``
parallel requests, and fails when any workflow does not complete.

Environment: ``ORQESTRA_BASE_URL`` (default http://localhost:8080),
``ORQESTRA_TEST_USER`` (default orqestra-test), and
``ORQESTRA_TEST_PASSWORD_FILE``.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import statistics
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DEFAULT_GOAL = "Compare monthly revenue for the last six months"


def _login(base_url: str) -> tuple[str, str]:
    password_file = os.environ.get("ORQESTRA_TEST_PASSWORD_FILE", "")
    if not password_file:
        raise SystemExit("ORQESTRA_TEST_PASSWORD_FILE is required")
    username = os.environ.get("ORQESTRA_TEST_USER", "orqestra-test")
    password = open(password_file, encoding="utf-8").read().strip()

    # curl owns the cookie jar: Keycloak's cookies round-trip reliably through
    # it, while Python's cookie jar drops values Keycloak requires.
    with tempfile.TemporaryDirectory() as tmp:
        jar = os.path.join(tmp, "cookies.txt")
        login_html = subprocess.run(
            ["curl", "-s", "-c", jar, "-b", jar, "-L", f"{base_url}/auth/login"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        match = re.search(r'action="([^"]+)"', login_html)
        if match is None:
            raise SystemExit("could not find the login form")
        subprocess.run(
            [
                "curl", "-s", "-c", jar, "-b", jar, "-L", "-o", "/dev/null",
                "--data-urlencode", f"username={username}",
                "--data-urlencode", f"password={password}",
                "--data-urlencode", "credentialId=",
                html.unescape(match.group(1)),
            ],
            check=True,
        )
        cookies = {}
        for line in open(jar, encoding="utf-8"):
            line = line.rstrip("\n")
            if line.startswith("#HttpOnly_"):
                line = line.removeprefix("#HttpOnly_")
            elif line.startswith("#") or not line:
                continue
            fields = line.split("\t")
            if len(fields) >= 7:
                cookies[fields[5]] = fields[6]

    session = cookies.get("orqestra_session")
    csrf = cookies.get("orqestra_csrf")
    if not session or not csrf:
        raise SystemExit("login did not yield a session")
    return f"orqestra_session={session}; orqestra_csrf={csrf}", csrf


def _submit(
    base_url: str, cookie: str, csrf: str, goal: str, index: int
) -> tuple[float, bool]:
    body = json.dumps({"goal": f"{goal} (#{index})"}).encode()
    request = urllib.request.Request(
        f"{base_url}/api/workflows",
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "Cookie": cookie,
            "X-CSRF-Token": csrf,
            "X-Requested-With": "XMLHttpRequest",
            "Origin": base_url,
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            payload = json.load(response)
    except Exception:
        return time.monotonic() - started, False
    elapsed = time.monotonic() - started
    return elapsed, payload.get("report", {}).get("state") == "completed"


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--goal", default=DEFAULT_GOAL)
    args = parser.parse_args()
    if args.count < 1 or args.concurrency < 1:
        raise SystemExit("count and concurrency must be positive")

    base_url = os.environ.get("ORQESTRA_BASE_URL", "http://localhost:8080").rstrip("/")
    cookie, csrf = _login(base_url)
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(
            pool.map(
                lambda index: _submit(base_url, cookie, csrf, args.goal, index),
                range(args.count),
            )
        )

    durations = [elapsed for elapsed, ok in results if ok]
    failures = sum(1 for _, ok in results if not ok)
    print(
        f"workflows={args.count} concurrency={args.concurrency} "
        f"completed={len(durations)} failed={failures}"
    )
    if durations:
        print(
            f"latency p50={statistics.median(durations):.2f}s "
            f"p95={_percentile(durations, 0.95):.2f}s "
            f"max={max(durations):.2f}s"
        )
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
