"""Requests to the official API share connections without changing what they return."""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from typing import Any

import pytest

from kasm.adapters.korea.connections import KeptConnections

URL = "https://open.assembly.go.kr/portal/openapi/bills?pIndex=1"


class _Response:
    def __init__(self, body: bytes, status: int = 200, *, will_close: bool = False) -> None:
        self.status = status
        self.reason = "fixture"
        self.headers = http.client.HTTPMessage()
        self.will_close = will_close
        self._body = body

    def read(self) -> bytes:
        return self._body


class _Server:
    """Hands out connections and says how each request on them ends."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.opened = 0
        self.closed = 0
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.now = 0.0

    def connections(self) -> KeptConnections:
        return KeptConnections(connect=self._connect, clock=lambda: self.now)

    def _connect(self, host: str, *, timeout: float) -> Any:
        server = self
        server.opened += 1

        class Connection:
            sock = None

            def request(self, method: str, path: str, headers: dict[str, str]) -> None:
                server.requests.append((method, path, headers))

            def getresponse(self) -> _Response:
                answer = server.answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            def close(self) -> None:
                server.closed += 1

        return Connection()


def _request() -> urllib.request.Request:
    return urllib.request.Request(URL, headers={"User-Agent": "fixture"})


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "getproxies", dict)


def test_requests_share_a_connection() -> None:
    server = _Server(_Response(b"one"), _Response(b"two"))
    connections = server.connections()

    assert connections.open(_request(), timeout=5).read() == b"one"
    assert connections.open(_request(), timeout=5).read() == b"two"

    assert server.opened == 1
    method, path, headers = server.requests[0]
    assert (method, path) == ("GET", "/portal/openapi/bills?pIndex=1")
    assert headers["User-agent"] == "fixture"


def test_a_connection_the_server_dropped_is_replaced_at_once() -> None:
    server = _Server(
        _Response(b"one"), http.client.RemoteDisconnected("gone"), _Response(b"two")
    )
    connections = server.connections()
    connections.open(_request(), timeout=5)

    assert connections.open(_request(), timeout=5).read() == b"two"
    assert (server.opened, server.closed) == (2, 1)


def test_a_connection_from_before_a_pause_is_not_used() -> None:
    server = _Server(_Response(b"one"), _Response(b"two"))
    connections = server.connections()
    connections.open(_request(), timeout=5)
    server.now = 60.0

    assert connections.open(_request(), timeout=5).read() == b"two"
    assert (server.opened, server.closed) == (2, 1)


def test_a_connection_the_server_will_close_is_not_kept() -> None:
    server = _Server(_Response(b"one", will_close=True), _Response(b"two"))
    connections = server.connections()
    connections.open(_request(), timeout=5)
    connections.open(_request(), timeout=5)

    assert server.opened == 2


@pytest.mark.parametrize("status", (404, 503))
def test_an_error_status_is_raised_like_urlopen_does(status: int) -> None:
    server = _Server(_Response(b"", status))

    with pytest.raises(urllib.error.HTTPError) as caught:
        server.connections().open(_request(), timeout=5)
    assert caught.value.code == status
    assert server.opened == 1


def test_a_slow_answer_and_a_broken_one_are_reported() -> None:
    kept = _Server(_Response(b"one"), TimeoutError("slow"))
    connections = kept.connections()
    connections.open(_request(), timeout=5)
    # The caller decides about another try; a second wait here would double the time.
    with pytest.raises(TimeoutError):
        connections.open(_request(), timeout=5)
    assert kept.opened == 1

    # Callers handle OSError, which an incomplete response is not.
    broken = _Server(http.client.IncompleteRead(b"half"))
    with pytest.raises(ConnectionError):
        broken.connections().open(_request(), timeout=5)
