-- RblxMCP Companion Studio Plugin (pure Luau, zero build required)
-- Installed into Studio's Plugins folder via: rblx-mcp-server companion install
-- Provides a clean DockWidget UI (Edit mode) plus ScriptDebuggerService breakpoints,
-- ScriptProfilerService CPU sampling, LibMP MicroProfiler captures, and multi-client
-- StudioTestService peer orchestration over RblxMCP's local HTTP CompanionBridge.

local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local RunService = game:GetService("RunService")

local DEFAULT_PORT = 58742
local DEFAULT_ICON_ASSET_ID = "70745556418719"
local PLUGIN_VERSION = "0.3.0"
local ICON_SIZE = 44
local ICON_RLE_B64 = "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"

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
local ICON_ASSET_ID = DEFAULT_ICON_ASSET_ID

if plugin ~= nil then
	local savedPort = plugin:GetSetting("RblxMCPCompanionPort")
	if type(savedPort) == "number" and savedPort > 0 and savedPort <= 65535 then
		PORT = math.floor(savedPort)
	end
	local savedIcon = plugin:GetSetting("RblxMCPCompanionIconAssetId")
	if type(savedIcon) == "string" and savedIcon ~= "" then
		ICON_ASSET_ID = savedIcon
	end
end

local function baseUrl()
	return string.format("http://localhost:%d", PORT)
end

local pollingEnabled = true
local bridgeConnected = false
local forceReconnect = false
local forcePollNow = false

-- Live UI state updaters (populated only in Edit mode when DockWidget initializes)
local uiHooks = {
	setBridgeState = function(_connected, _paused, _statusMsg) end,
	setCapabilities = function(_bpCount, _spStatus, _mpStatus, _peerLabel) end,
	addLog = function(_line) end,
}

local function formatTime()
	local dt = DateTime.now():ToLocalTime()
	return string.format("%02d:%02d:%02d", dt.Hour, dt.Minute, dt.Second)
end

local function logActivity(msg)
	uiHooks.addLog(string.format("%s  %s", formatTime(), tostring(msg)))
end

-- Build the pixel-accurate RblxMCP icon mark via EditableImage (with rounded dark-grey fallback)
local function buildPluginIconBadge(parent, size)
	local okImg, imgLabel = pcall(function()
		local AssetService = game:GetService("AssetService")
		local EncodingService = game:GetService("EncodingService")
		local rleBuf = EncodingService:Base64Decode(buffer.fromstring(ICON_RLE_B64))
		local rgbaBuf = buffer.create(ICON_SIZE * ICON_SIZE * 4)
		local rleLen = buffer.len(rleBuf)
		local inPos = 0
		local outPos = 0
		local maxOut = ICON_SIZE * ICON_SIZE * 4
		while inPos + 4 < rleLen and outPos < maxOut do
			local count = buffer.readu8(rleBuf, inPos)
			local r = buffer.readu8(rleBuf, inPos + 1)
			local g = buffer.readu8(rleBuf, inPos + 2)
			local b = buffer.readu8(rleBuf, inPos + 3)
			local a = buffer.readu8(rleBuf, inPos + 4)
			inPos += 5
			for _ = 1, count do
				if outPos + 3 >= maxOut then
					break
				end
				buffer.writeu8(rgbaBuf, outPos, r)
				buffer.writeu8(rgbaBuf, outPos + 1, g)
				buffer.writeu8(rgbaBuf, outPos + 2, b)
				buffer.writeu8(rgbaBuf, outPos + 3, a)
				outPos += 4
			end
		end
		local ei = AssetService:CreateEditableImage({ Size = Vector2.new(ICON_SIZE, ICON_SIZE) })
		ei:WritePixelsBuffer(Vector2.new(0, 0), Vector2.new(ICON_SIZE, ICON_SIZE), rgbaBuf)

		local lbl = Instance.new("ImageLabel")
		lbl.Name = "RblxMCPIconBadge"
		lbl.Size = UDim2.fromOffset(size, size)
		lbl.BackgroundTransparency = 1
		lbl.BorderSizePixel = 0
		lbl.ImageContent = Content.fromObject(ei)
		lbl.Parent = parent
		return lbl
	end)
	if okImg and imgLabel ~= nil then
		return imgLabel
	end

	local fallback = Instance.new("Frame")
	fallback.Name = "RblxMCPIconBadge"
	fallback.Size = UDim2.fromOffset(size, size)
	fallback.BackgroundColor3 = Color3.fromRGB(31, 36, 45)
	fallback.BorderSizePixel = 0
	fallback.Parent = parent
	Instance.new("UICorner", fallback).CornerRadius = UDim.new(0, math.max(4, math.floor(size * 0.2)))
	local stroke = Instance.new("UIStroke")
	stroke.Color = Color3.fromRGB(161, 170, 184)
	stroke.Transparency = 0.45
	stroke.Parent = fallback
	return fallback
