"""Application-level outbound network guard.

Local Portrait Studio has no feature that needs the network. This module
enforces that inside our own Python processes (the UI process and the
inference engine process) by replacing the ``socket`` entry points that open
internet connections or resolve remote host names. Every attempt is recorded,
so the Privacy view can show a truthful count instead of a promise.

Limits, which the UI states as well: this is not an operating-system
firewall. Native code that opens sockets without going through Python's
``socket`` module, other applications and macOS itself are outside its reach.
"""

from __future__ import annotations

import errno
import os
import socket
import threading
import time
import traceback
from typing import Callable

# Environment switches that make the ML libraries refuse to touch the network
# and disable their telemetry. Applied (forced) when the guard is installed.
OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "DIFFUSERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    "HF_HUB_DISABLE_UPDATE_CHECK": "1",
    "DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
    "TOKENIZERS_PARALLELISM": "false",
}

SELF_TEST_ADDRESS = ("203.0.113.1", 9)  # TEST-NET-3: reserved for documentation, never routed

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}
_INET_FAMILIES = {socket.AF_INET, getattr(socket, "AF_INET6", socket.AF_INET)}
_SKIP_FRAMES = ("/netguard.py", "/socket.py", "/ssl.py")
_SKIP_DIRS = ("/http/", "/urllib/", "/urllib3/", "/requests/", "/httpx/", "/httpcore/", "/asyncio/")


class NetworkBlockedError(PermissionError):
    """Raised instead of opening an outbound connection."""


_lock = threading.Lock()
_events: list[dict] = []
_listeners: list[Callable[[dict], None]] = []
_state = {"installed": False, "process": "", "installed_at": None, "blocked": 0}
_local = threading.local()


def _short_path(filename: str) -> str:
    parts = filename.replace("\\", "/").split("/")
    if "site-packages" in parts:
        parts = parts[parts.index("site-packages") + 1:]
    return "/".join(parts[-3:])


def _origin() -> str:
    for frame in reversed(traceback.extract_stack(limit=40)):
        name = frame.filename.replace("\\", "/")
        if name.endswith(_SKIP_FRAMES) or any(d in name for d in _SKIP_DIRS):
            continue
        return f"{_short_path(name)}:{frame.lineno}"
    return "unknown"


def _fmt_target(target) -> str:
    if isinstance(target, tuple) and len(target) >= 2:
        return f"{target[0]}:{target[1]}"
    if isinstance(target, bytes):
        target = target.decode(errors="replace")
    return str(target)[:200]


def _record(kind: str, target, process: str | None = None, origin: str | None = None,
            self_test: bool | None = None, when: float | None = None) -> dict:
    event = {
        "time": when if when is not None else time.time(),
        "kind": kind,
        "target": _fmt_target(target),
        "origin": origin if origin is not None else _origin(),
        "process": process or _state["process"],
        "self_test": bool(getattr(_local, "self_test", False)) if self_test is None else self_test,
    }
    with _lock:
        _events.append(event)
        if len(_events) > 500:
            del _events[:100]
        if not event["self_test"]:
            _state["blocked"] += 1
        listeners = list(_listeners)
    for callback in listeners:
        try:
            callback(event)
        except Exception:
            pass
    return event


def _deny(kind: str, target):
    _record(kind, target)
    raise NetworkBlockedError(
        errno.EACCES,
        f"Blocked by Local Portrait Studio offline policy ({kind} {_fmt_target(target)})",
    )


def _is_local_host(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="ignore")
    return str(host).strip().lower().strip("[]") in _LOCAL_HOSTS


