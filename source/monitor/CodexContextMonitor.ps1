#requires -Version 5.1
[CmdletBinding()]
param(
    [string] $ThreadId = $env:CODEX_THREAD_ID,
    [string] $CodexHome = $(if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }),
    [ValidateRange(1, 100)] [int] $ObserveAt = 40,
    [ValidateRange(1, 100)] [int] $HandoffAt = 60,
    [ValidateRange(1, 100)] [int] $UrgentAt = 80,
    [ValidateRange(0, 100)] [int] $SaveAt = 30,
    [ValidateRange(0, 100)] [int] $QuotaHandoffAt = 15,
    [ValidateRange(1, 60)] [int] $PollSeconds = 3,
    [switch] $Once,
    [string] $P2AFeed,
    [switch] $P2AStdio
)

$ErrorActionPreference = 'Stop'
if ($ObserveAt -ge $HandoffAt -or $HandoffAt -ge $UrgentAt -or $QuotaHandoffAt -ge $SaveAt) {
    throw '上下文阈值应满足 观察 < 交接 < 高优先级，额度阈值应满足 交接 < 保存断点。'
}
$sessionRoot = Join-Path $CodexHome 'sessions'

function ConvertTo-ThreadId($Value) {
    if ($Value -match '^\s*(?:codex://threads/)?([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\s*$') {
        return $Matches[1].ToLowerInvariant()
    }
}

function New-MonitorState($Id) {
    @{
        Id = $Id; Path = $null; Offset = 0L; NextSearch = [datetime]::MinValue
        Context = $null; PendingWindow = $null; Request = $null; Total = $null; Quota = $null
        Status = 'Unknown'; StatusAt = $null; TurnId = $null
        ContextAlert = 0; CompletedHandoff = $false; QuotaAlert = 0; QuotaCycle = $null
    }
}

function Get-TokenNumber($Value) {
    if (($Value -is [long] -or $Value -is [int]) -and $Value -ge 0) { return [long] $Value }
    return $null
}

function Get-CurrentContextPercent($State) {
    if (-not $State.PendingWindow -and $State.Context.Window -gt 0) {
        return 100.0 * $State.Context.Tokens / $State.Context.Window
    }
    return $null
}

function Write-P2AProjection($State, $Event) {
    if (-not $feedWriter -or $State.Id -ne $feedId -or $State.FeedStopped) { return }
    $ordinal = Get-TokenNumber $Event.ordinal
    if ($null -eq $ordinal) { return }
    $p = $Event.payload
    $row = @{ type = $Event.type; ordinal = $ordinal; payload = @{} }
    if ($Event.timestamp) {
        try { $row.timestamp = ([datetimeoffset] $Event.timestamp).ToUniversalTime().ToString('o') } catch {}
    }
    if ($Event.type -eq 'compacted') {
        # The replacement history is never exported.
    } elseif ($Event.type -eq 'turn_context') {
        if ($p.model -cmatch '^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$') { $row.payload.model = $p.model }
    } elseif ($Event.type -eq 'event_msg' -and $p.type -in 'token_count', 'task_started', 'turn_started',
                    'thread_settings_applied', 'context_compacted') {
        $row.payload.type = $p.type
        if ($p.type -eq 'token_count' -and $p.info) {
            $info = @{ model_context_window = (Get-TokenNumber $p.info.model_context_window) }
            foreach ($field in 'total_token_usage', 'last_token_usage') {
                if (-not $p.info.$field) { continue }
                $counts = @{}
                foreach ($key in 'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                        'output_tokens', 'reasoning_output_tokens', 'total_tokens') {
                    $count = Get-TokenNumber ($p.info.$field.$key)
                    if ($null -ne $count) { $counts[$key] = $count }
                }
                $info[$field] = $counts
            }
            if ($p.info.last_usage_includes_reasoning -is [bool]) {
                $info.last_usage_includes_reasoning = $p.info.last_usage_includes_reasoning
            }
            $row.payload.info = $info
        } elseif ($p.type -in 'task_started', 'turn_started') {
            $row.payload.model_context_window = Get-TokenNumber $p.model_context_window
        } elseif ($p.type -eq 'thread_settings_applied' -and $p.model -cmatch '^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$') {
            $row.payload.model = $p.model
        }
    } else { return }
    try { $feedWriter.WriteLine(($row | ConvertTo-Json -Depth 6 -Compress)) }
    catch {
        $State.FeedStopped = $true
        Write-Warning 'P2A 脱敏文件写入失败，现有上下文监测继续。'
    }
}

