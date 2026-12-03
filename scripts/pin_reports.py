"""Pin every showcase report on SELECT so its link never expires.

A SELECT report ends 90 days after it was last read unless a staff member
pins it. For each reports/<slug>/meta.json the script reads the report's
admin state, pins it when it still has an expiry, and prints one line per
report plus a summary. It exits nonzero if any report failed.

The credential comes from the KEENABLE_STAFF_TOKEN environment variable:
the Supabase access token (a JWT) of a staff account. SELECT admin routes
take only that, or Google IAP; an API key carries no email, so the server
treats it as not staff. The token is never printed.

Usage:
  read -rs KEENABLE_STAFF_TOKEN && export KEENABLE_STAFF_TOKEN
  uv run python scripts/pin_reports.py
  uv run python scripts/pin_reports.py --dry_run
  uv run python scripts/pin_reports.py --only <slug>
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import fire

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"

TOKEN_ENV = "KEENABLE_STAFF_TOKEN"
BASE_URL = "https://select.keenable.ai"
TIMEOUT_SECONDS = 20.0
RETRIES = 3
RETRY_DELAY_SECONDS = 2.0
NOTE = "select-showcase report"


class Outcome(StrEnum):
    PINNED = "pinned"
    ALREADY_PINNED = "already pinned"
    REVOKED = "revoked"
    NOT_FOUND = "not found"
    ERROR = "error"


FAILED = {Outcome.REVOKED, Outcome.NOT_FOUND, Outcome.ERROR}


@dataclass(frozen=True)
class Report:
    slug: str
    token: str


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]


Send = Callable[[str, str, dict[str, str], bytes | None], Response]


def looks_like_api_key(token: str) -> bool:
    """Same test as the server: not a JWT and at least three `_` parts."""
    parts = token.split(".")
    jwt = len(parts) == 3 and all(parts)
    return not jwt and len(token.split("_")) >= 3


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def load_reports(only: str | None = None) -> list[Report]:
    reports = []
    for meta_path in sorted(REPORTS.glob("*/meta.json")):
        slug = meta_path.parent.name
        if only and slug != only:
            continue
        meta = json.loads(meta_path.read_text())
        token = (meta.get("artifact") or {}).get("token")
        if not isinstance(token, str) or not token:
            raise ValueError(f"{meta_path} has no artifact.token")
        reports.append(Report(slug, token))
    if only and not reports:
        raise ValueError(f"No report named {only!r} under reports/")
    return reports


def urllib_send(
    method: str, url: str, headers: dict[str, str], data: bytes | None
) -> Response:
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as resp:
            return Response(resp.status, _json(resp.read()))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, _json(exc.read()))


def _json(raw: bytes) -> dict[str, Any]:
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class Client:
    def __init__(
        self,
        token: str,
        base_url: str = BASE_URL,
        send: Send = urllib_send,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._headers = auth_headers(token)
        self._base_url = base_url.rstrip("/")
        self._send = send
        self._sleep = sleep

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Response:
        headers = dict(self._headers)
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        url = f"{self._base_url}{path}"
        for attempt in range(RETRIES + 1):
            try:
                resp = self._send(method, url, headers, data)
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == RETRIES:
                    return Response(0, {"error": type(exc).__name__})
            else:
                if resp.status < 500 or attempt == RETRIES:
                    return resp
            self._sleep(RETRY_DELAY_SECONDS * (attempt + 1))
        raise AssertionError("unreachable")

    def is_staff(self) -> bool:
        return self.request("GET", "/admin/artifacts?limit=1").status == 200

    def pin(self, report: Report) -> tuple[Outcome, str]:
        path = f"/admin/artifacts/{urllib.parse.quote(report.token, safe='')}"
        state = self.request("GET", path)
        if state.status != 200:
            return _failure(state)
        if state.body.get("revoked_at"):
            return Outcome.REVOKED, ""
        if state.body.get("expires_at") is None:
            return Outcome.ALREADY_PINNED, ""

        pinned = self.request("POST", f"{path}/pin", {"note": f"{NOTE}: {report.slug}"})
        if pinned.status != 200:
            return _failure(pinned)
        if pinned.body.get("expires_at") is not None:
            return Outcome.ERROR, "server still reports an expiry"
        return Outcome.PINNED, ""


def _failure(resp: Response) -> tuple[Outcome, str]:
    if resp.status == 404:
        return Outcome.NOT_FOUND, ""
    if resp.status == 409:
        return Outcome.REVOKED, ""
    detail = str(resp.body.get("error", ""))[:200]
    return Outcome.ERROR, f"HTTP {resp.status} {detail}".strip()


def main(
    dry_run: bool = False,
    only: str | None = None,
    base_url: str = BASE_URL,
) -> None:
    """Pin every report under reports/ (or just --only <slug>)."""
    reports = load_reports(only)
    if dry_run:
        for report in reports:
            print(f"{report.slug}: would pin")
        print(f"{len(reports)} reports, dry run, nothing sent")
        return

    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        sys.exit(f"Set {TOKEN_ENV} to the access token of a staff account.")
    if looks_like_api_key(token):
        sys.exit(
            f"{TOKEN_ENV} looks like an API key. SELECT admin routes take only a staff"
            " account's access token (JWT): an API key carries no email."
        )

    client = Client(token, base_url)
    if not client.is_staff():
        sys.exit(
            "The token was refused for admin routes: it is expired or not a staff account."
        )

    counts: dict[Outcome, int] = dict.fromkeys(Outcome, 0)
    for report in reports:
        outcome, detail = client.pin(report)
        counts[outcome] += 1
        print(f"{report.slug}: {outcome}" + (f" ({detail})" if detail else ""))

    summary = ", ".join(
        f"{count} {outcome}" for outcome, count in counts.items() if count
    )
    print(f"{len(reports)} reports: {summary}")
    if any(counts[outcome] for outcome in FAILED):
        sys.exit(1)


if __name__ == "__main__":
    fire.Fire(main)
