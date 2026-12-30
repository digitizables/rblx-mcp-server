"""Start a solo playtest, watch the output, and stop back in Edit."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from rblx_mcp_server.errors import TimeoutError
from rblx_mcp_server.parsers import console_delta, parse_video_capture
from rblx_mcp_server.results import CheckResult, ConsoleDelta, PlaytestReport
from rblx_mcp_server.session import Session


class PlaytestService:
    def __init__(self, session: Session, sleep: Callable[[float], None] | None = None) -> None:
        self.session = session
        self.sleep = sleep or time.sleep

    def state(self):
        return self.session.refresh_state(force=True)

    def start(self, *, timeout: float = 30) -> None:
        state = self.state()
        if state.playing:
            return
        self.session.context.console_snapshot = self.console()
        self.session.call("start_stop_play", {"is_start": True})
        self.session.invalidate_state()
        self._wait_until(lambda: self.state().playing, timeout, "playtest did not reach Play mode")

    def stop(self, *, timeout: float = 30) -> None:
        state = self.state()
        if not state.playing and state.can_edit_scripts:
            return
        self.session.call("start_stop_play", {"is_start": False})
        self.session.invalidate_state()
        self._wait_until(lambda: self.state().can_edit_scripts, timeout, "Studio did not return to Edit mode")

    def console(self) -> str:
        return self.session.call("get_console_output", {}).text

    def console_since_snapshot(self) -> ConsoleDelta:
        current = self.console()
        delta = console_delta(self.session.context.console_snapshot, current)
        self.session.context.console_snapshot = current
        return delta

    def run(
        self,
        *,
        seconds: float = 3,
        screenshot: bool = True,
        stop: bool = True,
        expect_contains: list[str] | None = None,
        expect_absent: list[str] | None = None,
        forbid_errors: bool = True,
        probes: list[dict] | None = None,
        steps: list[dict[str, Any]] | None = None,
        network_profile: dict[str, Any] | None = None,
        device_matrix: list[dict[str, str] | str] | None = None,
    ) -> PlaytestReport:
        """Play, wait, run optional action steps, collect output/probes/screenshots, then stop.

        ``seconds`` is waited in this process. Studio keeps simulating. Do not
        busy-wait inside execute_luau. The playtest camera is left alone;
        frame an edit-time shot with CaptureService instead.

        ``expect_contains`` and ``expect_absent`` are matched against the
        console delta. Empty strings are rejected before play starts.
        ``probes`` are Luau expressions run on Server or Client while the
        playtest is still going, before stop deletes that copy. Each probe
        is ``{"id", "expression", "datamodel"}`` and may set ``equals``.
        ``steps`` are ordered runtime actions (``wait``, ``wait_until``, ``luau``,
        ``walk_to``, ``press``, ``type_text``, ``click``, ``screenshot``, ``probe``)
        run during the playtest before final probes and screenshot.
        ``network_profile`` temporarily sets NetworkSettings latency/jitter/loss
        during play and resets it afterward. ``device_matrix`` captures client
        screenshots across up to 6 device presets before stopping.
        ``passed`` is true when every named check succeeded. It is null when
        the caller asked for no judgment (``forbid_errors`` false, both lists
        empty, and no probes/steps). Store the JSON form with ``evidence_record``.
        """
        contains = _needles(expect_contains, "expect_contains")
        absent = _needles(expect_absent, "expect_absent")
        step_specs = _step_specs(steps)
        step_probe_ids = {step["probe"]["id"] for step in step_specs if step["action"] == "probe"}
        probe_specs = _probe_specs(probes, reserved_ids=step_probe_ids)
        before = self.state()
        started = not before.playing
        net_applied = False
        if network_profile is not None:
            from rblx_mcp_server.luau_gen import network_sim_program
            from rblx_mcp_server.services.luau import LuauService

            LuauService(self.session).run_json(
                network_sim_program("set", **network_profile),
                datamodel="Edit",
                allow_unyielding=True,
            )
            net_applied = True
        if started:
            self.start()
        else:
            self.session.context.console_snapshot = self.console()
        shots: list[str] = []
        delta = ConsoleDelta(text="", reset=False)
        probe_rows: list[dict] = []
        probe_checks: list[CheckResult] = []
        step_notes: list[str] = []
        step_checks: list[CheckResult] = []
        try:
            if step_specs:
                step_rows, s_checks, s_shots, s_notes = self._run_steps(step_specs)
                probe_rows.extend(step_rows)
                probe_checks.extend(s_checks)
                shots.extend(s_shots)
                step_notes.extend(s_notes)
                step_checks.extend(c for c in s_checks if c.id.startswith("step."))
            if seconds > 0:
                self.sleep(seconds)
            if probe_specs:
                final_rows, final_checks = self._collect_probes(probe_specs)
                probe_rows.extend(final_rows)
                probe_checks.extend(final_checks)
            if device_matrix:
                from rblx_mcp_server.services.capture import CaptureService

                matrix_rows = CaptureService(self.session).device_matrix(device_matrix, datamodel="Client")
                for row in matrix_rows:
                    shots.extend(row.get("screenshots") or [])
                step_notes.append(f"device_matrix: {len(matrix_rows)} preset(s) captured")
            if screenshot:
                from rblx_mcp_server.services.capture import CaptureService

                shots.extend(CaptureService(self.session).screenshot())
            delta = self.console_since_snapshot()
        finally:
            stopped = False
            if stop:
                self.stop()
                stopped = True
            if net_applied:
                try:
                    from rblx_mcp_server.luau_gen import network_sim_program
                    from rblx_mcp_server.services.luau import LuauService

                    LuauService(self.session).run_json(
                        network_sim_program("reset"), datamodel="Edit", allow_unyielding=True
                    )
                except Exception:  # noqa: BLE001, S110 — best-effort network profile reset
                    pass
        after = self.state()
        checks, failures = _checks(delta, forbid_errors=forbid_errors, contains=contains, absent=absent)
        checks.extend(probe_checks)
        failures.extend(check.detail for check in probe_checks if not check.passed)
        judged = forbid_errors or bool(contains) or bool(absent) or bool(probe_specs) or bool(probe_checks) or bool(step_checks)
        passed = (not failures) if judged else None
        notes = [
            "start_stop_play runs a solo playtest. It does not start Team Test or a multi-client session.",
            "Runtime changes disappear when the playtest stops. Edit scripts only after stop.",
        ]
        notes.extend(step_notes)
        if delta.reset:
            notes.append(
                "Console snapshot did not match the later log. Checks used the full log from after the playtest."
            )
        return PlaytestReport(
            mode_before=before.mode,
            mode_after=after.mode,
            started=started,
            stopped=stopped,
            seconds=seconds,
            console=delta,
            screenshots=shots,
            passed=passed,
            failures=failures,
            checks=checks,
            probes=probe_rows,
            notes=notes,
        )

    def record(
        self,
        perform: Callable[[], None],
        *,
        storyboard: bool = False,
        storyboard_frames: int = 6,
    ) -> dict:
        """Record motion while ``perform`` runs. Client playtest only.

        Prefer a few screenshots unless the question is about movement over time.
        """
        self.start()
        self.session.call("video_capture", {"is_start": True}, datamodel="Client")
        try:
            perform()
        finally:
            result = self.session.call("video_capture", {"is_start": False}, datamodel="Client")
        payload = parse_video_capture(result.text)
        if storyboard and isinstance(payload, dict) and payload.get("file_path"):
            from rblx_mcp_server.services.capture import CaptureService

            try:
                sb = CaptureService(self.session).storyboard(
                    str(payload["file_path"]), frames=storyboard_frames
                )
                payload["storyboard_path"] = sb.get("storyboard_path")
            except Exception as exc:  # noqa: BLE001 — keep raw video result if ffmpeg is missing
                payload["storyboard_error"] = str(exc)
        return payload

    def _wait_until(self, predicate: Callable[[], bool], timeout: float, message: str) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(message)
            self.sleep(0.4)

    def _collect_probes(self, probes: list[dict]) -> tuple[list[dict], list[CheckResult]]:
        from rblx_mcp_server.services.luau import LuauService

        luau = LuauService(self.session)
        rows: list[dict] = []
        checks: list[CheckResult] = []
        for probe in probes:
            try:
                value = luau.query(probe["expression"], datamodel=probe["datamodel"])
            except Exception as exc:  # noqa: BLE001 — capture probe failures as failed checks
                rows.append(
                    {
                        "id": probe["id"],
                        "datamodel": probe["datamodel"],
                        "ok": False,
                        "value": None,
                        "error": str(exc),
                    }
                )
                checks.append(
                    CheckResult(
                        f"probe.{probe['id']}",
                        "probe",
                        probe["expression"],
                        False,
                        f"probe {probe['id']} failed: {exc}",
                    )
                )
                continue
            ok = True
            detail = f"probe {probe['id']} returned {value!r}"
            if probe["has_equals"] and value != probe["equals"]:
                ok = False
                detail = f"probe {probe['id']} returned {value!r}, expected {probe['equals']!r}"
            rows.append(
                {
                    "id": probe["id"],
                    "datamodel": probe["datamodel"],
                    "ok": ok,
                    "value": _jsonable(value),
                    "error": None,
                }
            )
            checks.append(CheckResult(f"probe.{probe['id']}", "probe", probe["expression"], ok, detail))
        return rows, checks

    def _run_steps(
        self, steps: list[dict[str, Any]]
    ) -> tuple[list[dict], list[CheckResult], list[str], list[str]]:
        from rblx_mcp_server.services.capture import CaptureService
        from rblx_mcp_server.services.input_sim import InputService
        from rblx_mcp_server.services.luau import LuauService

        probe_rows: list[dict] = []
        checks: list[CheckResult] = []
        shots: list[str] = []
        notes: list[str] = []
        inp = InputService(self.session)
        luau = LuauService(self.session)
        cap = CaptureService(self.session)

        for idx, step in enumerate(steps, start=1):
            action = step["action"]
            try:
                if action == "wait":
                    self.sleep(step["seconds"])
                    notes.append(f"step {idx}: wait {step['seconds']}s")
                elif action == "luau":
                    luau.run(
                        step["code"],
                        datamodel=step["datamodel"],
                        allow_unyielding=step["allow_unyielding"],
                    )
                    notes.append(f"step {idx}: luau ({step['datamodel']})")
                elif action == "walk_to":
                    inp.walk_to(
                        instance_path=step.get("instance_path"),
                        position=step.get("position"),
                        speed=step["speed"],
                    )
                    notes.append(f"step {idx}: walk_to")
                elif action == "press":
                    inp.press(
                        step["key"],
                        times=step["times"],
                        target=step.get("instance_path"),
                    )
                    notes.append(f"step {idx}: press {step['key']}")
                elif action == "type_text":
                    inp.type_text(step["text"], target=step.get("instance_path"))
                    notes.append(f"step {idx}: type_text")
                elif action == "click":
                    inp.click(
                        instance_path=step.get("instance_path"),
                        x=step.get("x"),
                        y=step.get("y"),
                        button=step["button"],
                    )
                    notes.append(f"step {idx}: click")
                elif action == "screenshot":
                    shots.extend(cap.screenshot())
                    notes.append(f"step {idx}: screenshot")
                elif action == "probe":
                    rows, p_checks = self._collect_probes([step["probe"]])
                    probe_rows.extend(rows)
                    checks.extend(p_checks)
                    notes.append(f"step {idx}: probe {step['probe']['id']}")
                elif action == "wait_until":
                    from rblx_mcp_server.errors import StudioError

                    deadline = time.monotonic() + step["timeout_s"]
                    poll_s = step["poll_ms"] / 1000.0
                    matched = False
                    last_val: Any = None
                    last_err: str | None = None
                    while True:
                        try:
                            last_val = luau.query(step["expression"], datamodel=step["datamodel"])
                            last_err = None
                            if step["has_equals"]:
                                matched = last_val == step["equals"]
                            else:
                                matched = bool(last_val)
                        except StudioError as exc:
                            last_err = str(exc)
                            matched = False
                        if matched or time.monotonic() >= deadline:
                            break
                        self.sleep(poll_s)
                    if matched:
                        detail = f"wait_until matched ({last_val!r})"
                    elif last_err:
                        detail = f"wait_until timed out after {step['timeout_s']}s (error={last_err})"
                    else:
                        detail = f"wait_until timed out after {step['timeout_s']}s (last={last_val!r})"
                    checks.append(CheckResult(f"step.{idx}", "probe", step["expression"], matched, detail))
                    notes.append(f"step {idx}: {detail}")
            except Exception as exc:  # noqa: BLE001 — record step failure and allow clean stop()
                detail = f"step {idx} ({action}) failed: {exc}"
                checks.append(CheckResult(f"step.{idx}", "probe", action, False, detail))
                notes.append(detail)
                break
        return probe_rows, checks, shots, notes


def _needles(items: list[str] | None, label: str) -> list[str]:
    if not items:
        return []
    cleaned: list[str] = []
    for item in items:
        if not isinstance(item, str) or item == "":
            raise ValueError(f"{label} entries must be non-empty strings")
        cleaned.append(item)
    return cleaned


def _checks(
    delta: ConsoleDelta,
    *,
    forbid_errors: bool,
    contains: list[str],
    absent: list[str],
) -> tuple[list[CheckResult], list[str]]:
    checks: list[CheckResult] = []
    failures: list[str] = []

    def add(check: CheckResult) -> None:
        checks.append(check)
        if not check.passed:
            failures.append(check.detail)

    if forbid_errors:
        ok = not delta.errors
        detail = "no output errors" if ok else f"{len(delta.errors)} output error(s)"
        add(CheckResult("output.error_free", "error_free", "", ok, detail))
    for index, needle in enumerate(contains, start=1):
        ok = needle in delta.text
        detail = f"output contained {needle!r}" if ok else f"output did not contain {needle!r}"
        add(CheckResult(f"output.contains.{index}", "contains", needle, ok, detail))
    for index, needle in enumerate(absent, start=1):
        ok = needle not in delta.text
        detail = f"output omitted {needle!r}" if ok else f"output contained forbidden {needle!r}"
        add(CheckResult(f"output.absent.{index}", "absent", needle, ok, detail))
    return checks, failures


def _probe_specs(items: list[dict] | None, *, reserved_ids: set[str] | None = None) -> list[dict]:
    if not items:
        return []
    cleaned: list[dict] = []
    seen: set[str] = set(reserved_ids or ())
    for index, item in enumerate(items, start=1):
        label = f"probes[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} must be an object")  # noqa: TRY004
        probe_id = item.get("id")
        expression = item.get("expression")
        datamodel = item.get("datamodel")
        if not isinstance(probe_id, str) or probe_id == "":
            raise ValueError(f"{label}.id must be a non-empty string")
        if probe_id in seen:
            raise ValueError(f"{label}.id duplicates {probe_id!r}")
        seen.add(probe_id)
        if not isinstance(expression, str) or expression == "" or "\n" in expression:
            raise ValueError(f"{label}.expression must be one single-line Luau expression")
        if datamodel not in ("Server", "Client"):
            raise ValueError(f"{label}.datamodel must be Server or Client")
        cleaned.append(
            {
                "id": probe_id,
                "expression": expression,
                "datamodel": datamodel,
                "equals": item.get("equals"),
                "has_equals": "equals" in item,
            }
        )
    return cleaned


def _step_specs(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not items:
        return []
    from rblx_mcp_server.keys import MOUSE_BUTTONS, require_key

    cleaned: list[dict[str, Any]] = []
    seen_probe_ids: set[str] = set()
    valid_actions = {"wait", "wait_until", "luau", "walk_to", "press", "type_text", "click", "screenshot", "probe"}
    for index, item in enumerate(items, start=1):
        label = f"steps[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} must be an object")  # noqa: TRY004
        action = item.get("action")
        if action not in valid_actions:
            raise ValueError(f"{label}.action must be one of {sorted(valid_actions)}, got {action!r}")
        if action == "wait":
            secs = item.get("seconds")
            if isinstance(secs, bool) or not isinstance(secs, (int, float)) or secs < 0 or secs > 60:
                raise ValueError(f"{label}.seconds must be a number between 0 and 60")
            cleaned.append({"action": "wait", "seconds": float(secs)})
        elif action == "wait_until":
            expr = item.get("expression")
            dm = item.get("datamodel", "Server")
            poll_ms = item.get("poll_ms", 250)
            timeout_s = item.get("timeout_s", 10.0)
            if not isinstance(expr, str) or not expr.strip() or "\n" in expr:
                raise ValueError(f"{label}.expression must be one single-line Luau expression")
            if dm not in ("Server", "Client"):
                raise ValueError(f"{label}.datamodel must be Server or Client")
            if isinstance(poll_ms, bool) or not isinstance(poll_ms, (int, float)) or poll_ms < 50 or poll_ms > 5000:
                raise ValueError(f"{label}.poll_ms must be between 50 and 5000")
            if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0 or timeout_s > 60:
                raise ValueError(f"{label}.timeout_s must be between 0 and 60")
            cleaned.append({
                "action": "wait_until",
                "expression": expr,
                "datamodel": dm,
                "equals": item.get("equals"),
                "has_equals": "equals" in item,
                "poll_ms": float(poll_ms),
                "timeout_s": float(timeout_s),
            })
        elif action == "luau":
            code = item.get("code")
            dm = item.get("datamodel", "Server")
            if not isinstance(code, str) or not code.strip():
                raise ValueError(f"{label}.code must be a non-empty string")
            if dm not in ("Server", "Client"):
                raise ValueError(f"{label}.datamodel must be Server or Client")
            cleaned.append({
                "action": "luau",
                "code": code,
                "datamodel": dm,
                "allow_unyielding": bool(item.get("allow_unyielding", False)),
            })
        elif action == "walk_to":
            pos = item.get("position")
            inst = item.get("instance_path")
            speed = item.get("speed", 1.0)
            if pos is None and not inst:
                raise ValueError(f"{label} requires instance_path or position")
            if pos is not None and (not isinstance(pos, (list, tuple)) or len(pos) != 3):
                raise ValueError(f"{label}.position must be [x, y, z]")
            if isinstance(speed, bool) or not isinstance(speed, (int, float)) or speed < 0.1 or speed > 10:
                raise ValueError(f"{label}.speed must be between 0.1 and 10")
            cleaned.append({
                "action": "walk_to",
                "instance_path": str(inst) if inst else None,
                "position": tuple(float(c) for c in pos) if pos is not None else None,
                "speed": float(speed),
            })
        elif action == "press":
            key = item.get("key")
            if not isinstance(key, str) or not key:
                raise ValueError(f"{label}.key must be a non-empty string")
            require_key(key)
            times = int(item.get("times", 1))
            if times < 1:
                raise ValueError(f"{label}.times must be at least 1")
            cleaned.append({
                "action": "press",
                "key": key,
                "times": times,
                "instance_path": str(item["instance_path"]) if item.get("instance_path") else None,
            })
        elif action == "type_text":
            text = item.get("text")
            if not isinstance(text, str):
                raise ValueError(f"{label}.text must be a string")
            cleaned.append({
                "action": "type_text",
                "text": text,
                "instance_path": str(item["instance_path"]) if item.get("instance_path") else None,
            })
        elif action == "click":
            inst = item.get("instance_path")
            x, y = item.get("x"), item.get("y")
            button = item.get("button", "left")
            if button not in MOUSE_BUTTONS:
                raise ValueError(f"{label}.button must be 'left' or 'right'")
            if not inst and (x is None or y is None):
                raise ValueError(f"{label} requires instance_path or both x and y")
            cleaned.append({
                "action": "click",
                "instance_path": str(inst) if inst else None,
                "x": x,
                "y": y,
                "button": button,
            })
        elif action == "screenshot":
            cleaned.append({"action": "screenshot"})
        elif action == "probe":
            probe = _probe_specs([item], reserved_ids=seen_probe_ids)[0]
            seen_probe_ids.add(probe["id"])
            cleaned.append({"action": "probe", "probe": probe})
    return cleaned


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
    except TypeError:
        return repr(value)
    return value
