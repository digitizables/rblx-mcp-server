"""Build small, yielding Luau programs for execute_luau.

execute_luau runs on Studio's main thread. A loop that creates instances and
never calls task.wait can freeze Studio and drop the MCP connection. Parenting
one huge subtree is itself one unyielding write, so each new instance is
parented on its own and the program waits once per chunk.
"""

from __future__ import annotations

import math
import re
from typing import Any

from rblx_mcp_server.errors import EditError

_ENUM = re.compile(r"^Enum\.[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_HELPERS = """
local HttpService = game:GetService("HttpService")

local function resolve(path)
    local current = game
    if path == nil or path == "" or path == "game" then
        return game
    end
    for _, segment in ipairs(string.split(path, ".")) do
        if segment ~= "game" and segment ~= "" then
            local child = current:FindFirstChild(segment)
            if child == nil and current == game then
                local ok, service = pcall(function()
                    return game:GetService(segment)
                end)
                if ok then
                    child = service
                end
            end
            if child == nil then
                return nil
            end
            current = child
        end
    end
    return current
end

local function encode(value, depth)
    depth = depth or 0
    if depth > 6 then
        return "<max-depth>"
    end
    local kind = typeof(value)
    if kind == "nil" or kind == "number" or kind == "boolean" or kind == "string" then
        return value
    elseif kind == "Vector3" then
        return { type = "Vector3", x = value.X, y = value.Y, z = value.Z }
    elseif kind == "Vector2" then
        return { type = "Vector2", x = value.X, y = value.Y }
    elseif kind == "Color3" then
        return { type = "Color3", r = value.R, g = value.G, b = value.B }
    elseif kind == "CFrame" then
        local p = value.Position
        return { type = "CFrame", x = p.X, y = p.Y, z = p.Z, components = { value:GetComponents() } }
    elseif kind == "UDim" then
        return { type = "UDim", scale = value.Scale, offset = value.Offset }
    elseif kind == "UDim2" then
        return {
            type = "UDim2",
            x_scale = value.X.Scale,
            x_offset = value.X.Offset,
            y_scale = value.Y.Scale,
            y_offset = value.Y.Offset,
        }
    elseif kind == "NumberRange" then
        return { type = "NumberRange", min = value.Min, max = value.Max }
    elseif kind == "BrickColor" then
        return { type = "BrickColor", name = value.Name }
    elseif kind == "EnumItem" then
        return tostring(value)
    elseif kind == "Instance" then
        return { type = "Instance", path = value:GetFullName(), className = value.ClassName }
    elseif kind == "table" then
        local out = {}
        for key, item in pairs(value) do
            out[tostring(key)] = encode(item, depth + 1)
        end
        return out
    end
    return tostring(value)
end
""".strip()


def luau_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\0", "\\0")
    )
    return f'"{escaped}"'


def luau_literal(value: Any) -> str:
    """Encode a Python value as a Luau literal. Strings are always quoted."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "nil"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EditError("Luau literals cannot be NaN or infinity")
        return repr(value)
    if isinstance(value, str):
        if _ENUM.match(value):
            return value
        return luau_string(value)
    if isinstance(value, dict):
        kind = value.get("type")
        if kind is None:
            if "enum" in value and "name" in value:
                enum_value = f"Enum.{value['enum']}.{value['name']}"
                if not _ENUM.match(enum_value):
                    raise EditError(f"Enum value must look like Enum.Material.Plastic, got {enum_value!r}")
                return enum_value
            if "position" in value:
                kind = "CFrame"
            elif {"x", "y", "z"}.issubset(value) and not ({"r", "g", "b"}.issubset(value)):
                kind = "Vector3"
            elif {"x", "y"}.issubset(value) and len(value) == 2:
                kind = "Vector2"
            elif {"r", "g", "b"}.issubset(value):
                kind = "Color3"
        if kind == "Vector3":
            return "Vector3.new({x}, {y}, {z})".format(**_xyz(value))
        if kind == "Vector2":
            return "Vector2.new({x}, {y})".format(x=_num_literal(value, "x"), y=_num_literal(value, "y"))
        if kind == "Color3":
            scale = value.get("scale")
            r, g, b = _num(value, "r"), _num(value, "g"), _num(value, "b")
            r_lit, g_lit, b_lit = _format_number(r), _format_number(g), _format_number(b)
            if scale == "unit":
                return f"Color3.new({r_lit}, {g_lit}, {b_lit})"
            if scale == "rgb":
                return f"Color3.fromRGB({r_lit}, {g_lit}, {b_lit})"
            # No explicit scale: 0..1 values use Color3.new, values > 1 use Color3.fromRGB.
            if all(0.0 <= c <= 1.0 for c in (r, g, b)):
                return f"Color3.new({r_lit}, {g_lit}, {b_lit})"
            return f"Color3.fromRGB({r_lit}, {g_lit}, {b_lit})"
        if kind == "CFrame":
            if "components" in value:
                components = value["components"]
                if not isinstance(components, (list, tuple)) or len(components) != 12:
                    raise EditError("CFrame components must be 12 numbers")
                inner = ", ".join(_format_number(item) for item in components)
                return f"CFrame.new({inner})"
            pos_src = value["position"] if isinstance(value.get("position"), dict) else value
            px, py, pz = _num_literal(pos_src, "x"), _num_literal(pos_src, "y"), _num_literal(pos_src, "z")
            if "look_at" in value:
                look = value["look_at"]
                if not isinstance(look, dict):
                    raise EditError("CFrame look_at must be a {x, y, z} object")
                lx, ly, lz = _num_literal(look, "x"), _num_literal(look, "y"), _num_literal(look, "z")
                return f"CFrame.lookAt(Vector3.new({px}, {py}, {pz}), Vector3.new({lx}, {ly}, {lz}))"
            base = f"CFrame.new({px}, {py}, {pz})"
            if "angles_deg" in value:
                angles = value["angles_deg"]
                if isinstance(angles, dict):
                    ax, ay, az = _num_literal(angles, "x"), _num_literal(angles, "y"), _num_literal(angles, "z")
                elif isinstance(angles, (list, tuple)) and len(angles) == 3:
                    ax, ay, az = (_format_number(item) for item in angles)
                else:
                    raise EditError("CFrame angles_deg must be {x, y, z} or a 3-element array")
                return f"({base} * CFrame.Angles(math.rad({ax}), math.rad({ay}), math.rad({az})))"
            return base
        if kind == "UDim":
            return "UDim.new({s}, {o})".format(s=_num_literal(value, "scale"), o=_num_literal(value, "offset"))
        if kind == "UDim2":
            return "UDim2.new({xs}, {xo}, {ys}, {yo})".format(
                xs=_num_literal(value, "x_scale"),
                xo=_num_literal(value, "x_offset"),
                ys=_num_literal(value, "y_scale"),
                yo=_num_literal(value, "y_offset"),
            )
        if kind == "NumberRange":
            lo = _num_literal(value, "min")
            hi = _num_literal(value, "max") if "max" in value else lo
            return f"NumberRange.new({lo}, {hi})"
        if kind == "NumberSequence":
            keypoints = value.get("keypoints")
            if not isinstance(keypoints, list) or len(keypoints) < 2:
                raise EditError("NumberSequence needs at least 2 keypoints")
            parts = []
            for kp in keypoints:
                if not isinstance(kp, dict):
                    raise EditError("NumberSequence keypoint must be an object")
                t = _num_literal(kp, "time")
                v = _num_literal(kp, "value")
                if "envelope" in kp:
                    e = _num_literal(kp, "envelope")
                    parts.append(f"NumberSequenceKeypoint.new({t}, {v}, {e})")
                else:
                    parts.append(f"NumberSequenceKeypoint.new({t}, {v})")
            return "NumberSequence.new({ " + ", ".join(parts) + " })"
        if kind == "ColorSequence":
            keypoints = value.get("keypoints")
            if not isinstance(keypoints, list) or len(keypoints) < 2:
                raise EditError("ColorSequence needs at least 2 keypoints")
            parts = []
            for kp in keypoints:
                if not isinstance(kp, dict) or not isinstance(kp.get("color"), dict):
                    raise EditError("ColorSequence keypoint must have time and color object")
                t = _num_literal(kp, "time")
                c = luau_literal({"type": "Color3", **kp["color"]})
                parts.append(f"ColorSequenceKeypoint.new({t}, {c})")
            return "ColorSequence.new({ " + ", ".join(parts) + " })"
        if kind == "BrickColor":
            return f"BrickColor.new({luau_string(str(value.get('name', '')))})"
        if kind == "Enum":
            enum_value = str(value.get("value", ""))
            if not _ENUM.match(enum_value):
                raise EditError(f"Enum value must look like Enum.Material.Plastic, got {enum_value!r}")
            return enum_value
        raise EditError(
            f"Unsupported Luau value type {kind!r}. Use a primitive or Vector3, Vector2, Color3, CFrame, "
            "UDim, UDim2, NumberRange, NumberSequence, ColorSequence, BrickColor, or Enum."
        )
    raise EditError(f"Cannot encode {type(value).__name__} as a Luau literal")


_LONG_BRACKET = re.compile(r"\[(=*)\[")
_TOKEN = re.compile(r"Instance\s*\.\s*new\b|\b(?:for|while|repeat|until|function|if|do|end)\b")


def _strip_strings_and_comments(code: str) -> str:
    """Blank out comments and string literals so keywords inside them are not read as code."""
    out: list[str] = []
    i, n = 0, len(code)
    while i < n:
        if code.startswith("--", i):
            match = _LONG_BRACKET.match(code, i + 2)
            if match:
                close = "]" + match.group(1) + "]"
                end = code.find(close, match.end())
                i = n if end < 0 else end + len(close)
            else:
                end = code.find("\n", i)
                i = n if end < 0 else end
            out.append(" ")
            continue
        match = _LONG_BRACKET.match(code, i)
        if match:
            close = "]" + match.group(1) + "]"
            end = code.find(close, match.end())
            i = n if end < 0 else end + len(close)
            out.append(' "" ')
            continue
        char = code[i]
        if char in "\"'`":
            j = i + 1
            while j < n and code[j] != char and code[j] != "\n":
                j += 2 if code[j] == "\\" else 1
            i = j + 1
            out.append(' "" ')
            continue
        out.append(char)
        i += 1
    return "".join(out)


_NUMERIC_FOR = re.compile(r"^\s*\w+\s*=\s*(-?\d+)\s*,\s*(-?\d+)\s*(?:,\s*(-?\d+)\s*)?$")
_LITERAL_FOR = re.compile(r"^\s*[\w\s,]+\bin\s*\{(.*)\}\s*$", re.DOTALL)
_DO = re.compile(r"\bdo\b")
# Instances a run of nested fixed-size loops may create before it counts as bulk work.
BOUNDED_CREATES = 64


def _loop_count(header: str) -> int | None:
    """Iterations of a for loop whose size is written in the code, or None when it is not.

    Covers `for i = 1, 4` (literal bounds) and `for _, x in { a, b, c }` (a literal table).
    """
    numeric = _NUMERIC_FOR.match(header)
    if numeric:
        start, stop = int(numeric.group(1)), int(numeric.group(2))
        step = int(numeric.group(3) or 1)
        if step == 0:
            return None
        return max(0, (stop - start) // step + 1)
    literal = _LITERAL_FOR.match(header)
    if literal:
        body, depth, items, seen = literal.group(1), 0, 0, False
        for char in body:
            if char in "{([":
                depth += 1
            elif char in "})]":
                depth -= 1
            elif char == "," and depth == 0:
                items += 1
                seen = False
                continue
            if not char.isspace():
                seen = True
        return items + (1 if seen else 0)
    return None


def _creates_in_loop(code: str, *, _stripped: str | None = None) -> bool:
    """True when an Instance.new sits inside a loop body that may run many times.

    A loop with an unknown size counts as bulk. Loops whose size is written in the code (literal
    bounds or a literal table) only count once their nested sizes multiply past BOUNDED_CREATES, so
    `for _, name in { "Blocks", "Wells" } do Instance.new("Folder") end` is not flagged.
    """
    stripped = _stripped if _stripped is not None else _strip_strings_and_comments(code)
    stack: list[tuple[str, int | None]] = []
    loop_do_pending = 0
    for match in _TOKEN.finditer(stripped):
        word = match.group(0)
        if word.startswith("Instance"):
            loops = [size for kind, size in stack if kind == "loop"]
            if any(size is None for size in loops):
                return True
            product = 1
            for size in loops:
                product *= size or 1
            if loops and product > BOUNDED_CREATES:
                return True
        elif word == "for":
            do = _DO.search(stripped, match.end())
            header = stripped[match.end() : do.start()] if do else ""
            stack.append(("loop", _loop_count(header)))
            loop_do_pending += 1
        elif word == "while":
            stack.append(("loop", None))
            loop_do_pending += 1
        elif word == "do":
            # The do of a for or while belongs to that loop; a bare do opens its own block.
            if loop_do_pending:
                loop_do_pending -= 1
            else:
                stack.append(("do", None))
        elif word == "repeat":
            stack.append(("loop", None))
        elif word == "until":
            if stack:
                stack.pop()
        elif word in ("function", "if"):
            stack.append((word, None))
        elif word == "end" and stack:
            stack.pop()
    return False


def yield_risk(code: str) -> str | None:
    """Return a warning when the snippet matches the freeze pattern from the tool docs.

    A local guess, not Studio's guard: a while loop with no task.wait, or Instance.new inside a loop
    body with no task.wait. Instance.new outside every loop is fine, so a few one-off parts next to a
    loop that only sets properties no longer trips it.
    """
    stripped = _strip_strings_and_comments(code)
    has_wait = re.search(r"\btask\s*\.\s*wait\b", stripped) is not None
    has_while = re.search(r"\bwhile\b", stripped) is not None
    if has_while and not has_wait:
        return (
            "This while-loop never calls task.wait(). execute_luau runs on Studio's main thread "
            "until it yields, and a spin loop freezes Studio and can drop the MCP connection."
        )
    if not has_wait and _creates_in_loop(code, _stripped=stripped):
        return (
            "This loop creates instances without task.wait(). Split the work into chunks, "
            "parent each chunk's instances one at a time, and call task.wait() once per chunk."
        )
    return None


def property_reader(path: str, names: list[str]) -> str:
    if not names:
        raise EditError("read_properties needs at least one property name")
    for name in names:
        if not _IDENT.match(name):
            raise EditError(f"Property name {name!r} is not an identifier")
    listed = ", ".join(luau_string(name) for name in names)
    return f"""
{_HELPERS}
local inst = resolve({luau_string(path)})
if inst == nil then
    return HttpService:JSONEncode({{ ok = false, error = "missing instance" }})
end
local names = {{ {listed} }}
local properties = {{}}
for _, name in ipairs(names) do
    local ok, value = pcall(function()
        return inst[name]
    end)
    if ok then
        properties[name] = encode(value, 0)
    else
        properties[name] = {{ type = "error", message = tostring(value) }}
    end
end
return HttpService:JSONEncode({{ ok = true, path = inst:GetFullName(), properties = properties }})
""".strip()


def ensure_folders(path_segments: list[str]) -> str:
    """Create missing Folder instances under an existing service. Does not create services."""
    if not path_segments:
        raise EditError("Cannot create folders for an empty path")
    listed = ", ".join(luau_string(segment) for segment in path_segments)
    return f"""
{_HELPERS}
local segments = {{ {listed} }}
local current = game
for _, name in ipairs(segments) do
    local child = current:FindFirstChild(name)
    if child == nil and current == game then
        local ok, service = pcall(function()
            return game:GetService(name)
        end)
        if ok and service ~= nil then
            child = service
        end
    end
    if child == nil then
        if current == game then
            error("No service named " .. name)
        end
        child = Instance.new("Folder")
        child.Name = name
        child.Parent = current
    end
    current = child
end
return current:GetFullName()
""".strip()


def wrap_undo_recording(body: str, recording_name: str | None) -> str:
    """Wrap a Luau snippet in a Studio ChangeHistoryService recording when requested.

    Degrades gracefully if TryBeginRecording is unavailable or returns nil (for example
    during a playtest or when another recording is active).
    """
    if not recording_name:
        return body
    label = luau_string(recording_name)
    return f"""
local __chs = game:GetService("ChangeHistoryService")
local __rec = nil
local __rec_ok, __rec_id = pcall(function()
    return __chs:TryBeginRecording({label}, {label})
end)
if __rec_ok then
    __rec = __rec_id
end
local function __rblxmcp_body()
{body}
end
local __packed = table.pack(xpcall(__rblxmcp_body, debug.traceback))
local __ok = __packed[1]
if __rec ~= nil then
    pcall(function()
        __chs:FinishRecording(
            __rec,
            __ok and Enum.FinishRecordingOperation.Commit or Enum.FinishRecordingOperation.Cancel
        )
    end)
end
if not __ok then
    error(__packed[2], 0)
end
return table.unpack(__packed, 2, __packed.n)
""".strip()


def destroy_instance(target: str, *, undo_name: str | None = None) -> str:
    """Destroy one non-service instance using the shared resolve() helper."""
    body = f"""
{_HELPERS}
local inst = resolve({luau_string(target)})
if inst == nil then
    return HttpService:JSONEncode({{ ok = false, error = "missing" }})
end
if inst == game or inst.Parent == game then
    return HttpService:JSONEncode({{ ok = false, error = "refusing to destroy a service" }})
end
local full = inst:GetFullName()
inst:Destroy()
return HttpService:JSONEncode({{ ok = true, path = full }})
""".strip()
    return wrap_undo_recording(body, undo_name)


def apply_chunk(
    specs: list[dict[str, Any]],
    *,
    chunk_size: int = 50,
    undo_name: str | None = None,
) -> str:
    """One yielding program that creates or updates a batch of instances.

    Each spec is ``{"parent", "name", "class_name", "properties", "attributes", "tags"}``.
    ``parent`` is a tree path without the ``game.`` prefix, or ``"Workspace"``.
    Yields with ``task.wait()`` every ``chunk_size`` instances and once at the end.
    """
    if not specs:
        raise EditError("apply_chunk needs at least one instance")
    if chunk_size < 1:
        raise EditError("chunk_size must be at least 1")
    rendered = ",\n".join(_spec_table(spec) for spec in specs)
    body = f"""
{_HELPERS}
local function apply(spec)
    local parent = resolve(spec.parent)
    if parent == nil then
        error("missing parent " .. tostring(spec.parent))
    end
    local inst = parent:FindFirstChild(spec.name)
    local created = false
    if inst == nil then
        inst = Instance.new(spec.className)
        inst.Name = spec.name
        created = true
    elseif inst.ClassName ~= spec.className then
        error(inst:GetFullName() .. " is a " .. inst.ClassName .. ", not a " .. spec.className)
    end
    for key, value in pairs(spec.properties) do
        inst[key] = value
    end
    for key, value in pairs(spec.attributes) do
        inst:SetAttribute(key, value)
    end
    for _, tag in ipairs(spec.tags) do
        inst:AddTag(tag)
    end
    if created then
        inst.Parent = parent
    end
    return inst:GetFullName()
end
local specs = {{
{rendered}
}}
local made = {{}}
for idx, spec in ipairs(specs) do
    table.insert(made, apply(spec))
    if idx % {int(chunk_size)} == 0 then
        task.wait()
    end
end
task.wait()
return HttpService:JSONEncode({{ ok = true, paths = made }})
""".strip()
    return wrap_undo_recording(body, undo_name)


_CAMERA_ANGLES: dict[str, tuple[float, float, float]] = {
    "isometric": (1.0, 0.7, 1.0),
    "front": (0.0, 0.15, -1.0),
    "back": (0.0, 0.15, 1.0),
    "left": (-1.0, 0.15, 0.0),
    "right": (1.0, 0.15, 0.0),
    "top": (0.0, 1.0, 0.01),
}
_STATEMENT_HEAD = re.compile(r"^\s*(?:local|for|while|repeat|if|do|return|function)\b")


def json_query(expression: str) -> str:
    """Wrap a Luau expression so the tool result is JSON text."""
    if "\n" in expression:
        raise EditError("json_query takes a single expression. Use run() for statements.")
    return f"""
{_HELPERS}
local function __run()
    return ({expression})
end
local ok, value = xpcall(__run, debug.traceback)
if not ok then
    return HttpService:JSONEncode({{ ok = false, error = tostring(value) }})
end
return HttpService:JSONEncode({{ ok = true, value = encode(value, 0) }})
""".strip()


def json_exec(code: str) -> str:
    """Run a Luau expression or block and JSON-encode the returned value(s)."""
    stripped = code.strip()
    if not stripped:
        raise EditError("code must not be empty")
    if "\n" not in stripped and ";" not in stripped and not _STATEMENT_HEAD.match(stripped):
        return json_query(stripped)
    return f"""
{_HELPERS}
local function __run()
{code}
end
local __packed = table.pack(xpcall(__run, debug.traceback))
if not __packed[1] then
    return HttpService:JSONEncode({{ ok = false, error = tostring(__packed[2]) }})
end
if __packed.n <= 1 then
    return HttpService:JSONEncode({{ ok = true, value = nil }})
elseif __packed.n == 2 then
    return HttpService:JSONEncode({{ ok = true, value = encode(__packed[2], 0) }})
end
local __values = {{}}
for i = 2, __packed.n do
    table.insert(__values, encode(__packed[i], 0))
end
return HttpService:JSONEncode({{ ok = true, values = __values }})
""".strip()


def focus_camera_query(target: str, *, angle: str = "isometric", distance_scale: float = 1.6) -> str:
    """Build Luau that computes camera position and look_at to frame an instance."""
    if not target:
        raise EditError("focus_path must not be empty")
    if angle not in _CAMERA_ANGLES:
        raise EditError(f"angle must be one of {sorted(_CAMERA_ANGLES)}, got {angle!r}")
    scale = _finite(distance_scale)
    if scale <= 0:
        raise EditError("distance_scale must be positive")
    dx, dy, dz = _CAMERA_ANGLES[angle]
    return f"""
{_HELPERS}
local inst = resolve({luau_string(target)})
if inst == nil then
    return HttpService:JSONEncode({{ ok = false, error = "instance not found: " .. {luau_string(target)} }})
end
local center, size
if inst:IsA("Model") then
    local cf, sz = inst:GetBoundingBox()
    center, size = cf.Position, sz
elseif inst:IsA("BasePart") then
    center, size = inst.Position, inst.Size
else
    local minX, minY, minZ = math.huge, math.huge, math.huge
    local maxX, maxY, maxZ = -math.huge, -math.huge, -math.huge
    local count = 0
    for _, desc in ipairs(inst:GetDescendants()) do
        if desc:IsA("BasePart") then
            count += 1
            local p = desc.Position
            local half = desc.Size * 0.5
            minX = math.min(minX, p.X - half.X)
            minY = math.min(minY, p.Y - half.Y)
            minZ = math.min(minZ, p.Z - half.Z)
            maxX = math.max(maxX, p.X + half.X)
            maxY = math.max(maxY, p.Y + half.Y)
            maxZ = math.max(maxZ, p.Z + half.Z)
        end
    end
    if count == 0 then
        return HttpService:JSONEncode({{ ok = false, error = "no BasePart or Model bounds under " .. inst:GetFullName() }})
    end
    local lo = Vector3.new(minX, minY, minZ)
    local hi = Vector3.new(maxX, maxY, maxZ)
    center = (lo + hi) * 0.5
    size = hi - lo
end
local extent = math.max(size.X, size.Y, size.Z, 2)
local dist = math.max(extent * {scale}, 4)
local dir = Vector3.new({dx}, {dy}, {dz}).Unit
local pos = center + dir * dist
return HttpService:JSONEncode({{
    ok = true,
    path = inst:GetFullName(),
    className = inst.ClassName,
    position = {{ pos.X, pos.Y, pos.Z }},
    look_at = {{ center.X, center.Y, center.Z }},
    center = {{ center.X, center.Y, center.Z }},
    size = {{ size.X, size.Y, size.Z }},
}})
""".strip()


def scene_query_program(
    root: str = "Workspace",
    *,
    class_name: str | None = None,
    tag: str | None = None,
    name_contains: str | None = None,
    properties: list[str] | None = None,
    include_spatial: bool = True,
    limit: int = 50,
) -> str:
    """Build Luau that filters descendants under ``root`` and returns spatial/UI/property telemetry."""
    if limit < 1 or limit > 200:
        raise EditError("limit must be from 1 to 200")
    prop_names = list(properties or [])
    for name in prop_names:
        if not _IDENT.match(name):
            raise EditError(f"Property name {name!r} is not an identifier")
    if class_name is not None and not _IDENT.match(class_name):
        raise EditError(f"class_name {class_name!r} is not a Luau identifier")
    prop_list = ", ".join(luau_string(name) for name in prop_names)
    cls_lit = luau_string(class_name) if class_name else "nil"
    tag_lit = luau_string(tag) if tag else "nil"
    needle_lit = luau_string(name_contains.lower()) if name_contains else "nil"
    spatial_flag = "true" if include_spatial else "false"
    return f"""
{_HELPERS}
local function round3(n)
    return math.floor(n * 1000 + 0.5) / 1000
end
local function vec3_arr(v)
    return {{ round3(v.X), round3(v.Y), round3(v.Z) }}
end
local root = resolve({luau_string(root)})
if root == nil then
    return HttpService:JSONEncode({{ ok = false, error = "root not found: " .. {luau_string(root)} }})
end
local classFilter = {cls_lit}
local tagFilter = {tag_lit}
local nameNeedle = {needle_lit}
local propNames = {{ {prop_list} }}
local includeSpatial = {spatial_flag}
local limit = {int(limit)}
local items = {{}}
local matched = 0
local truncated = false
for _, desc in ipairs(root:GetDescendants()) do
    local okClass = classFilter == nil or desc:IsA(classFilter)
    local okTag = okClass and (tagFilter == nil or desc:HasTag(tagFilter))
    local okName = okTag and (nameNeedle == nil or string.find(string.lower(desc.Name), nameNeedle, 1, true) ~= nil)
    if okName then
        matched += 1
        if #items < limit then
            local row = {{
                path = desc:GetFullName(),
                name = desc.Name,
                className = desc.ClassName,
            }}
            local tags = desc:GetTags()
            if #tags > 0 then
                row.tags = tags
            end
            local attrs = desc:GetAttributes()
            if next(attrs) ~= nil then
                row.attributes = encode(attrs, 0)
            end
            if includeSpatial then
                if desc:IsA("BasePart") then
                    row.spatial = {{
                        position = vec3_arr(desc.Position),
                        size = vec3_arr(desc.Size),
                        anchored = desc.Anchored,
                        can_collide = desc.CanCollide,
                    }}
                elseif desc:IsA("Model") then
                    local okBox, cf, sz = pcall(function()
                        return desc:GetBoundingBox()
                    end)
                    if okBox and cf and sz then
                        row.spatial = {{
                            position = vec3_arr(cf.Position),
                            size = vec3_arr(sz),
                        }}
                    end
                elseif desc:IsA("GuiObject") then
                    local ap = desc.AbsolutePosition
                    local as = desc.AbsoluteSize
                    local guiInfo = {{
                        abs_position = {{ round3(ap.X), round3(ap.Y) }},
                        abs_size = {{ round3(as.X), round3(as.Y) }},
                        visible = desc.Visible,
                        z_index = desc.ZIndex,
                        zero_size = (as.X <= 0 or as.Y <= 0),
                    }}
                    local screenGui = desc:FindFirstAncestorWhichIsA("ScreenGui")
                    if screenGui ~= nil then
                        local vp = screenGui.AbsoluteSize
                        if vp.X > 0 and vp.Y > 0 then
                            guiInfo.off_screen = (ap.X + as.X <= 0 or ap.Y + as.Y <= 0 or ap.X >= vp.X or ap.Y >= vp.Y)
                        end
                    end
                    if desc:IsA("TextLabel") or desc:IsA("TextButton") or desc:IsA("TextBox") then
                        local txt = desc.Text
                        if #txt > 120 then
                            txt = string.sub(txt, 1, 120) .. "…"
                        end
                        guiInfo.text = txt
                    end
                    row.gui = guiInfo
                end
            end
            if #propNames > 0 then
                local props = {{}}
                for _, propName in ipairs(propNames) do
                    local okProp, val = pcall(function()
                        return desc[propName]
                    end)
                    if okProp then
                        props[propName] = encode(val, 0)
                    else
                        props[propName] = {{ type = "error", message = tostring(val) }}
                    end
                end
                row.properties = props
            end
            table.insert(items, row)
        else
            truncated = true
        end
    end
end
return HttpService:JSONEncode({{
    ok = true,
    root = root:GetFullName(),
    matched = matched,
    returned = #items,
    truncated = truncated,
    items = items,
}})
""".strip()


_DEPRECATED_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![.\w:])wait\s*\("), "Deprecated global wait(); prefer task.wait()."),
    (re.compile(r"(?<![.\w:])spawn\s*\("), "Deprecated global spawn(); prefer task.spawn()."),
    (re.compile(r"(?<![.\w:])delay\s*\("), "Deprecated global delay(); prefer task.delay()."),
    (re.compile(r"(?<![.\w])LoadLibrary\s*\("), "Removed LoadLibrary(); replace with ModuleScripts or modern APIs."),
    (re.compile(r"\bBodyVelocity\b"), "Legacy BodyVelocity; consider LinearVelocity."),
    (re.compile(r"\bBodyPosition\b"), "Legacy BodyPosition; consider AlignPosition."),
    (re.compile(r"\bBodyGyro\b"), "Legacy BodyGyro; consider AlignOrientation."),
)
_LEGACY_MOVER_INST_RE = re.compile(
    r"""Instance\s*\.\s*new\s*\(\s*["'](BodyVelocity|BodyPosition|BodyGyro)["']"""
)


def lint_luau_source(source: str) -> list[str]:
    """Return non-blocking static warnings for deprecated Luau globals and legacy body movers."""
    stripped = _strip_strings_and_comments(source)
    warnings: list[str] = []
    for pattern, message in _DEPRECATED_RULES:
        if pattern.search(stripped):
            warnings.append(message)
    comment_free = re.sub(r"--[^\n]*", "", source)
    for match in _LEGACY_MOVER_INST_RE.finditer(comment_free):
        cls = match.group(1)
        replacement = {
            "BodyVelocity": "LinearVelocity",
            "BodyPosition": "AlignPosition",
            "BodyGyro": "AlignOrientation",
        }[cls]
        msg = f"Legacy {cls}; consider {replacement}."
        if msg not in warnings:
            warnings.append(msg)
    return warnings


def memory_breakdown_program(tags: list[str] | None = None) -> str:
    """Build Luau that reads per-tag Stats memory usage across Enum.DeveloperMemoryTag."""
    tag_list = ", ".join(luau_string(str(tag)) for tag in (tags or []))
    return f"""
local HttpService = game:GetService("HttpService")
local Stats = game:GetService("Stats")
if not Stats.MemoryTrackingEnabled then
    return HttpService:JSONEncode({{ ok = false, error = "MemoryTrackingEnabled is false on this peer" }})
end
local requested = {{ {tag_list} }}
local wanted = nil
if #requested > 0 then
    wanted = {{}}
    for _, name in ipairs(requested) do
        wanted[name] = true
    end
end
local categories = {{}}
local known = {{}}
for _, item in ipairs(Enum.DeveloperMemoryTag:GetEnumItems()) do
    known[item.Name] = true
    if wanted == nil or wanted[item.Name] then
        local ok, mb = pcall(function()
            return Stats:GetMemoryUsageMbForTag(item)
        end)
        categories[item.Name] = ok and mb or 0
    end
end
local unknownTags = {{}}
if wanted ~= nil then
    for name in pairs(wanted) do
        if not known[name] then
            table.insert(unknownTags, name)
            categories[name] = 0
        end
    end
end
return HttpService:JSONEncode({{
    ok = true,
    memory_tracking_enabled = true,
    total_mb = Stats:GetTotalMemoryUsageMb(),
    categories = categories,
    unknown_tags = unknownTags,
}})
""".strip()


_SCENE_MODES = (
    "instance_composition",
    "script_memory",
    "unparented_instances",
    "triangle_composition",
    "animation_memory",
    "audio_memory",
)


def scene_analysis_program(mode: str = "all", *, top_n: int = 10) -> str:
    """Build Luau that queries SceneAnalysisService cost breakdown modes."""
    valid = {"all", *_SCENE_MODES}
    if mode not in valid:
        raise EditError(f"mode must be one of {sorted(valid)}, not {mode!r}")
    if top_n < 1 or top_n > 100:
        raise EditError("top_n must be from 1 to 100")
    selected = list(_SCENE_MODES) if mode == "all" else [mode]
    method_map = {
        "instance_composition": "GetInstanceCompositionAsync",
        "script_memory": "GetScriptMemoryAsync",
        "unparented_instances": "GetUnparentedInstancesAsync",
        "triangle_composition": "GetTriangleCompositionAsync",
        "animation_memory": "GetAnimationMemoryAsync",
        "audio_memory": "GetAudioMemoryAsync",
    }
    entries = ", ".join(f"{{ name = {luau_string(k)}, method = {luau_string(method_map[k])} }}" for k in selected)
    return f"""
local HttpService = game:GetService("HttpService")
local okSvc, svc = pcall(function()
    return game:GetService("SceneAnalysisService")
end)
if not okSvc or svc == nil then
    return HttpService:JSONEncode({{ ok = false, error = "SceneAnalysisService unavailable: " .. tostring(svc) }})
end
local topN = {int(top_n)}
local function flatten(node, depth, out)
    if type(node) ~= "table" or depth > 8 then
        return
    end
    local size = node.Size
    if type(size) == "number" or type(node.Sizes) == "table" then
        table.insert(out, {{
            name = node.Name or "<unnamed>",
            size = size,
            sizes = node.Sizes,
            asset_id = node.AssetId,
            depth = depth,
        }})
    end
    if type(node.Children) == "table" then
        for _, child in ipairs(node.Children) do
            flatten(child, depth + 1, out)
        end
    end
end
local modes = {{ {entries} }}
local results = {{}}
for _, spec in ipairs(modes) do
    local okCall, data = pcall(function()
        return svc[spec.method](svc)
    end)
    if not okCall then
        local msg = tostring(data)
        if string.find(msg, "not enabled", 1, true) then
            return HttpService:JSONEncode({{
                ok = false,
                beta_required = true,
                error = "SceneAnalysisService is not enabled. Enable Scene Analysis in Studio Beta Features and restart Studio.",
            }})
        end
        results[spec.name] = {{ ok = false, error = msg }}
    else
        local flat = {{}}
        flatten(data, 0, flat)
        table.sort(flat, function(a, b)
            local sa = tonumber(a.size) or (type(a.sizes) == "table" and tonumber(a.sizes.Triangles or a.sizes.Memory) or 0) or 0
            local sb = tonumber(b.size) or (type(b.sizes) == "table" and tonumber(b.sizes.Triangles or b.sizes.Memory) or 0) or 0
            return sa > sb
        end)
        local trimmed = {{}}
        for i = 1, math.min(#flat, topN) do
            table.insert(trimmed, flat[i])
        end
        results[spec.name] = {{ ok = true, total_entries = #flat, top = trimmed }}
    end
end
return HttpService:JSONEncode({{ ok = true, mode = {luau_string(mode)}, results = results }})
""".strip()


def spatial_audit_program(root: str = "Workspace", *, limit: int = 50) -> str:
    """Build Luau that audits floating unanchored parts, coincident/overlapping parts, empty meshes, and bad GUIs."""
    if limit < 1 or limit > 200:
        raise EditError("limit must be from 1 to 200")
    return f"""
{_HELPERS}
local root = resolve({luau_string(root)})
if root == nil then
    return HttpService:JSONEncode({{ ok = false, error = "root not found: " .. {luau_string(root)} }})
end
local limit = {int(limit)}
local unanchored = {{}}
local emptyMeshes = {{}}
local guiIssues = {{}}
local overlapPairs = {{}}
local partCenters = {{}}
local count = 0
for _, desc in ipairs(root:GetDescendants()) do
    count += 1
    if count % 250 == 0 then
        task.wait()
    end
    if desc:IsA("BasePart") and not desc:IsA("Terrain") then
        if (not desc.Anchored) and desc.Position.Y > 8 and desc.Parent ~= nil and not desc:FindFirstAncestorWhichIsA("Humanoid") then
            if #unanchored < limit then
                table.insert(unanchored, {{
                    path = desc:GetFullName(),
                    y = math.floor(desc.Position.Y * 100 + 0.5) / 100,
                    size = {{ desc.Size.X, desc.Size.Y, desc.Size.Z }},
                }})
            end
        end
        if desc:IsA("MeshPart") and (desc.MeshId == nil or desc.MeshId == "") then
            if #emptyMeshes < limit then
                table.insert(emptyMeshes, desc:GetFullName())
            end
        end
        if #partCenters < 400 then
            table.insert(partCenters, desc)
        end
    elseif desc:IsA("GuiObject") and desc.Visible then
        local ap = desc.AbsolutePosition
        local as = desc.AbsoluteSize
        local zeroSize = (as.X <= 0 or as.Y <= 0)
        local offScreen = false
        local sg = desc:FindFirstAncestorWhichIsA("ScreenGui")
        if sg ~= nil then
            local vp = sg.AbsoluteSize
            if vp.X > 0 and vp.Y > 0 then
                offScreen = (ap.X + as.X <= 0 or ap.Y + as.Y <= 0 or ap.X >= vp.X or ap.Y >= vp.Y)
            end
        end
        if (zeroSize or offScreen) and #guiIssues < limit then
            table.insert(guiIssues, {{
                path = desc:GetFullName(),
                zero_size = zeroSize,
                off_screen = offScreen,
            }})
        end
    end
end
for i = 1, #partCenters do
    if #overlapPairs >= limit then break end
    local a = partCenters[i]
    for j = i + 1, #partCenters do
        local b = partCenters[j]
        if a.Parent == b.Parent and (a.Position - b.Position).Magnitude < 0.05 and (a.Size - b.Size).Magnitude < 0.05 then
            table.insert(overlapPairs, {{ a = a:GetFullName(), b = b:GetFullName() }})
            if #overlapPairs >= limit then break end
        end
    end
end
return HttpService:JSONEncode({{
    ok = true,
    root = root:GetFullName(),
    scanned = count,
    unanchored_elevated = unanchored,
    coincident_parts = overlapPairs,
    empty_mesh_parts = emptyMeshes,
    gui_issues = guiIssues,
}})
""".strip()


def place_snapshot_program(root: str = "Workspace", *, max_depth: int = 4, max_nodes: int = 500) -> str:
    """Build Luau that captures a compact structural & attribute/script-length fingerprint under ``root``."""
    if max_depth < 1 or max_depth > 10:
        raise EditError("max_depth must be from 1 to 10")
    if max_nodes < 10 or max_nodes > 2000:
        raise EditError("max_nodes must be from 10 to 2000")
    return f"""
{_HELPERS}
local root = resolve({luau_string(root)})
if root == nil then
    return HttpService:JSONEncode({{ ok = false, error = "root not found: " .. {luau_string(root)} }})
end
local maxDepth = {int(max_depth)}
local maxNodes = {int(max_nodes)}
local nodes = {{}}
local truncated = false
local function digest(inst)
    local parts = {{ inst.ClassName }}
    if inst:IsA("LuaSourceContainer") then
        local src = inst.Source
        table.insert(parts, "src:" .. tostring(#src) .. ":" .. string.sub(src, 1, 32))
    elseif inst:IsA("BasePart") then
        local p = inst.Position
        local s = inst.Size
        table.insert(parts, string.format("%.2f,%.2f,%.2f|%.2f,%.2f,%.2f|%s", p.X, p.Y, p.Z, s.X, s.Y, s.Z, tostring(inst.Anchored)))
    elseif inst:IsA("ValueBase") then
        local okV, val = pcall(function() return inst.Value end)
        if okV then table.insert(parts, "val:" .. tostring(val)) end
    end
    local attrs = inst:GetAttributes()
    local attrKeys = {{}}
    for k in pairs(attrs) do table.insert(attrKeys, k) end
    table.sort(attrKeys)
    for _, k in ipairs(attrKeys) do
        table.insert(parts, k .. "=" .. tostring(attrs[k]))
    end
    local tags = inst:GetTags()
    if #tags > 0 then
        table.sort(tags)
        table.insert(parts, "tags:" .. table.concat(tags, ","))
    end
    return table.concat(parts, ";")
end
local function walk(inst, depth)
    if #nodes >= maxNodes then
        truncated = true
        return
    end
    nodes[inst:GetFullName()] = {{ class_name = inst.ClassName, digest = digest(inst) }}
    if depth >= maxDepth then return end
    for idx, child in ipairs(inst:GetChildren()) do
        if idx % 100 == 0 then task.wait() end
        walk(child, depth + 1)
        if truncated then return end
    end
end
walk(root, 0)
return HttpService:JSONEncode({{ ok = true, root = root:GetFullName(), truncated = truncated, nodes = nodes }})
""".strip()


def bulk_replace_program(
    query: str,
    replace_with: str,
    *,
    root: str = "game",
    literal: bool = True,
    dry_run: bool = True,
    limit: int = 50,
    undo_name: str | None = "RblxMCP Find and Replace",
) -> str:
    """Build Luau that previews or atomically applies find/replace across scripts under ``root``."""
    if not query:
        raise EditError("query must not be empty")
    if query == replace_with:
        raise EditError("query and replace_with are identical")
    if limit < 1 or limit > 200:
        raise EditError("limit must be from 1 to 200")
    literal_flag = "true" if literal else "false"
    dry_flag = "true" if dry_run else "false"
    body = f"""
{_HELPERS}
local root = resolve({luau_string(root)})
if root == nil then
    return HttpService:JSONEncode({{ ok = false, error = "root not found: " .. {luau_string(root)} }})
end
local needle = {luau_string(query)}
local replacement = {luau_string(replace_with)}
local isLiteral = {literal_flag}
local dryRun = {dry_flag}
local limit = {int(limit)}
local function applyReplace(src)
    if isLiteral then
        local out = {{}}
        local count = 0
        local pos = 1
        while true do
            local s, e = string.find(src, needle, pos, true)
            if s == nil then
                table.insert(out, string.sub(src, pos))
                break
            end
            table.insert(out, string.sub(src, pos, s - 1))
            table.insert(out, replacement)
            count += 1
            pos = e + 1
        end
        return table.concat(out), count
    end
    local updated, count = string.gsub(src, needle, replacement)
    return updated, count
end
local containers = {{}}
if root == game then
    for _, svcName in ipairs({{ "Workspace", "ReplicatedFirst", "ReplicatedStorage", "ServerScriptService", "ServerStorage", "StarterGui", "StarterPack", "StarterPlayer" }}) do
        local okS, svc = pcall(function() return game:GetService(svcName) end)
        if okS and svc ~= nil then table.insert(containers, svc) end
    end
else
    table.insert(containers, root)
end
local matchedScripts = {{}}
local totalReplacements = 0
for _, container in ipairs(containers) do
    for idx, inst in ipairs(container:GetDescendants()) do
        if idx % 200 == 0 then task.wait() end
        if inst:IsA("LuaSourceContainer") then
            local src = inst.Source
            local updated, count = applyReplace(src)
            if count > 0 then
                totalReplacements += count
                if #matchedScripts < limit then
                    table.insert(matchedScripts, {{ path = inst:GetFullName(), class_name = inst.ClassName, count = count }})
                end
                if not dryRun then
                    inst.Source = updated
                end
            end
        end
    end
end
return HttpService:JSONEncode({{
    ok = true,
    dry_run = dryRun,
    scripts_matched = #matchedScripts,
    total_replacements = totalReplacements,
    scripts = matchedScripts,
}})
""".strip()
    if undo_name and not dry_run:
        return wrap_undo_recording(body, undo_name)
    return body


def network_sim_program(
    action: str = "get",
    *,
    inbound_delay_ms: float = 0,
    outbound_delay_ms: float = 0,
    inbound_jitter_ms: float = 0,
    outbound_jitter_ms: float = 0,
    inbound_loss_pct: float = 0,
    outbound_loss_pct: float = 0,
) -> str:
    """Build Luau to get, set, or reset NetworkSettings latency/jitter/packet-loss simulation."""
    if action not in {"get", "set", "reset"}:
        raise EditError(f"action must be get, set, or reset, not {action!r}")
    write_block = ""
    if action == "reset":
        write_block = """
net.InboundNetworkMinDelayMs = 0
net.OutboundNetworkMinDelayMs = 0
net.InboundNetworkJitterMs = 0
net.OutboundNetworkJitterMs = 0
net.InboundNetworkLossPercent = 0
net.OutboundNetworkLossPercent = 0
"""
    elif action == "set":
        write_block = f"""
net.InboundNetworkMinDelayMs = {_finite(inbound_delay_ms)}
net.OutboundNetworkMinDelayMs = {_finite(outbound_delay_ms)}
net.InboundNetworkJitterMs = {_finite(inbound_jitter_ms)}
net.OutboundNetworkJitterMs = {_finite(outbound_jitter_ms)}
net.InboundNetworkLossPercent = {_finite(inbound_loss_pct)}
net.OutboundNetworkLossPercent = {_finite(outbound_loss_pct)}
"""
    return f"""
local HttpService = game:GetService("HttpService")
local ok, net = pcall(function() return settings():GetService("NetworkSettings") end)
if not ok or net == nil then
    return HttpService:JSONEncode({{ ok = false, error = "NetworkSettings unavailable: " .. tostring(net) }})
end
{write_block.strip()}
return HttpService:JSONEncode({{
    ok = true,
    state = {{
        inbound_delay_ms = net.InboundNetworkMinDelayMs,
        outbound_delay_ms = net.OutboundNetworkMinDelayMs,
        inbound_jitter_ms = net.InboundNetworkJitterMs,
        outbound_jitter_ms = net.OutboundNetworkJitterMs,
        inbound_loss_pct = net.InboundNetworkLossPercent,
        outbound_loss_pct = net.OutboundNetworkLossPercent,
    }},
}})
""".strip()


def device_sim_program(
    action: str = "get",
    *,
    device_id: str | None = None,
    orientation: str | None = None,
) -> str:
    """Build Luau to inspect, list presets, set, or reset StudioDeviceSimulatorService."""
    if action not in {"get", "list", "set", "reset"}:
        raise EditError(f"action must be get, list, set, or reset, not {action!r}")
    if action == "set" and not device_id and not orientation:
        raise EditError("device_id or orientation is required when action='set'")
    dev_lit = luau_string(device_id) if device_id else "nil"
    ori_lit = luau_string(orientation) if orientation else "nil"
    return f"""
local HttpService = game:GetService("HttpService")
local ok, sim = pcall(function() return game:GetService("StudioDeviceSimulatorService") end)
if not ok or sim == nil then
    return HttpService:JSONEncode({{ ok = false, error = "StudioDeviceSimulatorService unavailable: " .. tostring(sim) }})
end
local action = {luau_string(action)}
if action == "list" then
    local raw = sim:GetDeviceListAsync()
    local devices = {{}}
    for _, entry in ipairs(raw) do
        local id = type(entry) == "table" and (entry.DeviceId or entry.deviceId or entry.Id or entry.id) or tostring(entry)
        if id ~= nil then
            local okInfo, info = pcall(function() return sim:GetDeviceInfoAsync(tostring(id)) end)
            if okInfo and type(info) == "table" then
                table.insert(devices, {{
                    device_id = tostring(id),
                    name = info.Name or tostring(id),
                    platform = info.Platform and tostring(info.Platform) or nil,
                    resolution = info.Resolution and {{ info.Resolution.X, info.Resolution.Y }} or nil,
                }})
            else
                table.insert(devices, {{ device_id = tostring(id) }})
            end
        end
    end
    return HttpService:JSONEncode({{ ok = true, devices = devices }})
elseif action == "reset" then
    pcall(function() sim:SetDeviceAsync("default") end)
elseif action == "set" then
    local targetId = {dev_lit}
    local targetOri = {ori_lit}
    if targetId ~= nil then
        local okSet, errSet = pcall(function() sim:SetDeviceAsync(targetId) end)
        if not okSet then
            return HttpService:JSONEncode({{ ok = false, error = "SetDeviceAsync failed: " .. tostring(errSet) }})
        end
    end
    if targetOri ~= nil then
        local enumOri = Enum.ScreenOrientation[targetOri]
        if enumOri == nil then
            return HttpService:JSONEncode({{ ok = false, error = "Unknown ScreenOrientation: " .. tostring(targetOri) }})
        end
        pcall(function() sim:SetOrientationAsync(enumOri) end)
    end
end
local okD, dev = pcall(function() return sim:GetDeviceAsync() end)
local okR, res = pcall(function() return sim:GetResolutionAsync() end)
local okO, ori = pcall(function() return sim:GetOrientationAsync() end)
return HttpService:JSONEncode({{
    ok = true,
    device_id = okD and tostring(dev) or nil,
    resolution = okR and res and {{ res.X, res.Y }} or nil,
    orientation = okO and ori and ori.Name or nil,
}})
""".strip()


def export_rbxm_program(paths: list[str]) -> str:
    """Build Luau to serialize instances via SerializationService + Base64 EncodingService."""
    if not paths:
        raise EditError("instance_paths must not be empty")
    path_lits = ", ".join(luau_string(p) for p in paths)
    return f"""
{_HELPERS}
local SerializationService = game:GetService("SerializationService")
local EncodingService = game:GetService("EncodingService")
local targets = {{}}
for _, p in ipairs({{ {path_lits} }}) do
    local inst = resolve(p)
    if inst == nil then
        return HttpService:JSONEncode({{ ok = false, error = "instance not found: " .. p }})
    end
    table.insert(targets, inst)
end
local okSer, rawBuf = pcall(function() return SerializationService:SerializeInstancesAsync(targets) end)
if not okSer then
    return HttpService:JSONEncode({{ ok = false, error = "SerializeInstancesAsync failed: " .. tostring(rawBuf) }})
end
local okEnc, b64Buf = pcall(function() return EncodingService:Base64Encode(rawBuf) end)
if not okEnc then
    return HttpService:JSONEncode({{ ok = false, error = "Base64Encode failed: " .. tostring(b64Buf) }})
end
return HttpService:JSONEncode({{ ok = true, instance_count = #targets, base64 = buffer.tostring(b64Buf) }})
""".strip()


def import_rbxm_program(
    data_b64: str,
    parent_path: str,
    *,
    undo_name: str | None = "RblxMCP Import RBXM",
) -> str:
    """Build Luau to deserialize a base64 .rbxm payload under ``parent_path`` with rollback on error."""
    if not data_b64:
        raise EditError("base64 payload is empty")
    body = f"""
{_HELPERS}
local SerializationService = game:GetService("SerializationService")
local EncodingService = game:GetService("EncodingService")
local parentInst = resolve({luau_string(parent_path)})
if parentInst == nil then
    return HttpService:JSONEncode({{ ok = false, error = "parent not found: " .. {luau_string(parent_path)} }})
end
local rawBuf = EncodingService:Base64Decode(buffer.fromstring({luau_string(data_b64)}))
local instances = SerializationService:DeserializeInstancesAsync(rawBuf)
local imported = {{}}
local okAttach, errAttach = pcall(function()
    for idx, inst in ipairs(instances) do
        inst.Parent = parentInst
        table.insert(imported, inst:GetFullName())
        if idx % 25 == 0 then task.wait() end
    end
end)
if not okAttach then
    for _, inst in ipairs(instances) do
        pcall(function() inst:Destroy() end)
    end
    return HttpService:JSONEncode({{ ok = false, error = tostring(errAttach) }})
end
return HttpService:JSONEncode({{ ok = true, imported = imported }})
""".strip()
    return wrap_undo_recording(body, undo_name) if undo_name else body


def asset_sanitize_program(
    asset_id: int,
    parent_path: str = "Workspace",
    *,
    name: str | None = None,
    preview_only: bool = False,
    strip_scripts: bool = True,
    strip_package_links: bool = True,
    undo_name: str | None = "RblxMCP Insert Sanitized Asset",
) -> str:
    """Build Luau to load an asset unparented, inspect/strip executable scripts & PackageLinks, then preview or parent."""
    preview_flag = "true" if preview_only else "false"
    strip_scripts_flag = "true" if strip_scripts else "false"
    strip_pkgs_flag = "true" if strip_package_links else "false"
    name_lit = luau_string(name) if name else "nil"
    body = f"""
{_HELPERS}
local InsertService = game:GetService("InsertService")
local assetId = {int(asset_id)}
local previewOnly = {preview_flag}
local stripScripts = {strip_scripts_flag}
local stripPackageLinks = {strip_pkgs_flag}
local customName = {name_lit}
local okLoad, container = pcall(function() return InsertService:LoadAsset(assetId) end)
if not okLoad or container == nil then
    return HttpService:JSONEncode({{ ok = false, error = "InsertService:LoadAsset failed: " .. tostring(container) }})
end
container.Parent = nil
local removedScripts = {{}}
local removedPackages = {{}}
local hierarchy = {{}}
for idx, desc in ipairs(container:GetDescendants()) do
    if idx % 200 == 0 then task.wait() end
    if desc:IsA("LuaSourceContainer") then
        table.insert(removedScripts, {{ name = desc.Name, class_name = desc.ClassName }})
        if stripScripts then desc:Destroy() end
    elseif desc:IsA("PackageLink") then
        table.insert(removedPackages, {{ name = desc.Name, class_name = desc.ClassName }})
        if stripPackageLinks then desc:Destroy() end
    elseif #hierarchy < 80 then
        table.insert(hierarchy, {{ name = desc.Name, class_name = desc.ClassName }})
    end
end
if previewOnly then
    container:Destroy()
    return HttpService:JSONEncode({{
        ok = true,
        preview_only = true,
        asset_id = assetId,
        found_scripts = removedScripts,
        found_package_links = removedPackages,
        hierarchy_sample = hierarchy,
    }})
end
local parentInst = resolve({luau_string(parent_path)})
if parentInst == nil then
    container:Destroy()
    return HttpService:JSONEncode({{ ok = false, error = "parent not found: " .. {luau_string(parent_path)} }})
end
local inserted = {{}}
for _, child in ipairs(container:GetChildren()) do
    if customName ~= nil and #container:GetChildren() == 1 then
        child.Name = customName
    end
    child.Parent = parentInst
    table.insert(inserted, child:GetFullName())
end
container:Destroy()
return HttpService:JSONEncode({{
    ok = true,
    preview_only = false,
    asset_id = assetId,
    inserted = inserted,
    removed_scripts = stripScripts and removedScripts or {{}},
    removed_package_links = stripPackageLinks and removedPackages or {{}},
}})
""".strip()
    if undo_name and not preview_only:
        return wrap_undo_recording(body, undo_name)
    return body



def chunked(items: list[Any], size: int) -> list[list[Any]]:
    if size < 1:
        raise EditError("chunk size must be at least 1")
    return [items[index : index + size] for index in range(0, len(items), size)]


def _spec_table(spec: dict[str, Any]) -> str:
    parent = str(spec.get("parent") or "")
    name = str(spec.get("name") or "")
    class_name = str(spec.get("class_name") or spec.get("className") or "")
    if not parent or not name or not class_name:
        raise EditError("Each instance spec needs parent, name, and class_name")
    if not _IDENT.match(class_name):
        raise EditError(f"class_name {class_name!r} is not a Luau identifier")
    properties = spec.get("properties") or {}
    attributes = spec.get("attributes") or {}
    tags = spec.get("tags") or []
    if not isinstance(properties, dict) or not isinstance(attributes, dict):
        raise EditError("properties and attributes must be dictionaries")
    if not isinstance(tags, (list, tuple)) or not all(isinstance(tag, str) and tag for tag in tags):
        raise EditError("tags must be a list of non-empty strings")
    if "Source" in properties or "source" in properties:
        raise EditError("Set script source with the scripts service (multi_edit), not as an instance property.")
    prop_lines = ", ".join(f"[{luau_string(str(key))}] = {luau_literal(value)}" for key, value in properties.items())
    attr_lines = ", ".join(f"[{luau_string(str(key))}] = {luau_literal(value)}" for key, value in attributes.items())
    tag_lines = ", ".join(luau_string(tag) for tag in tags)
    return (
        "    {\n"
        f"        parent = {luau_string(parent)},\n"
        f"        name = {luau_string(name)},\n"
        f"        className = {luau_string(class_name)},\n"
        f"        properties = {{ {prop_lines} }},\n"
        f"        attributes = {{ {attr_lines} }},\n"
        f"        tags = {{ {tag_lines} }},\n"
        "    }"
    )


def _xyz(value: dict) -> dict[str, str]:
    return {"x": _num_literal(value, "x"), "y": _num_literal(value, "y"), "z": _num_literal(value, "z")}


def _format_number(value: Any) -> str:
    number = _finite(value)
    if number.is_integer():
        return str(int(number))
    return repr(number)


def _num(value: dict, key: str) -> float:
    if key not in value:
        raise EditError(f"{value.get('type', 'value')} is missing {key}")
    return _finite(value[key])


def _finite(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise EditError(f"{value!r} is not a number") from exc
    if not math.isfinite(number):
        raise EditError("Luau literals cannot be NaN or infinity")
    return number


def _num_literal(value: dict, key: str) -> str:
    number = _num(value, key)
    if number.is_integer():
        return str(int(number))
    return repr(number)
