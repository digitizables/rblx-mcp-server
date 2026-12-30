-- RblxMCP Companion Studio Plugin (pure Luau, zero build required)
-- Installed into Studio's Plugins folder via: rblx-mcp-server companion install
-- Bridges ScriptDebuggerService breakpoints, ScriptProfilerService, LibMP MicroProfiler,
-- and multi-client StudioTestService peers to RblxMCP's local HTTP CompanionBridge.

local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local RunService = game:GetService("RunService")

local DEFAULT_PORT = 58742
local PLUGIN_VERSION = "0.2.0"

local function detectRole()
	if RunService:IsEdit() then
		return "edit"
	elseif RunService:IsServer() then
		return "server"
	else
		return "client"
	end
end

local ROLE = detectRole()
local PEER_ID = HttpService:GenerateGUID(false)
local PORT = DEFAULT_PORT
if plugin ~= nil then
	local savedPort = plugin:GetSetting("RblxMCPCompanionPort")
	if type(savedPort) == "number" and savedPort > 0 and savedPort <= 65535 then
		PORT = math.floor(savedPort)
	end
end

local BASE_URL = string.format("http://127.0.0.1:%d", PORT)
local active = true

-- Optional Studio toolbar button in Edit mode
if ROLE == "edit" and plugin ~= nil then
	local okToolbar, toolbar = pcall(function()
		return plugin:CreateToolbar("RblxMCP")
	end)
	if okToolbar and toolbar ~= nil then
		local btn = toolbar:CreateButton(
			"RblxMCPCompanion",
			"Toggle RblxMCP Companion Bridge polling",
			"rbxasset://textures/ui/InspectAvatar/More.png"
		)
		btn.ClickableWhenViewportHidden = true
		btn:SetActive(active)
		btn.Click:Connect(function()
			active = not active
			btn:SetActive(active)
		end)
	end
end

local function resolveInstance(path)
	if type(path) ~= "string" or path == "" then
		return nil
	end
	local current = game
	for _, segment in ipairs(string.split(path, ".")) do
		if segment ~= "game" and segment ~= "" then
			local child = current:FindFirstChild(segment)
			if child == nil and current == game then
				local okSvc, svc = pcall(function()
					return game:GetService(segment)
				end)
				if okSvc then
					child = svc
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

-- Breakpoint handlers (ScriptDebuggerService)
local managedBreakpoints = {}
local loadedBreakpoints = false

local function bpKey(scriptPath, line)
	return string.format("%s:%d", tostring(scriptPath), math.floor(tonumber(line) or 0))
end

local function bpSettingKey()
	return "RblxMCP_ManagedBreakpoints_" .. tostring(game.PlaceId)
end

local function loadManagedBreakpoints()
	if loadedBreakpoints or plugin == nil then
		return
	end
	loadedBreakpoints = true
	local raw = plugin:GetSetting(bpSettingKey())
	if type(raw) == "string" and raw ~= "" then
		local okDec, decoded = pcall(function()
			return HttpService:JSONDecode(raw)
		end)
		if okDec and type(decoded) == "table" then
			for _, item in ipairs(decoded) do
				if type(item) == "table" and type(item.script_path) == "string" and type(item.line) == "number" then
					managedBreakpoints[bpKey(item.script_path, item.line)] = item
				end
			end
		end
	end
end

local function saveManagedBreakpoints()
	if plugin == nil then
		return
	end
	local list = {}
	for _, item in pairs(managedBreakpoints) do
		table.insert(list, item)
	end
	pcall(function()
		plugin:SetSetting(bpSettingKey(), HttpService:JSONEncode(list))
	end)
end

