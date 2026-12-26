"""Keep connections to the official API open between requests.

Opening one takes a third of the time of a small request, and a question can need hundreds.
"""

from __future__ import annotations

import http.client
import io
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from threading import Lock
from typing import Final, Protocol

# A hosted server is paused between questions. A connection from before the pause is gone
# without a trace, and waiting for it would cost more than opening a new one.
_IDLE_SECONDS: Final = 5.0
_KEPT_PER_HOST: Final = 16


class _Connect(Protocol):
    def __call__(self, host: str, *, timeout: float) -> http.client.HTTPConnection: ...


class KeptConnections:
    """Open requests like ``urllib.request.urlopen``, over connections that stay open."""

    def __init__(
        self,
        *,
        connect: _Connect = http.client.HTTPSConnection,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._connect = connect
        self._clock = clock
        self._lock = Lock()
        self._idle: dict[str, list[tuple[http.client.HTTPConnection, float]]] = {}

    def open(self, request: urllib.request.Request, *, timeout: float) -> io.BytesIO:
        """Return the complete body, or raise the error that ``urlopen`` would raise."""

        if request.type != "https" or request.data is not None or _uses_proxy(request.host):
            return _open_once(request, timeout)
        connection = self._take(request.host)
        if connection is not None:
            try:
                return self._send(connection, request, timeout)
            except TimeoutError:
                connection.close()
                raise
            except (http.client.HTTPException, OSError) as exc:
                connection.close()
                if isinstance(exc, urllib.error.HTTPError):
                    raise
                # The server had closed it in the meantime. That says nothing about the request.
        connection = self._connect(request.host, timeout=timeout)
        try:
            return self._send(connection, request, timeout)
        except http.client.HTTPException as exc:
            connection.close()
            raise ConnectionError(f"incomplete response: {type(exc).__name__}") from exc
        except OSError:
            connection.close()
            raise

    def _send(
        self,
        connection: http.client.HTTPConnection,
        request: urllib.request.Request,
        timeout: float,
    ) -> io.BytesIO:
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        connection.request("GET", request.selector, headers=dict(request.header_items()))
        response = connection.getresponse()
        body = response.read()
        if response.will_close:
            connection.close()
        else:
            self._keep(request.host, connection)
        if 300 <= response.status < 400:
            return _open_once(request, timeout)
        if response.status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, response.status, response.reason, response.headers, None
            )
        return io.BytesIO(body)

    def _take(self, host: str) -> http.client.HTTPConnection | None:
        now = self._clock()
        with self._lock:
            idle = self._idle.get(host, [])
            fresh = [item for item in idle if 0 <= now - item[1] <= _IDLE_SECONDS]
            taken = fresh.pop()[0] if fresh else None
            stale = [item[0] for item in idle if item not in fresh and item[0] is not taken]
            self._idle[host] = fresh
        for connection in stale:
            connection.close()
        return taken

    def _keep(self, host: str, connection: http.client.HTTPConnection) -> None:
        with self._lock:
            idle = self._idle.setdefault(host, [])
            if len(idle) < _KEPT_PER_HOST:
                idle.append((connection, self._clock()))
                return
        connection.close()


def _open_once(request: urllib.request.Request, timeout: float) -> io.BytesIO:
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return io.BytesIO(response.read())


def _uses_proxy(host: str) -> bool:
    return "https" in urllib.request.getproxies() and not urllib.request.proxy_bypass(host)


__all__ = ["KeptConnections"]