end

local function createCompanionWindow()
	if ROLE ~= "edit" or plugin == nil then
		return
	end

	local okGui, widget = pcall(function()
		local info = DockWidgetPluginGuiInfo.new(
			Enum.InitialDockState.Right,
			false,
			false,
			348,
			534,
			290,
			380
		)
		return plugin:CreateDockWidgetPluginGui("RblxMCPCompanionWindow", info)
	end)
	if not okGui or widget == nil then
		return
	end
	widget.Title = "RblxMCP Companion"
	widget.Name = "RblxMCP Companion"

	-- Register Studio Plugins ribbon toolbar button after 1s settling delay
	local toolbarRegistered = false
	local function registerToolbarButton()
		if toolbarRegistered then
			return
		end
		toolbarRegistered = true
		local okToolbar, toolbar = pcall(function()
			return plugin:CreateToolbar("RblxMCP")
		end)
		if okToolbar and toolbar ~= nil then
			local iconRef = (ICON_ASSET_ID ~= "" and ("rbxassetid://" .. ICON_ASSET_ID))
				or "rbxasset://textures/StudioSharedUI/scripts.png"
			local okBtn, btn = pcall(function()
				return toolbar:CreateButton(
					"RblxMCP Companion",
					"Bridge between Roblox Studio and RblxMCP.",
					iconRef,
					"RblxMCP Companion"
				)
			end)
			if okBtn and btn ~= nil then
				btn.ClickableWhenViewportHidden = true
				btn:SetActive(widget.Enabled)
				btn.Click:Connect(function()
					widget.Enabled = not widget.Enabled
					btn:SetActive(widget.Enabled)
				end)
				widget:GetPropertyChangedSignal("Enabled"):Connect(function()
					btn:SetActive(widget.Enabled)
				end)
			end
		end
	end
	task.delay(1, registerToolbarButton)

	-- Root DockWidget Background (#181C24)
	local root = Instance.new("Frame")
	root.Name = "Root"
	root.Size = UDim2.fromScale(1, 1)
	root.BackgroundColor3 = Color3.fromRGB(24, 28, 36)
	root.BorderSizePixel = 0
	root.Parent = widget

	local rootLayout = Instance.new("UIListLayout")
	rootLayout.SortOrder = Enum.SortOrder.LayoutOrder
	rootLayout.FillDirection = Enum.FillDirection.Vertical
	rootLayout.Parent = root

	-- Header bar (#11151D)
	local header = Instance.new("Frame")
	header.Name = "Header"
	header.LayoutOrder = 1
	header.Size = UDim2.new(1, 0, 0, 40)
	header.BackgroundColor3 = Color3.fromRGB(17, 21, 29)
	header.BorderSizePixel = 0
	header.Parent = root

	local headerBorder = Instance.new("Frame")
	headerBorder.AnchorPoint = Vector2.new(0, 1)
	headerBorder.Position = UDim2.fromScale(0, 1)
	headerBorder.Size = UDim2.new(1, 0, 0, 1)
	headerBorder.BackgroundColor3 = Color3.fromRGB(38, 46, 61)
	headerBorder.BorderSizePixel = 0
	headerBorder.Parent = header

	local headerPad = Instance.new("UIPadding")
	headerPad.PaddingLeft = UDim.new(0, 12)
	headerPad.PaddingRight = UDim.new(0, 12)
	headerPad.Parent = header

	local headerRow = Instance.new("Frame")
	headerRow.Size = UDim2.fromScale(1, 1)
	headerRow.BackgroundTransparency = 1
	headerRow.Parent = header

	local hLayout = Instance.new("UIListLayout")
	hLayout.FillDirection = Enum.FillDirection.Horizontal
	hLayout.VerticalAlignment = Enum.VerticalAlignment.Center
	hLayout.Padding = UDim.new(0, 8)
	hLayout.SortOrder = Enum.SortOrder.LayoutOrder
	hLayout.Parent = headerRow

	local miniIcon = buildPluginIconBadge(headerRow, 22)
	miniIcon.LayoutOrder = 1

	local titleLbl = Instance.new("TextLabel")
	titleLbl.LayoutOrder = 2
	titleLbl.AutomaticSize = Enum.AutomaticSize.X
	titleLbl.Size = UDim2.new(0, 0, 1, 0)
	titleLbl.BackgroundTransparency = 1
	titleLbl.Font = Enum.Font.GothamBold
	titleLbl.TextSize = 13
	titleLbl.TextColor3 = Color3.fromRGB(248, 250, 252)
	titleLbl.Text = "RblxMCP Companion"
	titleLbl.Parent = headerRow

	local verLbl = Instance.new("TextLabel")
	verLbl.LayoutOrder = 3
	verLbl.AutomaticSize = Enum.AutomaticSize.X
	verLbl.Size = UDim2.new(0, 0, 1, 0)
	verLbl.BackgroundTransparency = 1
	verLbl.Font = Enum.Font.RobotoMono
	verLbl.TextSize = 11
	verLbl.TextColor3 = Color3.fromRGB(100, 116, 139)
	verLbl.Text = "v" .. PLUGIN_VERSION
	verLbl.Parent = headerRow

	-- Scrollable body with generous bottom breathing room (24px)
	local scroll = Instance.new("ScrollingFrame")
	scroll.Name = "Body"
	scroll.LayoutOrder = 2
	scroll.Size = UDim2.new(1, 0, 1, -40)
	scroll.BackgroundTransparency = 1
	scroll.BorderSizePixel = 0
	scroll.ScrollBarThickness = 4
	scroll.ScrollBarImageColor3 = Color3.fromRGB(71, 85, 105)
	scroll.AutomaticCanvasSize = Enum.AutomaticSize.Y
	scroll.CanvasSize = UDim2.fromOffset(0, 0)
	scroll.Parent = root

	local bodyPad = Instance.new("UIPadding")
	bodyPad.PaddingTop = UDim.new(0, 14)
	bodyPad.PaddingBottom = UDim.new(0, 24)
	bodyPad.PaddingLeft = UDim.new(0, 14)
	bodyPad.PaddingRight = UDim.new(0, 14)
	bodyPad.Parent = scroll

	local bodyList = Instance.new("UIListLayout")
	bodyList.SortOrder = Enum.SortOrder.LayoutOrder
	bodyList.Padding = UDim.new(0, 12)
	bodyList.Parent = scroll

	local function makeCard(name, order, padV, padH, bgHex)
		local card = Instance.new("Frame")
		card.Name = name
		card.LayoutOrder = order
		card.AutomaticSize = Enum.AutomaticSize.Y
		card.Size = UDim2.new(1, 0, 0, 0)
		card.BackgroundColor3 = bgHex or Color3.fromRGB(18, 23, 33) -- #121721
		card.BorderSizePixel = 0
		card.Parent = scroll

		local c = Instance.new("UICorner")
		c.CornerRadius = UDim.new(0, 8)
		c.Parent = card

		local s = Instance.new("UIStroke")
		s.Color = Color3.fromRGB(42, 52, 70)
		s.Thickness = 1
		s.Parent = card

		local p = Instance.new("UIPadding")
		p.PaddingTop = UDim.new(0, padV)
		p.PaddingBottom = UDim.new(0, padV)
		p.PaddingLeft = UDim.new(0, padH)
		p.PaddingRight = UDim.new(0, padH)
		p.Parent = card

		return card
	end

	-- 1) Bridge Port Row (above connection status)
	local portCard = makeCard("PortCard", 1, 8, 12)
	portCard.AutomaticSize = Enum.AutomaticSize.None
	portCard.Size = UDim2.new(1, 0, 0, 44)

	local portLbl = Instance.new("TextLabel")
	portLbl.Size = UDim2.new(0.45, 0, 1, 0)
	portLbl.BackgroundTransparency = 1
	portLbl.Font = Enum.Font.GothamMedium
	portLbl.TextSize = 12
	portLbl.TextXAlignment = Enum.TextXAlignment.Left
	portLbl.TextColor3 = Color3.fromRGB(148, 163, 184)
	portLbl.Text = "Bridge Port"
	portLbl.Parent = portCard

	local portBox = Instance.new("TextBox")
	portBox.AnchorPoint = Vector2.new(1, 0.5)
	portBox.Position = UDim2.new(1, -44, 0.5, 0)
	portBox.Size = UDim2.fromOffset(68, 26)
	portBox.BackgroundColor3 = Color3.fromRGB(11, 15, 23)
	portBox.Font = Enum.Font.RobotoMono
	portBox.TextSize = 11
	portBox.TextColor3 = Color3.fromRGB(248, 250, 252)
	portBox.Text = tostring(PORT)
	portBox.ClearTextOnFocus = false
	portBox.Parent = portCard
	Instance.new("UICorner", portBox).CornerRadius = UDim.new(0, 5)
	local boxStroke = Instance.new("UIStroke")
	boxStroke.Color = Color3.fromRGB(51, 65, 85)
	boxStroke.Parent = portBox

	local applyBtn = Instance.new("TextButton")
	applyBtn.AnchorPoint = Vector2.new(1, 0.5)
	applyBtn.Position = UDim2.new(1, 0, 0.5, 0)
	applyBtn.Size = UDim2.fromOffset(36, 26)
	applyBtn.BackgroundTransparency = 1
	applyBtn.Font = Enum.Font.GothamBold
	applyBtn.TextSize = 12
	applyBtn.TextColor3 = Color3.fromRGB(56, 189, 248)
	applyBtn.Text = "Save"
	applyBtn.Parent = portCard

	-- 2) Calm Status Card (no manual buttons or misleading pills)
	local connCard = makeCard("StatusCard", 2, 13, 14)
	local connList = Instance.new("UIListLayout")
	connList.SortOrder = Enum.SortOrder.LayoutOrder
	connList.Padding = UDim.new(0, 6)
	connList.Parent = connCard

	local topRow = Instance.new("Frame")
	topRow.LayoutOrder = 1
	topRow.Size = UDim2.new(1, 0, 0, 20)
	topRow.BackgroundTransparency = 1
	topRow.Parent = connCard

	local statusDot = Instance.new("Frame")
	statusDot.AnchorPoint = Vector2.new(0, 0.5)
	statusDot.Position = UDim2.new(0, 0, 0.5, 0)
	statusDot.Size = UDim2.fromOffset(8, 8)
	statusDot.BackgroundColor3 = Color3.fromRGB(245, 158, 11)
	statusDot.BorderSizePixel = 0
	statusDot.Parent = topRow
	Instance.new("UICorner", statusDot).CornerRadius = UDim.new(1, 0)

	local statusLbl = Instance.new("TextLabel")
	statusLbl.Position = UDim2.fromOffset(16, 0)
	statusLbl.Size = UDim2.new(1, -16, 1, 0)
	statusLbl.BackgroundTransparency = 1
	statusLbl.Font = Enum.Font.GothamBold
	statusLbl.TextSize = 13
	statusLbl.TextXAlignment = Enum.TextXAlignment.Left
	statusLbl.TextColor3 = Color3.fromRGB(255, 255, 255)
	statusLbl.Text = "Waiting for RblxMCP"
	statusLbl.Parent = topRow

	local helperLbl = Instance.new("TextLabel")
	helperLbl.LayoutOrder = 2
	helperLbl.Size = UDim2.new(1, 0, 0, 15)
	helperLbl.BackgroundTransparency = 1
	helperLbl.Font = Enum.Font.Gotham
	helperLbl.TextSize = 11
	helperLbl.TextXAlignment = Enum.TextXAlignment.Left
	helperLbl.TextColor3 = Color3.fromRGB(100, 116, 139)
	helperLbl.Text = "Controlled automatically by your MCP client."
	helperLbl.Parent = connCard

	applyBtn.MouseButton1Click:Connect(function()
		local parsed = tonumber(portBox.Text)
		if parsed ~= nil and parsed >= 1 and parsed <= 65535 then
			PORT = math.floor(parsed)
			portBox.Text = tostring(PORT)
			if plugin ~= nil then
				pcall(function()
					plugin:SetSetting("RblxMCPCompanionPort", PORT)
				end)
			end
			forceReconnect = true
			forcePollNow = true
			logActivity("Saved port " .. tostring(PORT))
		else
			portBox.Text = tostring(PORT)
			logActivity("Invalid port (1..65535)")
		end
	end)

	-- 3) Status Section (clean read-only rows)
	local capHeader = Instance.new("TextLabel")
	capHeader.LayoutOrder = 3
	capHeader.Size = UDim2.new(1, 0, 0, 14)
	capHeader.BackgroundTransparency = 1
	capHeader.Font = Enum.Font.GothamBold
	capHeader.TextSize = 10
	capHeader.TextXAlignment = Enum.TextXAlignment.Left
	capHeader.TextColor3 = Color3.fromRGB(100, 116, 139)
	capHeader.Text = "STATUS"
	capHeader.Parent = scroll

	local capCard = makeCard("CapabilitiesCard", 4, 0, 0)
	capCard.ClipsDescendants = true
	local capList = Instance.new("UIListLayout")
	capList.SortOrder = Enum.SortOrder.LayoutOrder
	capList.Parent = capCard

	local function addCapRow(order, title, sub, badgeTxt, badgeColor, hasDivider)
		local row = Instance.new("Frame")
		row.LayoutOrder = order
		row.Size = UDim2.new(1, 0, 0, 48)
		row.BackgroundTransparency = 1
		row.Parent = capCard

		local rPad = Instance.new("UIPadding")
		rPad.PaddingLeft = UDim.new(0, 12)
		rPad.PaddingRight = UDim.new(0, 12)
		rPad.Parent = row

		local tLbl = Instance.new("TextLabel")
		tLbl.Position = UDim2.fromOffset(0, 7)
		tLbl.Size = UDim2.new(1, -76, 0, 17)
		tLbl.BackgroundTransparency = 1
		tLbl.Font = Enum.Font.GothamBold
		tLbl.TextSize = 12
		tLbl.TextXAlignment = Enum.TextXAlignment.Left
		tLbl.TextColor3 = Color3.fromRGB(241, 245, 249)
		tLbl.Text = title
		tLbl.Parent = row

		local sLbl = Instance.new("TextLabel")
		sLbl.Position = UDim2.fromOffset(0, 25)
		sLbl.Size = UDim2.new(1, -76, 0, 15)
		sLbl.BackgroundTransparency = 1
		sLbl.Font = Enum.Font.Gotham
		sLbl.TextSize = 10
		sLbl.TextXAlignment = Enum.TextXAlignment.Left
		sLbl.TextColor3 = Color3.fromRGB(100, 116, 139)
		sLbl.Text = sub
		sLbl.Parent = row

		local bLbl = Instance.new("TextLabel")
		bLbl.AnchorPoint = Vector2.new(1, 0.5)
		bLbl.Position = UDim2.new(1, 0, 0.5, 0)
		bLbl.Size = UDim2.fromOffset(72, 18)
		bLbl.BackgroundTransparency = 1
		bLbl.Font = Enum.Font.RobotoMono
		bLbl.TextSize = 11
		bLbl.TextXAlignment = Enum.TextXAlignment.Right
		bLbl.TextColor3 = badgeColor
		bLbl.Text = badgeTxt
		bLbl.Parent = row

		if hasDivider then
			local div = Instance.new("Frame")
			div.AnchorPoint = Vector2.new(0, 1)
			div.Size = UDim2.new(1, 24, 0, 1)
			div.Position = UDim2.new(0, -12, 1, 0)
			div.BackgroundColor3 = Color3.fromRGB(30, 38, 52)
			div.BorderSizePixel = 0
			div.Parent = row
		end
		return sLbl, bLbl
	end

	local bpSub, bpBadge = addCapRow(1, "Breakpoints", "ScriptDebuggerService", "0 active", Color3.fromRGB(148, 163, 184), true)
	local _spSub, spBadge = addCapRow(2, "Script Profiler", "ScriptProfilerService", "Ready", Color3.fromRGB(148, 163, 184), true)
	local _mpSub, mpBadge = addCapRow(3, "MicroProfiler", "LibMP · .gprx", "Ready", Color3.fromRGB(148, 163, 184), true)
	local _peerSub, peerBadge = addCapRow(4, "Multiplayer", "StudioTestService", "Idle", Color3.fromRGB(148, 163, 184), false)

	-- 4) Recent Activity Section
	local actHeader = Instance.new("TextLabel")
	actHeader.LayoutOrder = 5
	actHeader.Size = UDim2.new(1, 0, 0, 14)
	actHeader.BackgroundTransparency = 1
	actHeader.Font = Enum.Font.GothamBold
	actHeader.TextSize = 10
	actHeader.TextXAlignment = Enum.TextXAlignment.Left
	actHeader.TextColor3 = Color3.fromRGB(100, 116, 139)
	actHeader.Text = "RECENT ACTIVITY"
	actHeader.Parent = scroll

	local logCard = makeCard("ActivityLogCard", 6, 10, 12, Color3.fromRGB(14, 19, 28))
	local logList = Instance.new("UIListLayout")
	logList.SortOrder = Enum.SortOrder.LayoutOrder
	logList.Padding = UDim.new(0, 5)
	logList.Parent = logCard

	local logLabels = {}
	for i = 1, 3 do
		local l = Instance.new("TextLabel")
		l.LayoutOrder = i
		l.Size = UDim2.new(1, 0, 0, 15)
		l.BackgroundTransparency = 1
		l.Font = Enum.Font.RobotoMono
		l.TextSize = 10
		l.TextXAlignment = Enum.TextXAlignment.Left
		l.TextTruncate = Enum.TextTruncate.AtEnd
		l.TextColor3 = Color3.fromRGB(148, 163, 184)
		l.Text = ""
		l.Parent = logCard
		table.insert(logLabels, l)
	end

	local logHistory = {}
	uiHooks.addLog = function(line)
		table.insert(logHistory, line)
		if #logHistory > 3 then
			table.remove(logHistory, 1)
		end
		for i = 1, 3 do
			logLabels[i].Text = logHistory[i] or ""
		end
	end

	uiHooks.setBridgeState = function(connected, _paused)
		if connected then
			statusDot.BackgroundColor3 = Color3.fromRGB(34, 197, 94) -- #22C55E
			statusLbl.Text = "Connected to RblxMCP"
		else
			statusDot.BackgroundColor3 = Color3.fromRGB(245, 158, 11) -- #F59E0B
			statusLbl.Text = "Waiting for RblxMCP"
		end
	end

	uiHooks.setCapabilities = function(bpCount, spText, mpText, peerText)
		if bpCount ~= nil then
			bpBadge.Text = string.format("%d active", bpCount)
		end
		if spText ~= nil then
			spBadge.Text = spText
		end
		if mpText ~= nil then
			mpBadge.Text = mpText
		end
		if peerText ~= nil then
			peerBadge.Text = peerText
		end
	end

	logActivity("Initialized (Place " .. tostring(game.PlaceId) .. ")")