local function handleBreakpoints(payload)
	loadManagedBreakpoints()
	local action = payload.action or "list"
	if action == "list" then
		local items = {}
		for _, item in pairs(managedBreakpoints) do
			table.insert(items, item)
		end
		return { ok = true, count = #items, breakpoints = items }
	end
	local okSvc, dbgSvc = pcall(function()
		return game:GetService("ScriptDebuggerService")
	end)
	if not okSvc or dbgSvc == nil then
		return {
			ok = false,
			beta_required = true,
			error = "ScriptDebuggerService is unavailable. Enable the Studio Debugger Luau API beta feature and restart Studio.",
		}
	end
	if action == "clear" then
		local cleared = 0
		for key, item in pairs(managedBreakpoints) do
			local inst = resolveInstance(item.script_path)
			if inst ~= nil and inst:IsA("LuaSourceContainer") then
				pcall(function()
					dbgSvc:RemoveBreakpoint(inst, item.line)
				end)
			end
			managedBreakpoints[key] = nil
			cleared += 1
		end
		saveManagedBreakpoints()
		return { ok = true, cleared = cleared }
	end
	local scriptPath = payload.script_path
	local line = tonumber(payload.line)
	if type(scriptPath) ~= "string" or scriptPath == "" or line == nil or line < 1 then
		return { ok = false, error = "script_path and positive integer line are required" }
	end
	line = math.floor(line)
	local inst = resolveInstance(scriptPath)
	if inst == nil then
		return { ok = false, error = "Script not found: " .. scriptPath }
	end
	if not inst:IsA("LuaSourceContainer") then
		return { ok = false, error = scriptPath .. " is " .. inst.ClassName .. ", not a LuaSourceContainer" }
	end
	if action == "set" then
		local enabled = payload.enabled ~= false
		local logMsg = type(payload.log_message) == "string" and payload.log_message ~= "" and payload.log_message or nil
		local continueExec = payload.continue_execution
		if continueExec == nil then
			continueExec = logMsg ~= nil
		end
		local spec = {
			Line = line,
			Enabled = enabled,
			ContinueExecution = continueExec,
		}
		if type(payload.condition) == "string" and payload.condition ~= "" then
			spec.Condition = payload.condition
		end
		if logMsg ~= nil then
			spec.LogMessage = string.format('"[RblxMCP] %s:%d", %s', scriptPath, line, logMsg)
		elseif continueExec then
			spec.LogMessage = string.format('"[RblxMCP] %s:%d"', scriptPath, line)
		end
		local okAdd, res = pcall(function()
			return dbgSvc:AddBreakpoint(inst, spec)
		end)
		if not okAdd then
			return {
				ok = false,
				beta_required = true,
				error = "ScriptDebuggerService:AddBreakpoint failed: " .. tostring(res),
			}
		end
		local actualLine = (type(res) == "table" and type(res.Line) == "number") and res.Line or line
		local entry = {
			script_path = scriptPath,
			line = actualLine,
			enabled = enabled,
			condition = spec.Condition,
			log_message = logMsg,
			continue_execution = continueExec,
			verified = type(res) == "table" and res.Verified or true,
		}
		managedBreakpoints[bpKey(scriptPath, actualLine)] = entry
		saveManagedBreakpoints()
		return { ok = true, breakpoint = entry }
	elseif action == "remove" then
		local okRem, res = pcall(function()
			return dbgSvc:RemoveBreakpoint(inst, line)
		end)
		if not okRem then
			return { ok = false, error = "ScriptDebuggerService:RemoveBreakpoint failed: " .. tostring(res) }
		end
		managedBreakpoints[bpKey(scriptPath, line)] = nil
		saveManagedBreakpoints()
		return { ok = true, removed = res ~= false, script_path = scriptPath, line = line }
	end
	return { ok = false, error = "Unknown breakpoints action: " .. tostring(action) }
end

-- ScriptProfilerService handler
local function handleScriptProfiler(payload)
	if not RunService:IsRunning() then
		return { ok = false, error = "script_profiler requires a running playtest peer (server or client-1)." }
	end
	local okSvc, svc = pcall(function()
		return game:GetService("ScriptProfilerService")
	end)
	if not okSvc or svc == nil then
		return { ok = false, error = "ScriptProfilerService unavailable: " .. tostring(svc) }
	end
	local durationMs = math.clamp(math.floor(tonumber(payload.duration_ms) or 1000), 100, 15000)
	local frequency = math.clamp(math.floor(tonumber(payload.frequency) or 1000), 100, 10000)
	local maxFunctions = math.clamp(math.floor(tonumber(payload.max_functions) or 20), 1, 100)
	local minTotalUs = tonumber(payload.min_total_us) or 0
	local filterText = type(payload.filter) == "string" and payload.filter ~= "" and string.lower(payload.filter) or nil
	local includeNative = payload.include_native == true
	local includePlugin = payload.include_plugin == true

	local isServer = RunService:IsServer()
	local localPlayer = not isServer and Players.LocalPlayer or nil
	if not isServer and localPlayer == nil then
		return { ok = false, error = "Players.LocalPlayer unavailable on client peer" }
	end

	local rawJson = nil
	local eventPlayer = nil
	local conn = svc.OnNewData:Connect(function(plr, data)
		if rawJson == nil then
			rawJson = data
			if plr ~= nil then
				eventPlayer = plr.Name
			end
		end
	end)
	local okStart, startErr = pcall(function()
		if isServer then
			svc:ServerStart(frequency)
		else
			svc:ClientStart(localPlayer, frequency)
		end
	end)
	if not okStart then
		conn:Disconnect()
		return { ok = false, error = "ScriptProfiler start failed: " .. tostring(startErr) }
	end
	task.wait(durationMs / 1000)
	pcall(function()
		if isServer then
			svc:ServerStop()
		else
			svc:ClientStop(localPlayer)
		end
	end)
	local waitDeadline = os.clock() + 3
	while rawJson == nil and os.clock() < waitDeadline do
		task.wait(0.05)
	end
	conn:Disconnect()
	if rawJson == nil then
		return { ok = false, error = "Timed out waiting for ScriptProfilerService.OnNewData" }
	end
	local okDec, decoded = pcall(function()
		return HttpService:JSONDecode(rawJson)
	end)
	if not okDec or type(decoded) ~= "table" then
		return { ok = false, error = "Failed to decode ScriptProfiler JSON" }
	end
	local funcs = type(decoded.Functions) == "table" and decoded.Functions or {}
	local rows = {}
	for idx, fn in ipairs(funcs) do
		if type(fn) == "table" then
			local flags = type(fn.Flags) == "number" and fn.Flags or 0
			local isNative = bit32.band(flags, 1) ~= 0
			local src = type(fn.Source) == "string" and fn.Source or nil
			local isPlugin = bit32.band(flags, 2) ~= 0 or (src ~= nil and string.find(src, "RblxMCPCompanion", 1, true) ~= nil)
			local totalUs = tonumber(fn.TotalDuration) or 0
			local name = (type(fn.Name) == "string" and fn.Name ~= "") and fn.Name or "<anonymous>"
			if (includeNative or not isNative) and (includePlugin or not isPlugin) and totalUs >= minTotalUs then
				if filterText == nil or string.find(string.lower(name), filterText, 1, true) ~= nil or (src ~= nil and string.find(string.lower(src), filterText, 1, true) ~= nil) then
					table.insert(rows, {
						function_index = idx,
						name = name,
						total_us = math.floor(totalUs + 0.5),
						pct_of_capture = math.floor((totalUs / (durationMs * 1000)) * 10000 + 0.5) / 100,
						source = src,
						line = fn.Line,
						is_native = isNative or nil,
						is_plugin = isPlugin or nil,
					})
				end
			end
		end
	end
	table.sort(rows, function(a, b)
		return a.total_us > b.total_us
	end)
	local top = {}
	for i = 1, math.min(#rows, maxFunctions) do
		rows[i].rank = i
		table.insert(top, rows[i])
	end
	return {
		ok = true,
		peer = ROLE,
		player = eventPlayer,
		duration_ms = durationMs,
		frequency = frequency,
		function_count = #funcs,
		top_functions = top,
	}
end

-- MicroProfiler (LibMP) capture + frame summary
local activeMicroRecording = nil

local function summarizeLibMPBuffer(LibMP, buf, maxFrames, spikeCount)
	if buf == nil or buffer.len(buf) == 0 then
		return nil
	end
	local okOpen, session = pcall(function()
		return LibMP.Session.OpenFromBuffer(buf)
	end)
	if not okOpen or session == nil then
		return nil
	end
	local frameCount = session:GetFrameIdMax()
	local frames = {}
	local startIdx = math.max(1, frameCount - maxFrames + 1)
	local totalMs = 0
	for fid = startIdx, frameCount do
		local desc = session:GetFrameDesc(fid)
		if desc ~= nil then
			local okTicks, durMs = pcall(function()
				local sTick = desc.StartTick and desc:StartTick() or 0
				local eTick = desc.EndTick and desc:EndTick() or 0
				return (eTick > sTick) and ((eTick - sTick) / 1000) or 0
			end)
			local d = (okTicks and type(durMs) == "number") and durMs or 0
			totalMs += d
			table.insert(frames, {
				frame_id = fid,
				absolute_id = desc.FrameAbsoluteId and desc:FrameAbsoluteId() or fid,
				duration_ms = math.floor(d * 100 + 0.5) / 100,
			})
		end
	end
	session:Dispose()
	table.sort(frames, function(a, b)
		return a.duration_ms > b.duration_ms
	end)
	local spikes = {}
	for i = 1, math.min(#frames, spikeCount) do
		table.insert(spikes, frames[i])
	end
	return {
		frame_count = frameCount,
		analyzed_frames = math.max(0, frameCount - startIdx + 1),
		avg_frame_ms = (#frames > 0) and (math.floor((totalMs / #frames) * 100 + 0.5) / 100) or 0,
		spike_frames = spikes,
	}
end

local function handleMicroProfiler(payload)
	local action = payload.action or "capture"
	local okLib, LibMP = pcall(function()
		return game:GetService("LibMP")
	end)
	if not okLib or LibMP == nil or LibMP.Control == nil then
		return { ok = false, error = "LibMP service unavailable in this Studio environment" }
	end
	local EncodingService = game:GetService("EncodingService")
	local ctrl = LibMP.Control
	local exp = LibMP.Experimental and LibMP.Experimental.V1 or nil
	local maxFrames = math.clamp(math.floor(tonumber(payload.max_frames) or 200), 10, 2000)
	local spikeCount = math.clamp(math.floor(tonumber(payload.spike_frames) or 5), 1, 20)

	if action == "start" then
		if activeMicroRecording ~= nil then
			return { ok = false, error = "MicroProfiler recording already active on this peer" }
		end
		pcall(function()
			ctrl:EnableProfiler(true)
			ctrl:EnableCapture(true)
		end)
		local usedStream = false
		if exp ~= nil then
			usedStream = pcall(function()
				exp.StartMemoryStream(4)
			end)
		end
		activeMicroRecording = { started_at = os.clock(), used_stream = usedStream }
		return { ok = true, status = "recording", used_stream = usedStream }
	elseif action == "stop" or action == "capture" then
		if action == "capture" then
			local durationMs = math.clamp(math.floor(tonumber(payload.duration_ms) or 1000), 100, 15000)
			pcall(function()
				ctrl:EnableProfiler(true)
				ctrl:EnableCapture(true)
			end)
			local usedStream = false
			if exp ~= nil then
				usedStream = pcall(function()
					exp.StartMemoryStream(4)
				end)
			end
			task.wait(durationMs / 1000)
			activeMicroRecording = { started_at = os.clock() - (durationMs / 1000), used_stream = usedStream }
		elseif activeMicroRecording == nil then
			return { ok = false, error = "No active MicroProfiler recording on this peer" }
		end
		local rec = activeMicroRecording
		activeMicroRecording = nil
		local buf = nil
		if rec.used_stream and exp ~= nil then
			pcall(function()
				exp.StopStream()
			end)
			task.wait(0.05)
			local okSlot, slotBuf = pcall(function()
				return ctrl:SaveSlotToBuffer(4)
			end)
			if okSlot and slotBuf ~= nil then
				buf = slotBuf
			end
			pcall(function()
				ctrl:ResetSlot(4)
			end)
		end
		if buf == nil then
			local okCap, capBuf = pcall(function()
				return ctrl:CaptureToBufferSync({ MaxFrameCount = maxFrames })
			end)
			if okCap and capBuf ~= nil then
				buf = capBuf
			end
		end
		if buf == nil then
			return { ok = false, error = "LibMP produced no capture buffer (Studio may be minimized or unfocused)" }
		end
		local b64Buf = EncodingService:Base64Encode(buf)
		local summary = summarizeLibMPBuffer(LibMP, buf, maxFrames, spikeCount)
		return {
			ok = true,
			peer = ROLE,
			bytes = buffer.len(buf),
			elapsed_ms = math.floor((os.clock() - rec.started_at) * 1000),
			base64 = buffer.tostring(b64Buf),
			summary = summary,
		}
	end
	return { ok = false, error = "Unsupported micro_profiler action on peer: " .. tostring(action) }
end

-- Multiplayer StudioTestService & peer eval handlers
local multiplayerState = { phase = "idle" }

local function handleMultiplayer(payload)
	local action = payload.action or "state"
	local StudioTestService = game:GetService("StudioTestService")
	if action == "state" then
		local plist = {}
		for _, p in ipairs(Players:GetPlayers()) do
			table.insert(plist, { name = p.Name, user_id = p.UserId })
		end
		return {
			ok = true,
			peer = ROLE,
			is_running = RunService:IsRunning(),
			edit_mode_active = StudioTestService.EditModeActive,
			session = multiplayerState,
			players = plist,
		}
	elseif action == "start" then
		if RunService:IsRunning() then
			return { ok = false, error = "multiplayer start must run on edit peer" }
		end
		local numPlayers = math.clamp(math.floor(tonumber(payload.num_players) or 2), 1, 8)
		local testArgs = payload.test_args or {}
		local testId = HttpService:GenerateGUID(false)
		multiplayerState = { phase = "running", test_id = testId, num_players = numPlayers, started_at = os.clock() }
		task.spawn(function()
			local okExec, res = pcall(function()
				return StudioTestService:ExecuteMultiplayerTestAsync(numPlayers, testArgs)
			end)
			multiplayerState.phase = okExec and "completed" or "failed"
			multiplayerState.result = okExec and res or nil
			multiplayerState.error = not okExec and tostring(res) or nil
		end)
		return { ok = true, test_id = testId, num_players = numPlayers, phase = "running" }
	elseif action == "add_players" then
		local count = math.clamp(math.floor(tonumber(payload.count) or 1), 1, 8)
		StudioTestService:AddPlayers(count)
		return { ok = true, added = count }
	elseif action == "leave_client" then
		if ROLE ~= "client" then
			return { ok = false, error = "leave_client must target a client peer" }
		end
		StudioTestService:LeaveTest()
		return { ok = true, left = true }
	elseif action == "stop" then
		if ROLE ~= "server" then
			return { ok = false, error = "stop must target the server peer" }
		end
		pcall(function()
			StudioTestService:EndTest({ stopped_by = "rblxmcp" })
		end)
		return { ok = true, stopped = true }
	elseif action == "eval" then
		local code = payload.code
		if type(code) ~= "string" or code == "" then
			return { ok = false, error = "code is required" }
		end
		local fn, loadErr = loadstring(code)
		if fn == nil then
			return { ok = false, error = "Compile error: " .. tostring(loadErr) }
		end
		local okRun, runRes = pcall(fn)
		return { ok = okRun, value = okRun and runRes or nil, error = not okRun and tostring(runRes) or nil }
	end
	return { ok = false, error = "Unknown multiplayer action: " .. tostring(action) }
end

local function dispatchCommand(action, payload)
	if action == "breakpoints" then
		return handleBreakpoints(payload)
	elseif action == "script_profiler" then
		return handleScriptProfiler(payload)
	elseif action == "micro_profiler" then
		return handleMicroProfiler(payload)
	elseif action == "multiplayer" then
		return handleMultiplayer(payload)
	elseif action == "ping" then
		return { ok = true, peer = ROLE, version = PLUGIN_VERSION }
	end
	return { ok = false, error = "Unknown companion action: " .. tostring(action) }
end

local function postJson(path, body)
	local ok, res = pcall(function()
		return HttpService:RequestAsync({
			Url = BASE_URL .. path,
			Method = "POST",
			Headers = { ["Content-Type"] = "application/json" },
			Body = HttpService:JSONEncode(body),
		})
	end)
	if not ok or not res or not res.Success then
		return nil
	end
	local okDec, data = pcall(function()
		return HttpService:JSONDecode(res.Body)
	end)
	return okDec and data or nil
end

local function peerIdentity()
	local playerName = nil
	if ROLE == "client" and Players.LocalPlayer ~= nil then
		playerName = Players.LocalPlayer.Name
	end
	return {
		peer_id = PEER_ID,
		role = ROLE,
		place_id = game.PlaceId,
		place_name = game.Name,
		player_name = playerName,
		version = PLUGIN_VERSION,
	}
end

-- Long-poll worker loop
task.spawn(function()
	local backoff = 0.5
	local registered = false
	while true do
		if not active then
			task.wait(1)
		else
			if not registered then
				local reg = postJson("/register", peerIdentity())
				if reg ~= nil and reg.ok then
					registered = true
					backoff = 0.2
				else
					task.wait(backoff)
					backoff = math.min(4.0, backoff * 1.5)
				end
			else
				local cmd = postJson("/poll", { peer_id = PEER_ID, role = ROLE })
				if cmd == nil then
					registered = false
					task.wait(0.5)
				elseif cmd.request_id ~= nil then
					local okExec, resOrErr = pcall(function()
						return dispatchCommand(cmd.action, cmd.payload or {})
					end)
					local replyBody = {
						peer_id = PEER_ID,
						request_id = cmd.request_id,
						ok = okExec,
						result = okExec and resOrErr or nil,
						error = not okExec and tostring(resOrErr) or nil,
					}
					postJson("/reply", replyBody)
				end
			end
		end
	end
end)
