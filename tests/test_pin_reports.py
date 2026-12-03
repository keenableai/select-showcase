from __future__ import annotations

import urllib.error
from typing import Any

import pin_reports
import pytest
from pin_reports import Client, Outcome, Report, Response

TOKEN = "header.payload.signature"
REPORT = Report("some-report", "AbC-123_xyz")
STATE_PATH = "https://select.test/admin/artifacts/AbC-123_xyz"


class FakeServer:
    def __init__(
        self, replies: dict[tuple[str, str], list[Response | Exception]]
    ) -> None:
        self.replies = replies
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str], data: bytes | None
    ) -> Response:
        self.calls.append((method, url, headers, data))
        queue = self.replies[(method, url)]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(server: FakeServer) -> Client:
    return Client(TOKEN, "https://select.test/", send=server, sleep=lambda _: None)


def state(**fields: Any) -> Response:
    return Response(
        200, {"token": REPORT.token, "expires_at": None, "revoked_at": None, **fields}
    )


def test_pins_a_report_that_expires() -> None:
    server = FakeServer(
        {
            ("GET", STATE_PATH): [state(expires_at="2027-03-04T00:00:00+00:00")],
            ("POST", f"{STATE_PATH}/pin"): [state()],
        }
    )
    assert client(server).pin(REPORT) == (Outcome.PINNED, "")
    method, _, headers, data = server.calls[-1]
    assert method == "POST"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert data == b'{"note": "select-showcase report: some-report"}'


def test_already_pinned_sends_no_pin() -> None:
    server = FakeServer({("GET", STATE_PATH): [state()]})
    assert client(server).pin(REPORT) == (Outcome.ALREADY_PINNED, "")
    assert [call[0] for call in server.calls] == ["GET"]


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (state(revoked_at="2026-12-01T00:00:00+00:00"), Outcome.REVOKED),
        (Response(404, {"error": "Not Found"}), Outcome.NOT_FOUND),
        (Response(400, {"error": "bad"}), Outcome.ERROR),
    ],
)
def test_state_outcomes(reply: Response, outcome: Outcome) -> None:
    server = FakeServer({("GET", STATE_PATH): [reply]})
    assert client(server).pin(REPORT)[0] == outcome


def test_revoked_between_read_and_pin() -> None:
    server = FakeServer(
        {
            ("GET", STATE_PATH): [state(expires_at="2027-03-04T00:00:00+00:00")],
            ("POST", f"{STATE_PATH}/pin"): [Response(409, {"error": "revoked"})],
        }
    )
    assert client(server).pin(REPORT)[0] == Outcome.REVOKED


def test_retries_5xx_then_succeeds() -> None:
    server = FakeServer(
        {
            ("GET", STATE_PATH): [
                Response(503, {}),
                urllib.error.URLError("down"),
                state(),
            ]
        }
    )
    assert client(server).pin(REPORT) == (Outcome.ALREADY_PINNED, "")
    assert len(server.calls) == 3


def test_gives_up_after_retries() -> None:
    server = FakeServer({("GET", STATE_PATH): [Response(503, {"error": "retry"})]})
    outcome, detail = client(server).pin(REPORT)
    assert outcome == Outcome.ERROR
    assert detail == "HTTP 503 retry"
    assert len(server.calls) == pin_reports.RETRIES + 1


@pytest.mark.parametrize(
    ("token", "api_key"),
    [("ks_abc123_secretpart", True), ("a.b.c", False), ("a_b_c.d_e.f_g", False)],
)
def test_api_key_detection_matches_server(token: str, api_key: bool) -> None:
    assert pin_reports.looks_like_api_key(token) is api_key


def test_every_report_has_a_token() -> None:
    reports = pin_reports.load_reports()
    assert reports
    assert all(report.token for report in reports)


def test_only_unknown_slug_fails() -> None:
    with pytest.raises(ValueError):
        pin_reports.load_reports("no-such-report")


def test_main_never_prints_the_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "eyJhbGciOi.secret-payload.signature"
    monkeypatch.setenv(pin_reports.TOKEN_ENV, secret)
    monkeypatch.setattr(pin_reports, "load_reports", lambda only=None: [REPORT])
    monkeypatch.setattr(Client, "is_staff", lambda self: True)
    monkeypatch.setattr(Client, "pin", lambda self, report: (Outcome.ERROR, "HTTP 500"))
    with pytest.raises(SystemExit) as exit_info:
        pin_reports.main()
    assert exit_info.value.code == 1
    out = capsys.readouterr()
    assert secret not in out.out + out.err
    assert "some-report: error (HTTP 500)" in out.out


def test_main_refuses_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pin_reports.TOKEN_ENV, "ks_abc123_secretpart")
    with pytest.raises(SystemExit) as exit_info:
        pin_reports.main()
    assert "API key" in str(exit_info.value.code)
    assert "secretpart" not in str(exit_info.value.code)
