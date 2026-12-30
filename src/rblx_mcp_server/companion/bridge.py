"""Local HTTP long-poll bridge connecting Roblox Studio companion peers to RblxMCP."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from rblx_mcp_server.companion.installer import DEFAULT_COMPANION_PORT
from rblx_mcp_server.errors import ToolFailed


@dataclass
class PeerSession:
    peer_id: str
    role: str
    target_name: str
    place_id: int = 0
    place_name: str = ""
    player_name: str | None = None
    version: str = ""
    last_seen: float = field(default_factory=time.monotonic)
    queue: deque[dict[str, Any]] = field(default_factory=deque)
    wake: threading.Condition = field(default_factory=threading.Condition)

    def to_dict(self) -> dict[str, Any]:
        return {
            "peer_id": self.peer_id,
            "role": self.role,
            "target": self.target_name,
            "place_id": self.place_id,
            "place_name": self.place_name,
            "player_name": self.player_name,
            "version": self.version,
        }


class CompanionBridge:
    """Thread-safe localhost HTTP bridge for the RblxMCP Companion Studio plugin."""

    def __init__(self, *, host: str = "127.0.0.1", port: int | None = None, peer_ttl_s: float = 15.0) -> None:
        self.host = host
        self._requested_port = (
            int(os.environ.get("RBLXMCP_COMPANION_PORT", DEFAULT_COMPANION_PORT))
            if port is None
            else int(port)
        )
        self.peer_ttl_s = peer_ttl_s
        self._lock = threading.Lock()
        self._peers: dict[str, PeerSession] = {}
        self._pending: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._server: ThreadingHTTPServer | None = None
        self._server_v6: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._thread_v6: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._server is not None:
            return int(self._server.server_address[1])
        return self._requested_port

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def start(self) -> None:
        with self._lock:
            if self._server is not None:
                return
            bridge = self

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: object) -> None:
                    return None

                def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def _read_json(self) -> dict[str, Any]:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8"))
                    return data if isinstance(data, dict) else {}

                def do_GET(self) -> None:
                    if self.path == "/status":
                        self._send_json(200, {"ok": True, "peers": bridge.peers()})
                        return
                    self._send_json(404, {"ok": False, "error": "not found"})

                def do_POST(self) -> None:
                    body = self._read_json()
                    if self.path == "/register":
                        peer = bridge._register_peer(body)
                        self._send_json(200, {"ok": True, "assigned_target": peer.target_name})
                        return
                    if self.path == "/poll":
                        cmd = bridge._poll_peer(body, wait_s=1.5)
                        self._send_json(200, cmd or {"ok": True})
                        return
                    if self.path == "/reply":
                        bridge._deliver_reply(body)
                        self._send_json(200, {"ok": True})
                        return
                    self._send_json(404, {"ok": False, "error": "not found"})

            class _Server(ThreadingHTTPServer):
                allow_reuse_address = True
                daemon_threads = True

            class _ServerV6(_Server):
                address_family = socket.AF_INET6

            self._server = _Server((self.host, self._requested_port), _Handler)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="rblxmcp-companion-bridge",
                daemon=True,
            )
            self._thread.start()
            if self.host in ("127.0.0.1", "localhost") and socket.has_ipv6:
                try:
                    self._server_v6 = _ServerV6(("::1", self.port), _Handler)
                    self._thread_v6 = threading.Thread(
                        target=self._server_v6.serve_forever,
                        name="rblxmcp-companion-bridge-v6",
                        daemon=True,
                    )
                    self._thread_v6.start()
                except OSError:
                    self._server_v6 = None
                    self._thread_v6 = None

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            srv6 = self._server_v6
            thr = self._thread
            thr6 = self._thread_v6
            self._server = None
            self._server_v6 = None
            self._thread = None
            self._thread_v6 = None
            peers = list(self._peers.values())
            self._peers.clear()
        for peer in peers:
            with peer.wake:
                peer.wake.notify_all()
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if srv6 is not None:
            srv6.shutdown()
            srv6.server_close()
        if thr is not None:
            thr.join(timeout=2.0)
        if thr6 is not None:
            thr6.join(timeout=2.0)

    def _prune_locked(self) -> None:
        now = time.monotonic()
        stale = [pid for pid, peer in self._peers.items() if now - peer.last_seen > self.peer_ttl_s]
        for pid in stale:
            self._peers.pop(pid, None)

    def _next_target_name_locked(self, role: str) -> str:
        if role in {"edit", "server"}:
            return role
        existing = {p.target_name for p in self._peers.values() if p.role == "client"}
        index = 1
        while f"client-{index}" in existing:
            index += 1
        return f"client-{index}"

    def _register_peer(self, body: dict[str, Any]) -> PeerSession:
        peer_id = str(body.get("peer_id") or uuid.uuid4())
        role = str(body.get("role") or "edit").lower()
        if role not in {"edit", "server", "client"}:
            role = "edit"
        with self._lock:
            self._prune_locked()
            peer = self._peers.get(peer_id)
            if peer is None:
                target_name = self._next_target_name_locked(role)
                peer = PeerSession(
                    peer_id=peer_id,
                    role=role,
                    target_name=target_name,
                    place_id=int(body.get("place_id") or 0),
                    place_name=str(body.get("place_name") or ""),
                    player_name=body.get("player_name"),
                    version=str(body.get("version") or ""),
                )
                self._peers[peer_id] = peer
            else:
                peer.last_seen = time.monotonic()
                peer.player_name = body.get("player_name") or peer.player_name
            return peer

    def _poll_peer(self, body: dict[str, Any], *, wait_s: float = 1.5) -> dict[str, Any] | None:
        peer_id = str(body.get("peer_id") or "")
        with self._lock:
            peer = self._peers.get(peer_id)
            if peer is None:
                return None
            peer.last_seen = time.monotonic()
        with peer.wake:
            if not peer.queue:
                peer.wake.wait(timeout=wait_s)
            peer.last_seen = time.monotonic()
            if peer.queue:
                return peer.queue.popleft()
        return None

    def _deliver_reply(self, body: dict[str, Any]) -> None:
        req_id = str(body.get("request_id") or "")
        with self._lock:
            entry = self._pending.pop(req_id, None)
        if entry is None:
            return
        event, box = entry
        box.update(body)
        event.set()

    def peers(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            return [p.to_dict() for p in self._peers.values()]

    def _resolve_peer(self, target: str) -> PeerSession | None:
        wanted = target.lower().strip()
        with self._lock:
            self._prune_locked()
            for peer in self._peers.values():
                if peer.target_name == wanted or (wanted == "client" and peer.role == "client"):
                    return peer
        return None

    def request(
        self,
        target: str,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        if not self.is_running:
            self.start()
        peer = self._resolve_peer(target)
        if peer is None:
            raise ToolFailed(
                f"companion:{action}",
                f"No connected Studio companion peer for target={target!r}. "
                "Install the plugin with `rblx-mcp-server companion install` and ensure Studio is running.",
            )
        req_id = str(uuid.uuid4())
        event = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            self._pending[req_id] = (event, box)
        with peer.wake:
            peer.queue.append({"request_id": req_id, "action": action, "payload": payload or {}})
            peer.wake.notify()
        if not event.wait(timeout=timeout):
            with self._lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"Timed out waiting for companion peer {target!r} on {action}")
        if not box.get("ok"):
            raise ToolFailed(f"companion:{action}", str(box.get("error") or "Companion execution failed"))
        result = box.get("result")
        if not isinstance(result, dict):
            return {"ok": True, "result": result}
        if result.get("ok") is False:
            raise ToolFailed(f"companion:{action}", str(result.get("error") or result))
        return result
