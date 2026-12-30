"""Short memory for one Studio session.

The point is to keep script source, console snapshots, and tool chatter from
swallowing the agent's context window. Images are stored as file paths.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


@dataclass
class Context:
    max_chars: int = 80_000
    artifacts: Path = field(default_factory=lambda: Path.cwd() / ".rblx-mcp-server" / "artifacts")
    journal_path: Path | None = None
    scripts: dict[str, str] = field(default_factory=dict)
    snapshots: dict[str, dict] = field(default_factory=dict)
    operations: dict[str, object] = field(default_factory=dict)
    console_snapshot: str = ""
    events: deque = field(default_factory=lambda: deque(maxlen=40))
    capture_serial: int = 0

    def remember_snapshot(self, label: str, snapshot: dict) -> None:
        self.snapshots[label] = snapshot

    def get_snapshot(self, label: str) -> dict | None:
        return self.snapshots.get(label)

    def remember_operation(self, operation_id: str, value: object) -> None:
        if len(self.operations) >= 200:
            oldest = next(iter(self.operations))
            self.operations.pop(oldest, None)
        self.operations[operation_id] = value

    def cached_operation(self, operation_id: str) -> tuple[bool, object]:
        if operation_id in self.operations:
            return True, self.operations[operation_id]
        return False, None

    def remember_script(self, path: str, source: str) -> None:
        self.scripts[path] = source
        self._trim_scripts()

    def forget_script(self, path: str) -> None:
        self.scripts.pop(path, None)

    def cached_script(self, path: str) -> str | None:
        return self.scripts.get(path)

    def note(self, tool: str, summary: str) -> None:
        text = summary if len(summary) <= 240 else summary[:240] + "…"
        self.events.append(f"{tool}: {text}")
        if self.journal_path is not None:
            try:
                self.journal_path.parent.mkdir(parents=True, exist_ok=True)
                entry = {
                    "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    "tool": tool,
                    "summary": text,
                }
                with self.journal_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def next_capture_id(self) -> str:
        self.capture_serial += 1
        return f"ScreenCapture_{self.capture_serial}"

    def brief(self) -> str:
        """A compact status an agent can paste back into its own context."""
        lines = ["Studio agent memory:"]
        if self.scripts:
            lines.append("Cached scripts:")
            for path in sorted(self.scripts):
                lines.append(f"- {path} ({len(self.scripts[path])} chars)")
        else:
            lines.append("Cached scripts: none")
        if self.events:
            lines.append("Recent calls:")
            lines.extend(f"- {event}" for event in self.events)
        text = "\n".join(lines)
        if len(text) > self.max_chars:
            return text[: self.max_chars] + "\n…(memory brief truncated)"
        return text

    def _trim_scripts(self) -> None:
        total = sum(len(source) for source in self.scripts.values())
        if total <= self.max_chars:
            return
        # Drop the oldest insertions first. dict preserves insertion order.
        for path in list(self.scripts):
            if total <= self.max_chars:
                break
            total -= len(self.scripts.pop(path))