function Read-MonitorEvent($State, [string] $Line, [switch] $TrackCompletion) {
    if ($Line -cnotmatch '"(?:token_count|task_started|turn_started|task_complete|turn_complete|turn_aborted|compacted|context_compacted)"' -and
        (-not $feedWriter -or $Line -cnotmatch '"(?:turn_context|thread_settings_applied)"')) { return }
    try { $event = ConvertFrom-Json -InputObject $Line -ErrorAction Stop } catch { return }
    Write-P2AProjection $State $event
    [datetimeoffset] $at = [datetimeoffset]::MinValue
    if ($event.timestamp -is [datetime]) { $at = [datetimeoffset] $event.timestamp }
    elseif (-not [datetimeoffset]::TryParse([string] $event.timestamp, [ref] $at)) { return }
    $eventData = $event.payload
    if ($event.type -eq 'compacted' -or ($event.type -eq 'event_msg' -and $eventData.type -eq 'context_compacted')) {
        $State.Context = $null
        $State.ContextAlert = 0
        $State.CompletedHandoff = $false
        return
    }
    if ($event.type -ne 'event_msg') { return }

    switch ($eventData.type) {
        { $_ -in 'task_started', 'turn_started' } {
            $announcedWindow = Get-TokenNumber $eventData.model_context_window
            if ($announcedWindow -gt 0 -and ($State.PendingWindow -or
                ($State.Context.Window -gt 0 -and $announcedWindow -ne $State.Context.Window))) {
                $State.PendingWindow = $announcedWindow
            }
            $State.TurnId = $eventData.turn_id
            $State.Status = 'Running'
            $State.StatusAt = $at
        }
        { $_ -in 'task_complete', 'turn_complete', 'turn_aborted' } {
            if ($State.TurnId -and $eventData.turn_id -and $State.TurnId -ne $eventData.turn_id) { return }
            if ($eventData.type -eq 'turn_aborted') { $State.Status = 'Interrupted' }
            elseif ($State.Status -eq 'Interrupted') { return }
            else {
                $State.Status = 'Completed'
                if ($TrackCompletion -and $State.ContextAlert -lt 2) {
                    $percent = Get-CurrentContextPercent $State
                    if ($null -ne $percent -and $percent -ge $HandoffAt -and $percent -lt $UrgentAt) {
                        $State.CompletedHandoff = $true
                    }
                }
            }
            $State.TurnId = $eventData.turn_id
            $State.StatusAt = $at
        }
        'token_count' {
            $info = $eventData.info
            $last = $info.last_token_usage
            $contextTokens = Get-TokenNumber $last.total_tokens
            $window = Get-TokenNumber $info.model_context_window
            $total = Get-TokenNumber $info.total_token_usage.total_tokens
            if ($null -ne $contextTokens -and (-not $State.PendingWindow -or $window -eq $State.PendingWindow) -and
                ($State.PendingWindow -or $null -eq $State.Context -or $contextTokens -ne $State.Context.Tokens -or
                $window -ne $State.Context.Window -or ($null -ne $total -and $total -ne $State.Total))) {
                $State.Context = @{ Tokens = $contextTokens; Window = $window; At = $at }
                $State.PendingWindow = $null
            }

            # Compaction snapshots can report context size with zero request input and unchanged cumulative usage.
            $inputTokens = Get-TokenNumber $last.input_tokens
            if ($inputTokens -gt 0 -and $null -ne $total -and ($null -eq $State.Total -or $total -gt $State.Total)) {
                $cached = Get-TokenNumber $last.cached_input_tokens
                if ($cached -gt $inputTokens) { $cached = $null }
                $State.Request = @{ Input = $inputTokens; Hit = $cached; At = $at }
            }
            if ($null -ne $total) { $State.Total = $total }

            $limits = $eventData.rate_limits
            if ($limits.limit_id -cne 'codex') { return }
            $windows = @($limits.primary, $limits.secondary) | Where-Object { $_.window_minutes -eq 300 }
            if (@($windows).Count -ne 1) { return }
            $limit = $windows
            $used = $limit.used_percent
            $reset = Get-TokenNumber $limit.resets_at
            if (($used -is [double] -or $used -is [decimal] -or $used -is [long] -or $used -is [int]) -and
                $used -ge 0 -and $used -le 100 -and $reset -le 253402300799 -and $reset -gt $at.ToUnixTimeSeconds()) {
                $State.Quota = @{ Remaining = 100.0 - $used; Reset = [datetimeoffset]::FromUnixTimeSeconds($reset); At = $at }
            }
        }
    }
}

