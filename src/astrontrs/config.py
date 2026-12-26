"""Configuration, runtime paths, safety bounds, and offline enforcement."""

from __future__ import annotations

import http.client
import os
import socket
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from platformdirs import user_data_dir

from astrontrs import __version__

PAGE_INDEX_CONVENTION = "1-based PDF page index; printed page labels stored separately"
STANDARD_GRAVITY_M_S2 = 9.80665


class OfflineNetworkBlockedError(RuntimeError):
    """Raised when an outbound network operation is attempted under offline enforcement."""


@dataclass(frozen=True)
class RuntimeConfig:
    """Resolved runtime configuration keeping live DB/blobs outside synced folders."""

    data_dir: Path
    db_path: Path
    blobs_dir: Path
    max_file_bytes: int = 100 * 1024 * 1024
    max_pages: int = 500
    max_table_cells: int = 10000
    offline_only: bool = True
    software_version: str = __version__
    page_index_convention: str = PAGE_INDEX_CONVENTION


def resolve_data_dir(explicit_dir: str | Path | None = None) -> Path:
    """Resolve the local data directory outside any synced workspace."""
    if explicit_dir is not None:
        return Path(explicit_dir).expanduser().resolve()
    env_dir = os.environ.get("ASTRONTRS_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path(user_data_dir("AstroNTRS")) / "data").resolve()


def load_config(data_dir: str | Path | None = None) -> RuntimeConfig:
    """Build a RuntimeConfig and ensure local data directories exist."""
    resolved = resolve_data_dir(data_dir)
    blobs = resolved / "blobs"
    resolved.mkdir(parents=True, exist_ok=True)
    blobs.mkdir(parents=True, exist_ok=True)
    return RuntimeConfig(
        data_dir=resolved,
        db_path=resolved / "astrontrs.sqlite3",
        blobs_dir=blobs,
    )


@dataclass
class NetworkAuditLog:
    """Records any attempted outbound network calls during offline tests."""

    attempts: list[dict[str, str]] = field(default_factory=list)


@contextmanager
def enforce_offline_network(audit_log: NetworkAuditLog | None = None) -> Iterator[NetworkAuditLog]:
    """Block and log any socket/HTTP outbound calls within the process."""
    log = audit_log if audit_log is not None else NetworkAuditLog()

    orig_socket = socket.socket
    orig_create_connection = socket.create_connection
    orig_getaddrinfo = socket.getaddrinfo
    orig_urlopen = urllib.request.urlopen
    orig_http_connect = http.client.HTTPConnection.connect
    orig_https_connect = http.client.HTTPSConnection.connect

    def _blocked(kind: str, target: str) -> None:
        log.attempts.append({"kind": kind, "target": target})
        raise OfflineNetworkBlockedError(
            f"Outbound network access is disabled in AstroNTRS offline mode ({kind}: {target})"
        )

    class _BlockedSocket(socket.socket):
        def connect(self, address: object) -> None:  # type: ignore[override]
            _blocked("socket.connect", repr(address))

        def connect_ex(self, address: object) -> int:  # type: ignore[override]
            _blocked("socket.connect_ex", repr(address))
            return 1

        def sendto(self, data: object, *args: object) -> int:  # type: ignore[override]
            target = args[-1] if args else "unknown"
            _blocked("socket.sendto", repr(target))
            return 0

        def sendmsg(self, buffers: object, ancdata: object = (), flags: int = 0, address: object = None) -> int:  # type: ignore[override]
            _blocked("socket.sendmsg", repr(address))
            return 0

    def _blocked_create_connection(address: object, *args: object, **kwargs: object) -> socket.socket:
        _blocked("socket.create_connection", repr(address))
        raise AssertionError("unreachable")

    def _blocked_getaddrinfo(host: object, port: object, *args: object, **kwargs: object) -> list[object]:
        _blocked("socket.getaddrinfo", f"{host}:{port}")
        return []

    def _blocked_urlopen(url: object, *args: object, **kwargs: object) -> object:
        _blocked("urllib.request.urlopen", repr(url))
        return None

    def _blocked_http_connect(self: http.client.HTTPConnection) -> None:
        _blocked("http.client.connect", f"{self.host}:{self.port}")

    socket.socket = _BlockedSocket  # type: ignore[misc]
    socket.create_connection = _blocked_create_connection  # type: ignore[assignment]
    socket.getaddrinfo = _blocked_getaddrinfo  # type: ignore[assignment]
    urllib.request.urlopen = _blocked_urlopen  # type: ignore[assignment]
    http.client.HTTPConnection.connect = _blocked_http_connect  # type: ignore[method-assign]
    http.client.HTTPSConnection.connect = _blocked_http_connect  # type: ignore[method-assign]
    try:
        yield log
    finally:
        socket.socket = orig_socket  # type: ignore[misc]
        socket.create_connection = orig_create_connection
        socket.getaddrinfo = orig_getaddrinfo
        urllib.request.urlopen = orig_urlopen
        http.client.HTTPConnection.connect = orig_http_connect  # type: ignore[method-assign]
        http.client.HTTPSConnection.connect = orig_https_connect  # type: ignore[method-assign]