end

createCompanionWindow()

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

local function countTable(tbl)
	local n = 0
	for _ in pairs(tbl) do
		n += 1
	end
	return n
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
	uiHooks.setCapabilities(countTable(managedBreakpoints), nil, nil, nil)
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
	uiHooks.setCapabilities(#list, nil, nil, nil)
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
		logActivity("Cleared " .. tostring(cleared) .. " breakpoint(s)")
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
		logActivity(string.format("Breakpoint set %s:%d", inst.Name, actualLine))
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
		logActivity(string.format("Breakpoint removed %s:%d", inst.Name, line))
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
	local okStop, stopErr = pcall(function()
		if isServer then
			svc:ServerStop()
			svc:ServerRequestData()
		else
			svc:ClientStop(localPlayer)
			svc:ClientRequestData(localPlayer)
		end
	end)
	if not okStop then
		conn:Disconnect()
		return { ok = false, error = "ScriptProfiler stop/request failed: " .. tostring(stopErr) }
	end
	local waitDeadline = os.clock() + 5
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
			local isPlugin = bit32.band(flags, 2) ~= 0
				or (
					src ~= nil
					and (string.find(src, "RblxMCPCompanion", 1, true) ~= nil or string.find(src, "RblxMCP Companion", 1, true) ~= nil)
				)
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

-- MicroProfiler (LibMP when available, otherwise real RunService + Stats frame-spike capture)
local activeMicroRecording = nil

local function startFrameStatsRecorder()
	local Stats = game:GetService("Stats")
	local frames = {}
	local idx = 0
	local startedAt = os.clock()
	local conn = RunService.Heartbeat:Connect(function(dt)
		idx += 1
		local ms = math.floor(dt * 100000 + 0.5) / 100
		table.insert(frames, {
			frame_id = idx,
			duration_ms = ms,
		})
	end)
	return {
		started_at = startedAt,
		stop = function(maxFrames, spikeCount)
			conn:Disconnect()
			local totalMs = 0
			local maxMs = 0
			local subset = {}
			local startIdx = math.max(1, #frames - maxFrames + 1)
			for i = startIdx, #frames do
				local f = frames[i]
				totalMs += f.duration_ms
				if f.duration_ms > maxMs then
					maxMs = f.duration_ms
				end
				table.insert(subset, f)
			end
			local sorted = table.clone(subset)
			table.sort(sorted, function(a, b)
				return a.duration_ms > b.duration_ms
			end)
			local spikes = {}
			for i = 1, math.min(#sorted, spikeCount) do
				table.insert(spikes, sorted[i])
			end
			local p95 = 0
			if #sorted > 0 then
				local p95Idx = math.max(1, math.ceil(#sorted * 0.05))
				p95 = sorted[p95Idx].duration_ms
			end
			local avgMs = (#subset > 0) and (math.floor((totalMs / #subset) * 100 + 0.5) / 100) or 0
			local fps = (avgMs > 0) and (math.floor((1000 / avgMs) * 10 + 0.5) / 10) or 0
			local memMb = 0
			pcall(function()
				memMb = math.floor(Stats:GetTotalMemoryUsageMb() * 100 + 0.5) / 100
			end)
			return {
				frame_count = #frames,
				analyzed_frames = #subset,
				avg_frame_ms = avgMs,
				p95_frame_ms = p95,
				max_frame_ms = maxMs,
				approx_fps = fps,
				total_memory_mb = memMb,
				spike_frames = spikes,
			}
		end,
	}
end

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
	local hasLibMP = okLib and LibMP ~= nil and LibMP.Control ~= nil
	local maxFrames = math.clamp(math.floor(tonumber(payload.max_frames) or 200), 10, 2000)
	local spikeCount = math.clamp(math.floor(tonumber(payload.spike_frames) or 5), 1, 20)

	if not hasLibMP then
		if action == "start" then
			if activeMicroRecording ~= nil then
				return { ok = false, error = "MicroProfiler recording already active on this peer" }
			end
			activeMicroRecording = { mode = "frame_stats", recorder = startFrameStatsRecorder() }
			return { ok = true, mode = "frame_stats", status = "recording" }
		elseif action == "capture" then
			local durationMs = math.clamp(math.floor(tonumber(payload.duration_ms) or 1000), 100, 15000)
			local rec = startFrameStatsRecorder()
			task.wait(durationMs / 1000)
			local summary = rec.stop(maxFrames, spikeCount)
			return {
				ok = true,
				mode = "frame_stats",
				peer = ROLE,
				elapsed_ms = math.floor((os.clock() - rec.started_at) * 1000),
				summary = summary,
			}
		elseif action == "stop" then
			if activeMicroRecording == nil or activeMicroRecording.mode ~= "frame_stats" then
				return { ok = false, error = "No active MicroProfiler recording on this peer" }
			end
			local rec = activeMicroRecording.recorder
			activeMicroRecording = nil
			local summary = rec.stop(maxFrames, spikeCount)
			return {
				ok = true,
				mode = "frame_stats",
				peer = ROLE,
				elapsed_ms = math.floor((os.clock() - rec.started_at) * 1000),
				summary = summary,
			}
		end
		return { ok = false, error = "Unsupported micro_profiler action on peer: " .. tostring(action) }
	end

	local EncodingService = game:GetService("EncodingService")
	local ctrl = LibMP.Control
	local exp = LibMP.Experimental and LibMP.Experimental.V1 or nil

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
		uiHooks.setCapabilities(nil, nil, nil, string.format("1+%d peers", numPlayers))
		logActivity(string.format("Started %d-player multiplayer test", numPlayers))
		task.spawn(function()
			local okExec, res = pcall(function()
				return StudioTestService:ExecuteMultiplayerTestAsync(numPlayers, testArgs)
			end)
			multiplayerState.phase = okExec and "completed" or "failed"
			multiplayerState.result = okExec and res or nil
			multiplayerState.error = not okExec and tostring(res) or nil
			uiHooks.setCapabilities(nil, nil, nil, "Idle")
		end)
		return { ok = true, test_id = testId, num_players = numPlayers, phase = "running" }
	elseif action == "add_players" then
		local count = math.clamp(math.floor(tonumber(payload.count) or 1), 1, 8)
		StudioTestService:AddPlayers(count)
		logActivity("Added " .. tostring(count) .. " multiplayer client(s)")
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
		local fn = nil
		local okLoad, loadedFn, loadErr = pcall(loadstring, code)
		if okLoad and type(loadedFn) == "function" then
			fn = loadedFn
		else
			-- Runtime Server/Client peers disable loadstring(); wrap in a temporary ModuleScript and require() it.
			local mod = Instance.new("ModuleScript")
			mod.Name = "__RblxMCPEval_" .. HttpService:GenerateGUID(false)
			local okSrc, srcErr = pcall(function()
				mod.Source = "return function()\n" .. code .. "\nend"
			end)
			if not okSrc then
				mod:Destroy()
				return { ok = false, error = "Eval unsupported in this environment: " .. tostring(srcErr) }
			end
			local okReq, modFn = pcall(require, mod)
			mod:Destroy()
			if not okReq or type(modFn) ~= "function" then
				return { ok = false, error = "Compile/load error: " .. tostring(modFn or loadErr) }
			end
			fn = modFn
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

local lastHttpErr = nil

local function postJson(path, body)
	local ok, res = pcall(function()
		return HttpService:RequestAsync({
			Url = baseUrl() .. path,
			Method = "POST",
			Headers = { ["Content-Type"] = "application/json" },
			Body = HttpService:JSONEncode(body),
		})
	end)
	if not ok then
		local errStr = tostring(res)
		if errStr ~= lastHttpErr then
			lastHttpErr = errStr
			logActivity("HTTP error: " .. errStr)
			warn("[RblxMCP Companion] HTTP error (" .. baseUrl() .. path .. "): " .. errStr)
		end
		return nil
	end
	if not res or not res.Success then
		local statusMsg = res and string.format("HTTP %d", tonumber(res.StatusCode) or 0) or "no response"
		if statusMsg ~= lastHttpErr then
			lastHttpErr = statusMsg
			logActivity("Bridge " .. statusMsg)
		end
		return nil
	end
	lastHttpErr = nil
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

loadManagedBreakpoints()

local BROKER_FUNC_NAME = "__RblxMCPClientBroker"
local BROKER_READY_NAME = "__RblxMCPClientReady"

if ROLE == "client" then
	-- Client Studio peers cannot call HttpService; receive commands from the Server peer over RemoteFunction.
	task.spawn(function()
		local ReplicatedStorage = game:GetService("ReplicatedStorage")
		local brokerFunc = ReplicatedStorage:WaitForChild(BROKER_FUNC_NAME, 20)
		local readyEvent = ReplicatedStorage:WaitForChild(BROKER_READY_NAME, 20)
		if brokerFunc == nil or readyEvent == nil or not brokerFunc:IsA("RemoteFunction") or not readyEvent:IsA("RemoteEvent") then
			return
		end
		brokerFunc.OnClientInvoke = function(action, payload)
			local okExec, resOrErr = pcall(function()
				return dispatchCommand(action, payload or {})
			end)
			return {
				ok = okExec,
				result = okExec and resOrErr or nil,
				error = not okExec and tostring(resOrErr) or nil,
			}
		end
		readyEvent:FireServer({
			peer_id = PEER_ID,
			version = PLUGIN_VERSION,
		})
	end)
else
	-- Edit and Server peers communicate directly with localhost over HttpService.
	if ROLE == "server" then
		local ReplicatedStorage = game:GetService("ReplicatedStorage")
		local brokerFunc = Instance.new("RemoteFunction")
		brokerFunc.Name = BROKER_FUNC_NAME
		brokerFunc.Parent = ReplicatedStorage

		local readyEvent = Instance.new("RemoteEvent")
		readyEvent.Name = BROKER_READY_NAME
		readyEvent.Parent = ReplicatedStorage

		local activeClientProxies = {}

		Players.PlayerRemoving:Connect(function(player)
			activeClientProxies[player] = nil
		end)

		readyEvent.OnServerEvent:Connect(function(player, info)
			if activeClientProxies[player] ~= nil then
				return
			end
			local clientPeerId = (type(info) == "table" and type(info.peer_id) == "string" and info.peer_id ~= "")
				and info.peer_id
				or HttpService:GenerateGUID(false)
			activeClientProxies[player] = clientPeerId
			task.spawn(function()
				local registeredClient = false
				while activeClientProxies[player] == clientPeerId and player.Parent == Players do
					if not registeredClient then
						local reg = postJson("/register", {
							peer_id = clientPeerId,
							role = "client",
							place_id = game.PlaceId,
							place_name = game.Name,
							player_name = player.Name,
							version = PLUGIN_VERSION,
						})
						if reg ~= nil and reg.ok then
							registeredClient = true
						else
							task.wait(0.5)
						end
					else
						local cmd = postJson("/poll", { peer_id = clientPeerId, role = "client" })
						if cmd == nil then
							registeredClient = false
							task.wait(0.5)
						elseif cmd.request_id ~= nil then
							local okInvoke, clientReply = pcall(function()
								return brokerFunc:InvokeClient(player, cmd.action, cmd.payload or {})
							end)
							local replyBody
							if okInvoke and type(clientReply) == "table" then
								replyBody = {
									peer_id = clientPeerId,
									request_id = cmd.request_id,
									ok = clientReply.ok == true,
									result = clientReply.result,
									error = clientReply.error,
								}
							else
								replyBody = {
									peer_id = clientPeerId,
									request_id = cmd.request_id,
									ok = false,
									error = "Client invoke failed: " .. tostring(clientReply),
								}
							end
							postJson("/reply", replyBody)
						end
					end
				end
			end)
		end)
	end

	-- Long-poll worker loop for Edit / Server peer
	task.spawn(function()
		local backoff = 0.5
		local registered = false
		while true do
			if not pollingEnabled then
				bridgeConnected = false
				uiHooks.setBridgeState(false, true)
				task.wait(0.5)
			else
				if forceReconnect then
					registered = false
					forceReconnect = false
				end
				if not registered then
					local reg = postJson("/register", peerIdentity())
					if reg ~= nil and reg.ok then
						registered = true
						bridgeConnected = true
						backoff = 0.2
						uiHooks.setBridgeState(true, false)
						logActivity("Connected to bridge")
					else
						bridgeConnected = false
						uiHooks.setBridgeState(false, false)
						local waitUntil = os.clock() + backoff
						while os.clock() < waitUntil and not forcePollNow do
							task.wait(0.1)
						end
						forcePollNow = false
						backoff = math.min(4.0, backoff * 1.5)
					end
				else
					local cmd = postJson("/poll", { peer_id = PEER_ID, role = ROLE })
					if cmd == nil then
						registered = false
						bridgeConnected = false
						uiHooks.setBridgeState(false, false)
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
end
