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