function Get-P2ACursorMark($OpenFile, [long] $Offset) {
    $size = [int][Math]::Min($Offset, 512)
    $bytes = [byte[]]::new($size)
    $OpenFile.Position = $Offset - $size
    $i = 0
    while ($i -lt $size) {
        $n = $OpenFile.Read($bytes, $i, $size-$i)
        if ($n -eq 0) { throw 'Incomplete cursor boundary.' }
        $i += $n
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { [Convert]::ToBase64String($sha.ComputeHash($bytes)) } finally { $sha.Dispose() }
}

function Update-MonitorLog($State, [switch] $ExistingOnly, [int] $LineBudget=0) {
    $initialRead = $false
    if (-not $State.Path -or -not [IO.File]::Exists($State.Path)) {
        if ($State.Path) { $State.Path = $null; $State.NextSearch = [datetime]::MinValue }
        if ($ExistingOnly -or [datetime]::UtcNow -lt $State.NextSearch) { return $false }
        $State.NextSearch = [datetime]::UtcNow.AddSeconds(15)
        $file = Get-ChildItem -LiteralPath $sessionRoot -File -Recurse -Filter "rollout-*-$($State.Id).jsonl" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
        if (-not $file) { return $false }
        if ($feedWriter -and $State.Id -eq $feedId) {
            if ($State.FeedHadRollout) {
                $State.FeedStopped = $true
                Write-Warning '所选会话日志已切换，暂停向当前 P2A 脱敏文件追加。'
            }
            $State.FeedHadRollout = $true
        }
        $fresh = New-MonitorState $State.Id
        foreach ($key in 'Offset', 'Context', 'PendingWindow', 'Request', 'Total', 'Quota', 'Status', 'StatusAt', 'TurnId', 'CompletedHandoff') {
            $State[$key] = $fresh[$key]
        }
        $State.Path = $file.FullName
        $initialRead = $true
    }
    try {
        $stream = [IO.File]::Open($State.Path, 'Open', 'Read', ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    } catch [IO.IOException] { return $false }
    catch [UnauthorizedAccessException] { return $false }
    try {
        $length = $stream.Length
        if ($LineBudget) {
            $reader = [IO.StreamReader]::new($stream, [text.encoding]::UTF8, $true, 1024, $true)
            try { $head = $reader.ReadLine() } finally { $reader.Dispose() }
            if (-not $head) { return $false }
            $header = ConvertFrom-Json -InputObject $head
            if ($header.type -ne 'session_meta' -or $header.payload.id -ne $State.Id) {
                $State.Blocked = $true
                return $false
            }
            $sha = [Security.Cryptography.SHA256]::Create()
            try { $signature = [Convert]::ToBase64String($sha.ComputeHash([text.encoding]::UTF8.GetBytes($head))) }
            finally { $sha.Dispose() }
            $prior = $State.ExpectedCursor
            if ($prior -and ($prior.signature -ne $signature -or $length -lt $State.Offset -or
                    (Get-P2ACursorMark $stream $State.Offset) -ne $prior.boundary)) {
                $State.Blocked = $true
                return $false
            }
            $meta = $header.payload
            $origin = 'unknown'
            $forkKeys = @($meta.PSObject.Properties.Name | Where-Object { $_ -match 'fork|history_base|history_start|parent_thread' })
            if ($meta.parent_thread_id -or $meta.source.subagent -or $meta.subagent_history_start_ordinal -ne $null -or
                $meta.thread_source -eq 'subagent') { $origin = 'child' }
            elseif ($meta.source -is [string] -and $meta.source -in 'cli','vscode','exec','appServer' -and
                -not @($forkKeys | Where-Object { $null -ne $meta.$_ }).Count) { $origin = 'root' }
            $State.Origin = $origin
            $State.Signature = $signature
        }
        if ($length -lt $State.Offset) {
            $State.Path = $null
            $State.NextSearch = [datetime]::MinValue
            return $false
        }
        if ($length -eq $State.Offset) {
            if ($LineBudget) { $State.Boundary = Get-P2ACursorMark $stream $State.Offset }
            return $true
        }
        $stream.Position = $State.Offset
        $remaining = $LineBudget
        $buffer = [byte[]]::new(65536)
        $line = [IO.MemoryStream]::new()
        try {
            :scan while ($stream.Position -lt $length) {
                $base = $stream.Position
                $read = $stream.Read($buffer, 0, [int] [math]::Min($buffer.Length, $length - $base))
                if (-not $read) { break }
                $start = 0
                while ($start -lt $read) {
                    $newline = [array]::IndexOf($buffer, [byte] 10, $start, $read - $start)
                    if ($newline -lt 0) { $line.Write($buffer, $start, $read - $start); break }
                    if ($line.Length) {
                        $line.Write($buffer, $start, $newline - $start)
                        $text = [text.encoding]::UTF8.GetString($line.GetBuffer(), 0, [int] $line.Length)
                        $line.SetLength(0)
                    } else {
                        $text = [text.encoding]::UTF8.GetString($buffer, $start, $newline - $start)
                    }
                    if ($State.Offset -eq 0) { $text = $text.TrimStart([char] 0xfeff) }
                    Read-MonitorEvent $State $text -TrackCompletion:(-not $initialRead)
                    $start = $newline + 1
                    # A line that is still being written is retried from its first byte next poll.
                    $State.Offset = $base + $start
                    if ($LineBudget -and (--$remaining -eq 0)) { break scan }
                }
            }
        } finally { $line.Dispose() }
        if ($LineBudget) { $State.Boundary = Get-P2ACursorMark $stream $State.Offset }
        return $true
    } catch [IO.IOException] { return $false }
    finally { $stream.Dispose() }
}

function Invoke-P2ARolloutBatch($Request, $Paths) {
    $id = ConvertTo-ThreadId $Request.id
    if (-not $id) { return @{status='invalid_selection'} }
    $path = $Paths[$id]
    if (-not $path -or -not [IO.File]::Exists($path)) {
        $path = $null
        $matches = @(Get-ChildItem -LiteralPath $sessionRoot -File -Recurse -Filter "rollout-*-$id.jsonl" -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match ("^rollout-[0-9T-]+-" + $id + "\.jsonl$") } | Select-Object -First 2)
        if ($matches.Count -eq 0) { return @{status='waiting_source'} }
        if ($matches.Count -gt 1) { return @{status='ambiguous_source'} }
        $file = $matches[0]
        if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { return @{status='invalid_source'} }
        $dir = $file.Directory
        $rootDir = [IO.Path]::GetFullPath($sessionRoot)
        while ($dir -and $dir.FullName -ne $rootDir) {
            if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { return @{status='invalid_source'} }
            $dir = $dir.Parent
        }
        if (-not $dir -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return @{status='invalid_source'} }
        $path = $Paths[$id] = $file.FullName
    }
    $state = New-MonitorState $id
    $state.Path = $path
    if ($Request.cursor) {
        $state.ExpectedCursor = $Request.cursor
        $state.Offset = [long]$Request.cursor.offset
    }
    $feedId = $id
    $feedWriter = [IO.StringWriter]::new()
    try {
        if (-not (Update-MonitorLog $state -ExistingOnly -LineBudget 2000)) {
            return @{status=$(if ($state.Blocked) { 'source_changed' } else { 'waiting_source' })}
        }
        if (-not $state.Offset) { return @{status='waiting_source'} }
        return @{ status='ready'; origin=$state.Origin
            cursor=@{kind='codex_rollout'; offset=$state.Offset; signature=$state.Signature; boundary=$state.Boundary}
            rows=@($feedWriter.ToString().Split([char]10) | Where-Object { $_.Trim() }) }
    } finally { $feedWriter.Dispose() }
}

if ($P2AStdio) {
    [Console]::InputEncoding = [text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = [text.UTF8Encoding]::new($false)
    $paths = @{}
    while ($null -ne ($requestLine = [Console]::ReadLine())) {
        try {
            $result = Invoke-P2ARolloutBatch (ConvertFrom-Json -InputObject $requestLine) $paths
            [Console]::WriteLine(($result | ConvertTo-Json -Depth 5 -Compress))
        } catch { [Console]::WriteLine('{"status":"invalid_source"}') }
    }
    return
}

function Get-MonitorSnapshot($State, [datetimeoffset] $Now) {
    $context = $State.Context
    $contextPercent = Get-CurrentContextPercent $State
    $request = $State.Request
    $miss = $null
    $hitPercent = $null
    if ($null -ne $request.Hit) {
        $miss = $request.Input - $request.Hit
        $hitPercent = 100.0 * $request.Hit / $request.Input
    }
    $quota = $State.Quota
    $remaining = $null
    if ($quota -and $Now -lt $quota.Reset) { $remaining = $quota.Remaining }
    $alerts = @()
    $contextLevel = 0
    $contextText = $null
    if ($contextPercent -ge $UrgentAt) {
        $contextLevel = 3; $contextText = "高优先级：上下文已达到 $UrgentAt%，请优先安排交接。"
    } elseif ($State.CompletedHandoff -or ($contextPercent -ge $HandoffAt -and $State.Status -eq 'Completed')) {
        $contextLevel = 2; $contextText = "回合结束时上下文已达到 $HandoffAt%，建议交接。"
    } elseif ($contextPercent -ge $ObserveAt) {
        $contextLevel = 1; $contextText = "上下文已达到 $ObserveAt%，请留意占用。"
    }
    if ($contextLevel -gt $State.ContextAlert) { $alerts += $contextText; $State.ContextAlert = $contextLevel }
    $State.CompletedHandoff = $false

    if ($quota -and $quota.Reset -ne $State.QuotaCycle) { $State.QuotaCycle = $quota.Reset; $State.QuotaAlert = 0 }
    if ($null -ne $remaining) {
        if ($remaining -le $QuotaHandoffAt -and $State.QuotaAlert -lt 2) {
            $alerts += "5 小时额度剩余不超过 $QuotaHandoffAt%，建议保存断点并交接。"
            $State.QuotaAlert = 2
        } elseif ($remaining -le $SaveAt -and $State.QuotaAlert -eq 0) {
            $alerts += "5 小时额度剩余不超过 $SaveAt%，请保存断点。"
            $State.QuotaAlert = 1
        }
    }
    [pscustomobject] @{
        ThreadId = $State.Id
        ContextTokens = $context.Tokens; WindowTokens = $context.Window; ContextPercent = $contextPercent
        ContextSampleAt = $context.At; PendingWindowTokens = $State.PendingWindow; SessionTotalTokens = $State.Total
        LastInputTokens = $request.Input; CacheHitTokens = $request.Hit; CacheMissTokens = $miss
        CacheHitPercent = $hitPercent; RequestSampleAt = $request.At
        QuotaRemainingPercent = $remaining; QuotaSampleAt = $quota.At; QuotaResetAt = $quota.Reset
        TaskStatus = $State.Status; TaskStatusAt = $State.StatusAt
        HandoffPending = ($null -ne $contextPercent -and $contextPercent -ge $HandoffAt -and
            $contextPercent -lt $UrgentAt -and $State.Status -eq 'Running' -and $State.ContextAlert -lt 2)
        Alerts = $alerts
    }
}

$initialId = ConvertTo-ThreadId $ThreadId
if ($ThreadId -and -not $initialId) { throw '会话 ID 格式无效。请输入会话 UUID 或 codex://threads/ 链接。' }
$feedWriter = $null
$feedId = $null
if ($P2AFeed) {
    if (-not $initialId -or -not $PSBoundParameters.ContainsKey('ThreadId')) { throw '导出需显式指定 -ThreadId。' }
    $target = [IO.Path]::GetFullPath($P2AFeed)
    $fh = [IO.File]::Open($target, 'CreateNew', 'Write', [IO.FileShare]::Read)
    $feedWriter = [IO.StreamWriter]::new($fh, [text.UTF8Encoding]::new($false))
    $feedWriter.AutoFlush = $true
    $feedId = $initialId
    $feedWriter.WriteLine((@{ type = 'p2a_feed'; version = 1; generation = [guid]::NewGuid().ToString('N') } |
            ConvertTo-Json -Compress))
}
if ($Once) {
    if (-not $initialId) { throw '请使用 -ThreadId 指定会话，或从 Codex 会话终端启动。' }
    $state = New-MonitorState $initialId
    try {
        if (-not (Update-MonitorLog $state)) { throw '未找到或无法读取所选会话的本地日志。' }
    } finally { if ($feedWriter) { $feedWriter.Dispose() } }
    $snapshot = Get-MonitorSnapshot $state ([datetimeoffset]::UtcNow)
    foreach ($field in 'ContextSampleAt', 'RequestSampleAt', 'QuotaSampleAt', 'QuotaResetAt', 'TaskStatusAt') {
        if ($null -ne $snapshot.$field) { $snapshot.$field = $snapshot.$field.ToString('o') }
    }
    $snapshot | ConvertTo-Json -Depth 4
    return
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()

function Format-Metric($Value, [string] $Format = 'N0') {
    if ($null -eq $Value) { return '未知' }
    return $Value.ToString($Format)
}

function Format-MetricTime($Value) {
    if ($null -eq $Value) { return '未知' }
    return $Value.LocalDateTime.ToString('MM-dd HH:mm:ss')
}

$form = [Windows.Forms.Form]::new()
$form.Text = 'Codex 上下文健康监控器'
$form.Font = [Drawing.Font]::new('Segoe UI', 10)
$form.AutoScaleMode = 'Dpi'
$form.StartPosition = 'CenterScreen'
$form.ClientSize = [Drawing.Size]::new(590, 468)
$form.MinimumSize = [Drawing.Size]::new(530, 460)
$layout = [Windows.Forms.TableLayoutPanel]::new()
$layout.Dock = 'Fill'
$layout.Padding = [Windows.Forms.Padding]::new(14)
$layout.ColumnCount = 1
$layout.AutoScroll = $true
$form.Controls.Add($layout)

function Add-MonitorRow([string] $Text) {
    $label = [Windows.Forms.Label]::new()
    $label.AutoSize = $true
    $label.Margin = [Windows.Forms.Padding]::new(3, 5, 3, 3)
    $label.Text = $Text
    $layout.Controls.Add($label)
    return $label
}

$null = Add-MonitorRow '要监控的会话（ID 或 Codex 会话链接）'
$selector = [Windows.Forms.TableLayoutPanel]::new()
$selector.ColumnCount = 2
$selector.RowCount = 1
$selector.AutoSize = $true
$selector.Dock = 'Top'
[void] $selector.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('Percent', 100))
[void] $selector.ColumnStyles.Add([Windows.Forms.ColumnStyle]::new('AutoSize'))
$threadBox = [Windows.Forms.TextBox]::new()
$threadBox.Dock = 'Fill'
$threadBox.Text = $initialId
$selector.Controls.Add($threadBox, 0, 0)
$bind = [Windows.Forms.Button]::new()
$bind.Text = '监控此会话'
$bind.AutoSize = $true
$selector.Controls.Add($bind, 1, 0)
$layout.Controls.Add($selector)
$form.AcceptButton = $bind

$contextRow = Add-MonitorRow '上下文占用：未知'
$contextTimeRow = Add-MonitorRow '上下文采样：未知'
$requestRow = Add-MonitorRow '最近模型请求：未知'
$requestTimeRow = Add-MonitorRow '请求采样：未知'
$totalRow = Add-MonitorRow '会话累计用量：未知'
$quotaRow = Add-MonitorRow '5 小时剩余额度：未知'
$quotaTimeRow = Add-MonitorRow '额度采样：未知'
$taskRow = Add-MonitorRow '最近回合状态：未知'
$pendingRow = Add-MonitorRow ''
$alertRow = Add-MonitorRow '暂无提醒'
$alertRow.ForeColor = [Drawing.Color]::DarkRed
$alertRow.MaximumSize = [Drawing.Size]::new(475, 0)

$tray = [Windows.Forms.NotifyIcon]::new()
$tray.Icon = [Drawing.SystemIcons]::Information
$tray.Text = 'Codex 上下文健康监控器'
$trayMenu = [Windows.Forms.ContextMenuStrip]::new()
$openItem = $trayMenu.Items.Add('打开监控窗口')
$exitItem = $trayMenu.Items.Add('退出监控')
$tray.ContextMenuStrip = $trayMenu
$tray.Visible = $true

function Show-MonitorWindow {
    $form.WindowState = 'Normal'
    $form.Show()
    $form.Activate()
}

$tray.Add_DoubleClick({ Show-MonitorWindow })
$openItem.Add_Click({ Show-MonitorWindow })
$exitItem.Add_Click({ [Windows.Forms.Application]::Exit() })
$form.Add_FormClosing({
    param($sender, $eventArgs)
    if ($eventArgs.CloseReason -eq [Windows.Forms.CloseReason]::UserClosing) {
        $eventArgs.Cancel = $true
        $sender.Hide()
    }
})
$ui = @{ State = $null; Sessions = @{}; InitialRead = $null }

# The initial read owns its session state until the UI collects the result.
$initialReadScript = @'
param($State, $sessionRoot, $HandoffAt, $UrgentAt, $feedWriter, $feedId)
$ErrorActionPreference = 'Stop'
'@
foreach ($name in 'New-MonitorState', 'Get-TokenNumber', 'Get-CurrentContextPercent', 'Write-P2AProjection', 'Read-MonitorEvent', 'Update-MonitorLog') {
    $definition = (Get-Item -LiteralPath "Function:$name").Definition
    $initialReadScript += "`nfunction $name {`n$definition`n}"
}
$initialReadScript += "`n" + 'Update-MonitorLog $State'

function Show-MonitorSnapshot {
    $state = $ui.State
    $quotaUnknown = '未知'
    $status = '未知'
    $ready = $false
    if ($ui.InitialRead -and $ui.InitialRead.Operation.IsCompleted) {
        $job = $ui.InitialRead
        $succeeded = $false
        try {
            $result = $job.Reader.EndInvoke($job.Operation)
            $succeeded = $result.Count -eq 1 -and $result[0] -eq $true
        } catch {
            Write-Verbose $_.Exception.Message
        } finally {
            $job.Reader.Dispose()
            $ui.InitialRead = $null
        }
        if (-not $succeeded) { $job.State.Path = $null }
        $ready = $succeeded -and [object]::ReferenceEquals($state, $job.State)
    }
    if ($state -and -not $ui.InitialRead -and -not $ready) {
        if ($state.Path) { $ready = Update-MonitorLog $state -ExistingOnly }
        if (-not $state.Path -and [datetime]::UtcNow -ge $state.NextSearch) {
            $reader = [powershell]::Create()
            [void] $reader.AddScript($initialReadScript).AddArgument($state).AddArgument($sessionRoot).AddArgument($HandoffAt).AddArgument($UrgentAt)
            [void] $reader.AddArgument($feedWriter).AddArgument($feedId)
            $ui.InitialRead = @{ Reader = $reader; Operation = $reader.BeginInvoke(); State = $state }
        }
    }
    $timer.Interval = if ($ui.InitialRead) { 100 } else { 1000 * $PollSeconds }

    if ($ready) {
        $snap = Get-MonitorSnapshot $state ([datetimeoffset]::UtcNow)
        switch ($snap.TaskStatus) {
            'Running' { $status = '已启动，日志尚无结束记录' }
            'Completed' { $status = '已完成' }
            'Interrupted' { $status = '已中止' }
        }
        if ($snap.QuotaResetAt -and $null -eq $snap.QuotaRemainingPercent) { $quotaUnknown = '未知（已到重置时间，等待新日志）' }
        if ($snap.Alerts.Count) {
            $message = $snap.Alerts -join [environment]::NewLine
            $alertRow.Text = "最近提醒 · $(Get-Date -Format HH:mm:ss)`r`n$message"
            $tray.ShowBalloonTip(5000, 'Codex 上下文提醒', $message, [Windows.Forms.ToolTipIcon]::Warning)
        }
    } else {
        $snap = $null
        if ($ui.InitialRead) { $status = '正在读取本地会话日志' }
        elseif ($state) { $status = '等待可读取的本地会话日志' }
    }

    if ($snap.PendingWindowTokens) {
        $contextRow.Text = '上下文占用：等待新窗口采样（{0} Token）' -f (Format-Metric $snap.PendingWindowTokens)
        $contextTimeRow.Text = '上次采样：{0} / {1} Token · {2}' -f (Format-Metric $snap.ContextTokens),
            (Format-Metric $snap.WindowTokens), (Format-MetricTime $snap.ContextSampleAt)
    } else {
        $contextRatio = if ($null -eq $snap.ContextPercent) { '比例未知' } else { Format-Metric ($snap.ContextPercent / 100) 'P1' }
        $contextRow.Text = '上下文占用：{0} / {1} Token（{2}）' -f (Format-Metric $snap.ContextTokens), (Format-Metric $snap.WindowTokens), $contextRatio
        $contextTimeRow.Text = '上下文采样：' + (Format-MetricTime $snap.ContextSampleAt)
    }
    $hitRatio = if ($null -eq $snap.CacheHitPercent) { '未知' } else { Format-Metric ($snap.CacheHitPercent / 100) 'P1' }
    $requestRow.Text = '最近模型请求：输入 {0} · 命中 {1} · 未命中 {2} · 命中率 {3}' -f (Format-Metric $snap.LastInputTokens),
        (Format-Metric $snap.CacheHitTokens), (Format-Metric $snap.CacheMissTokens), $hitRatio
    $requestTimeRow.Text = '请求采样：' + (Format-MetricTime $snap.RequestSampleAt)
    $totalRow.Text = '会话累计用量：{0} Token' -f (Format-Metric $snap.SessionTotalTokens)
    $quotaText = if ($null -eq $snap.QuotaRemainingPercent) { $quotaUnknown } else { Format-Metric ($snap.QuotaRemainingPercent / 100) 'P1' }
    $quotaRow.Text = '5 小时剩余额度：' + $quotaText
    $quotaTimeRow.Text = '额度采样：{0} · 重置：{1}' -f (Format-MetricTime $snap.QuotaSampleAt), (Format-MetricTime $snap.QuotaResetAt)
    $taskRow.Text = '最近回合状态：{0} · {1}' -f $status, (Format-MetricTime $snap.TaskStatusAt)
    $pendingRow.Text = if ($snap.HandoffPending) { '达到交接阈值，将在回合完成后提醒。' } else { '' }
}

$bind.Add_Click({
    $id = ConvertTo-ThreadId $threadBox.Text
    if (-not $id) { [void] [Windows.Forms.MessageBox]::Show($form, '请输入会话 UUID 或 codex://threads/ 链接。', $form.Text); return }
    if ($ui.State.Id -ne $id) {
        if (-not $ui.Sessions.ContainsKey($id)) { $ui.Sessions[$id] = New-MonitorState $id }
        $ui.State = $ui.Sessions[$id]
        $alertRow.Text = '暂无新提醒'
    }
    $threadBox.Text = $id
    Show-MonitorSnapshot
})
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 1000 * $PollSeconds
$timer.Add_Tick({ if ($ui.State) { Show-MonitorSnapshot } })
$form.Add_Shown({ if ($initialId) { $bind.PerformClick() }; $timer.Start() })
try { [Windows.Forms.Application]::Run($form) }
finally {
    $timer.Dispose()
    if ($ui.InitialRead) { $ui.InitialRead.Reader.Dispose() }
    $tray.Dispose()
    $trayMenu.Dispose()
    $form.Dispose()
    if ($feedWriter) { $feedWriter.Dispose() }
}
