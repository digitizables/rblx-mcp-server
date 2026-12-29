"""Keyboard, mouse, plugin GUI input, and character movement."""

from __future__ import annotations

from rblx_mcp_server.errors import EditError, ModeError
from rblx_mcp_server.keys import KEYBOARD_ACTIONS, MOUSE_ACTIONS, MOUSE_BUTTONS, require_key
from rblx_mcp_server.services.playtest import PlaytestService
from rblx_mcp_server.session import Session


class InputService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def press(
        self,
        key: str,
        *,
        times: int = 1,
        target: str | None = None,
        gap_ms: float = 30,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        require_key(key)
        if times < 1:
            raise EditError("times must be at least 1")
        if plugin_gui_id and target:
            raise EditError("instance_path (target) is not supported with plugin_gui_id.")
        actions: list[dict] = []
        for index in range(times):
            step: dict = {"action": "keyPress", "key_code": key}
            if target:
                step["instance_path"] = target
            actions.append(step)
            if index != times - 1:
                actions.append({"action": "wait", "wait_time_ms": gap_ms})
        return self._keyboard(actions, plugin_gui_id=plugin_gui_id, datamodel=datamodel)

    def type_text(
        self,
        text: str,
        *,
        target: str | None = None,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        if plugin_gui_id and target:
            raise EditError("instance_path (target) is not supported with plugin_gui_id.")
        step: dict = {"action": "textInput", "text_inputs": text}
        if target:
            step["instance_path"] = target
        return self._keyboard([step], plugin_gui_id=plugin_gui_id, datamodel=datamodel)

    def click(
        self,
        *,
        instance_path: str | None = None,
        x: float | None = None,
        y: float | None = None,
        button: str = "left",
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        if button not in MOUSE_BUTTONS:
            raise EditError("mouse button must be 'left' or 'right'")
        if plugin_gui_id and instance_path is not None:
            raise EditError("instance_path is not supported with plugin_gui_id; pass x and y.")
        if instance_path is None and (x is None or y is None):
            raise EditError("click needs an instance_path or both x and y")
        step: dict = {"action": "mouseButtonClick", "mouse_button": button}
        if instance_path:
            step["instance_path"] = instance_path
        else:
            step["x"] = x
            step["y"] = y
        return self._mouse([step], plugin_gui_id=plugin_gui_id, datamodel=datamodel)

    def move_to(
        self,
        *,
        instance_path: str | None = None,
        x: float | None = None,
        y: float | None = None,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        if plugin_gui_id and instance_path is not None:
            raise EditError("instance_path is not supported with plugin_gui_id; pass x and y.")
        if instance_path is None and (x is None or y is None):
            raise EditError("move_to needs an instance_path or both x and y")
        step: dict = {"action": "moveTo"}
        if instance_path:
            step["instance_path"] = instance_path
        else:
            step["x"] = x
            step["y"] = y
        return self._mouse([step], plugin_gui_id=plugin_gui_id, datamodel=datamodel)

    def scroll(
        self,
        direction: str = "down",
        *,
        steps: int = 1,
        instance_path: str | None = None,
        x: float | None = None,
        y: float | None = None,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        if direction not in ("up", "down"):
            raise EditError("scroll direction must be 'up' or 'down'")
        if steps < 1:
            raise EditError("steps must be at least 1")
        if plugin_gui_id and instance_path is not None:
            raise EditError("instance_path is not supported with plugin_gui_id; pass x and y.")
        action_name = "scrollUp" if direction == "up" else "scrollDown"
        actions: list[dict] = []
        for index in range(steps):
            step: dict = {"action": action_name}
            if index == 0:
                if instance_path:
                    step["instance_path"] = instance_path
                elif x is not None and y is not None:
                    step["x"] = x
                    step["y"] = y
            actions.append(step)
        return self._mouse(actions, plugin_gui_id=plugin_gui_id, datamodel=datamodel)

    def walk_to(
        self,
        *,
        instance_path: str | None = None,
        position: tuple[float, float, float] | None = None,
        speed: float = 1.0,
    ) -> str:
        if speed < 0.1 or speed > 10:
            raise EditError("speed must be between 0.1 and 10")
        if instance_path is None and position is None:
            raise EditError("walk_to needs an instance_path or a position")
        self._ensure_client()
        arguments: dict = {"speed_multiplier": speed}
        if instance_path:
            arguments["instance_path"] = instance_path
        if position:
            arguments["x"], arguments["y"], arguments["z"] = position
        result = self.session.call("character_navigation", arguments, datamodel="Client")
        return result.text

    def _keyboard(
        self,
        actions: list[dict],
        *,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        for action in actions:
            if action.get("action") not in KEYBOARD_ACTIONS:
                raise EditError(f"Unknown keyboard action {action.get('action')!r}")
            if action.get("action") == "wait":
                wait = action.get("wait_time_ms")
                if wait is None or not 0 <= float(wait) <= 10000:
                    raise EditError("wait_time_ms must be from 0 to 10000")
            if plugin_gui_id and action.get("instance_path"):
                raise EditError("instance_path is not supported with plugin_gui_id.")
        chosen_dm = self._resolve_input_datamodel(plugin_gui_id=plugin_gui_id, datamodel=datamodel)
        arguments: dict = {"actions": actions}
        if plugin_gui_id:
            arguments["plugin_gui_id"] = plugin_gui_id
        return self.session.call("user_keyboard_input", arguments, datamodel=chosen_dm).text

    def _mouse(
        self,
        actions: list[dict],
        *,
        plugin_gui_id: str | None = None,
        datamodel: str | None = None,
    ) -> str:
        for action in actions:
            if action.get("action") not in MOUSE_ACTIONS:
                raise EditError(f"Unknown mouse action {action.get('action')!r}")
            if plugin_gui_id and action.get("instance_path"):
                raise EditError("instance_path is not supported with plugin_gui_id.")
        chosen_dm = self._resolve_input_datamodel(plugin_gui_id=plugin_gui_id, datamodel=datamodel)
        arguments: dict = {"actions": actions}
        if plugin_gui_id:
            arguments["plugin_gui_id"] = plugin_gui_id
        return self.session.call("user_mouse_input", arguments, datamodel=chosen_dm).text

    def _resolve_input_datamodel(
        self,
        *,
        plugin_gui_id: str | None,
        datamodel: str | None,
    ) -> str:
        if plugin_gui_id:
            if datamodel is not None:
                if datamodel not in ("Client", "Edit"):
                    raise ModeError(f"Plugin GUI input only supports 'Client' or 'Edit', got {datamodel!r}.")
                return datamodel
            state = self.session.refresh_state(force=True)
            return "Client" if state.playing else "Edit"
        if datamodel == "Edit":
            return "Edit"
        self._ensure_client()
        return "Client"

    def _ensure_client(self) -> None:
        state = self.session.refresh_state(force=True)
        if not state.playing:
            raise ModeError("Input simulation runs on the Client datamodel. Start a playtest first, or use playtest.run().")
        if "Client" not in state.available and state.mode.lower() != "play":
            PlaytestService(self.session).start()