def install(process_label: str) -> None:
    """Install the guard in this process. Safe to call more than once."""
    with _lock:
        if _state["installed"]:
            return
        _state.update(installed=True, process=process_label, installed_at=time.time())
    for key, value in OFFLINE_ENV.items():
        os.environ[key] = value

    sock_cls = socket.socket
    orig_connect = sock_cls.connect
    orig_connect_ex = sock_cls.connect_ex
    orig_sendto = sock_cls.sendto
    orig_sendmsg = getattr(sock_cls, "sendmsg", None)
    orig_getaddrinfo = socket.getaddrinfo
    orig_gethostbyname = socket.gethostbyname
    orig_gethostbyname_ex = socket.gethostbyname_ex
    orig_gethostbyaddr = socket.gethostbyaddr

    def connect(self, address):
        if self.family in _INET_FAMILIES:
            _deny("connect", address)
        return orig_connect(self, address)

    def connect_ex(self, address):
        if self.family in _INET_FAMILIES:
            _record("connect", address)
            return errno.EACCES
        return orig_connect_ex(self, address)

    def sendto(self, *args):
        if self.family in _INET_FAMILIES:
            _deny("sendto", args[-1] if args else "?")
        return orig_sendto(self, *args)

    def sendmsg(self, *args):
        if self.family in _INET_FAMILIES:
            _deny("sendmsg", args[3] if len(args) > 3 else "?")
        return orig_sendmsg(self, *args)

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local_host(host):
            _deny("resolve", host)
        return orig_getaddrinfo(host, *args, **kwargs)

    def gethostbyname(host):
        if not _is_local_host(host):
            _deny("resolve", host)
        return orig_gethostbyname(host)

    def gethostbyname_ex(host):
        if not _is_local_host(host):
            _deny("resolve", host)
        return orig_gethostbyname_ex(host)

    def gethostbyaddr(address):
        if not _is_local_host(address):
            _deny("reverse-resolve", address)
        return orig_gethostbyaddr(address)

    sock_cls.connect = connect
    sock_cls.connect_ex = connect_ex
    sock_cls.sendto = sendto
    if orig_sendmsg is not None:
        sock_cls.sendmsg = sendmsg
    socket.getaddrinfo = getaddrinfo
    socket.gethostbyname = gethostbyname
    socket.gethostbyname_ex = gethostbyname_ex
    socket.gethostbyaddr = gethostbyaddr


def is_installed() -> bool:
    return bool(_state["installed"])


def process_label() -> str:
    return _state["process"]


def installed_at() -> float | None:
    return _state["installed_at"]


def blocked_count() -> int:
    """Blocked outbound attempts in this run (all processes reported here), excluding self-tests."""
    with _lock:
        return int(_state["blocked"])


def events(include_self_test: bool = True) -> list[dict]:
    with _lock:
        items = list(_events)
    if not include_self_test:
        items = [e for e in items if not e["self_test"]]
    return items


def record_external(event: dict) -> None:
    """Merge an event reported by another of our processes (the engine)."""
    _record(event.get("kind", "?"), event.get("target", "?"), process=event.get("process", "engine"),
            origin=event.get("origin", "unknown"), self_test=bool(event.get("self_test")),
            when=event.get("time"))


def add_listener(callback: Callable[[dict], None]) -> None:
    with _lock:
        _listeners.append(callback)


def remove_listener(callback: Callable[[dict], None]) -> None:
    with _lock:
        if callback in _listeners:
            _listeners.remove(callback)


def self_test() -> dict:
    """Try to reach a reserved, unroutable address and confirm the guard intercepts it."""
    if not is_installed():
        return {"ok": False, "detail": "Guard is not installed in this process."}
    _local.self_test = True
    results = []
    try:
        for label, attempt in (
            ("name resolution", lambda: socket.getaddrinfo("example.com", 443)),
            ("TCP connection", lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM).connect(SELF_TEST_ADDRESS)),
        ):
            try:
                attempt()
            except NetworkBlockedError:
                results.append((label, True))
            except OSError as exc:
                results.append((label, False, str(exc)))
            else:
                results.append((label, False, "not intercepted"))
    finally:
        _local.self_test = False
    ok = all(r[1] for r in results)
    detail = "; ".join(f"{r[0]}: {'intercepted' if r[1] else 'NOT intercepted (' + r[2] + ')'}" for r in results)
    return {"ok": ok, "detail": detail}
