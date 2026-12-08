# vm-fleet-monitor agent: a small read-only health reporter for a Windows VM.
#
# Every few seconds it sends a "beat" to the server: VM uptime, CPU, memory, swapping, disk, GPU and,
# for each watched process, pid / uptime / CPU / memory / handles / responding.
# When a watched process exits it sends an event with Windows' own crash reports (Application Error,
# WER, .NET Runtime), System log errors from the same minutes, the last beats before the exit and,
# optionally, the tail of the process's log file.
#
# It runs outside the watched applications on purpose: when an application crashes, it cannot report
# its own crash, so the heartbeat has to live somewhere else.
#
# Runs as SYSTEM from a scheduled task (see install.ps1). Windows PowerShell 5.1, no modules needed.

param(
    [string]$Config = (Join-Path $PSScriptRoot 'agent.config.json'),
    [switch]$Once
)
$ErrorActionPreference = 'Continue'

$cfg       = Get-Content $Config -Raw | ConvertFrom-Json
$Server    = $cfg.server.TrimEnd('/') + '/api/agent'
$Token     = $cfg.token
$Interval  = if ($cfg.interval_s) { [int]$cfg.interval_s } else { 10 }
$Watch     = @($cfg.watch)            # [{ "name": "notepad", "log_glob": "C:\\path\\*.log", "log_lines": 100 }]
$Home_     = if ($cfg.data_dir) { $cfg.data_dir } else { 'C:\ProgramData\VmFleetAgent' }
$LogFile   = Join-Path $Home_ 'agent.log'
$QueueFile = Join-Path $Home_ 'queue.json'
$Cores     = [Environment]::ProcessorCount
New-Item -ItemType Directory -Force $Home_ | Out-Null

function Write-AgentLog($msg) {
    try {
        Add-Content -Path $LogFile -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $msg) -Encoding UTF8
        if ((Get-Item $LogFile).Length -gt 2MB) { Move-Item $LogFile ($LogFile + '.1') -Force }
    } catch { }
}

function Get-UnixTime { [int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }

# Events that could not be sent wait on disk, so a network outage or an agent restart loses nothing.
$Queue = New-Object System.Collections.ArrayList
try { if (Test-Path $QueueFile) { foreach ($e in (Get-Content $QueueFile -Raw | ConvertFrom-Json)) { [void]$Queue.Add($e) } } } catch { }

function Save-Queue {
    try { ConvertTo-Json -InputObject @($Queue) -Depth 6 | Set-Content $QueueFile -Encoding UTF8 } catch { }
}

function Send-Beat($beat) {
    $events = @($Queue | Select-Object -First 20)
    $body = @{ token = $Token; vm = $env:COMPUTERNAME; beat = $beat; events = $events } | ConvertTo-Json -Depth 8 -Compress
    try {
        $wc = New-Object System.Net.WebClient
        if ($cfg.bypass_proxy) { $wc.Proxy = $null }
        $wc.Headers['Content-Type'] = 'application/json'
        $wc.Encoding = [System.Text.Encoding]::UTF8
        [void]$wc.UploadString($Server, 'POST', $body)
        if ($events.Count -gt 0) {
            for ($i = 0; $i -lt $events.Count; $i++) { $Queue.RemoveAt(0) }
            Save-Queue
        }
        return $true
    } catch {
        Write-AgentLog ('send failed: ' + $_.Exception.Message)
        return $false
    }
}

function Get-TailText($path, $lines) {
    try {
        if (-not $path -or -not (Test-Path $path)) { return $null }
        # the writer still holds the file open: read it shared
        $fs = [System.IO.File]::Open($path, 'Open', 'Read', 'ReadWrite')
        try {
            $len = $fs.Length; $take = [Math]::Min($len, 200000)
            [void]$fs.Seek($len - $take, 'Begin')
            $buf = New-Object byte[] $take
            [void]$fs.Read($buf, 0, $take)
        } finally { $fs.Close() }
        $all = [System.Text.Encoding]::UTF8.GetString($buf) -split "`r?`n"
        return (($all | Select-Object -Last $lines) -join "`n")
    } catch { return ('tail unreadable: ' + $_.Exception.Message) }
}

function Get-CrashReports($procName, $since) {
    # Windows' own word on why a process died: Application Error (1000), WER (1001), .NET Runtime (1026)
    $out = @()
    try {
        $evs = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; Id = 1000, 1001, 1026; StartTime = $since } -ErrorAction SilentlyContinue |
               Where-Object { $_.Message -like ('*' + $procName + '*') } | Select-Object -First 5
        foreach ($e in $evs) {
            $out += @{ time = $e.TimeCreated.ToString('s'); id = $e.Id; source = $e.ProviderName
                       message = $e.Message.Substring(0, [Math]::Min(3000, $e.Message.Length)) }
        }
    } catch { }
    return $out
}

function Get-SystemErrors($since) {
    # the System log around a crash: display driver resets (4101), disk / memory errors, unexpected shutdowns
    $out = @()
    try {
        $evs = Get-WinEvent -FilterHashtable @{ LogName = 'System'; Level = 1, 2; StartTime = $since } -ErrorAction SilentlyContinue | Select-Object -First 8
        foreach ($e in $evs) {
            $m = if ($e.Message) { $e.Message } else { '' }
            $out += @{ time = $e.TimeCreated.ToString('s'); id = $e.Id; source = $e.ProviderName; message = $m.Substring(0, [Math]::Min(600, $m.Length)) }
        }
    } catch { }
    return $out
}

function Get-ExtStats($pids) {
    # performance counters through WMI classes: their names do not depend on the Windows display language
    $x = @{ sys = @{}; proc = @{} }
    try {
        $m = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
        $x.sys.avail_mb = [int]$m.AvailableMBytes
        $x.sys.commit_mb = [int]($m.CommittedBytes / 1MB)
        $x.sys.commit_limit_mb = [int]($m.CommitLimit / 1MB)
        $x.sys.pages_s = [int]$m.PagesPerSec
        $x.sys.page_faults_s = [int]$m.PageFaultsPerSec
    } catch { }
    try { $x.sys.cpu_queue = [int](Get-CimInstance Win32_PerfFormattedData_PerfOS_System).ProcessorQueueLength } catch { }
    try {
        $d = Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk | Where-Object { $_.Name -eq '_Total' }
        $x.sys.disk_busy = [int]$d.PercentDiskTime
        $x.sys.disk_queue = [double]$d.CurrentDiskQueueLength
    } catch { }
    try { $c = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"; $x.sys.c_free_gb = [Math]::Round($c.FreeSpace / 1GB, 1) } catch { }
    try { $x.sys.pagefile_mb = [int](Get-CimInstance Win32_PageFileUsage | Measure-Object -Property CurrentUsage -Sum).Sum } catch { }
    try {
        $g = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop | Where-Object { $_.Name -like '*engtype_3D*' }
        $x.sys.gpu3d = [int](($g | Measure-Object -Property UtilizationPercentage -Sum).Sum)
        foreach ($id in $pids) {
            $x.proc[[string]$id] = @{ gpu3d = [int](($g | Where-Object { $_.Name -like ('pid_' + $id + '_*') } | Measure-Object -Property UtilizationPercentage -Sum).Sum) }
        }
    } catch { }
    try {
        foreach ($pp in (Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object { $pids -contains [int]$_.IDProcess })) {
            $k = [string]$pp.IDProcess
            if (-not $x.proc[$k]) { $x.proc[$k] = @{} }
            $x.proc[$k].private_mb = [int]($pp.PrivateBytes / 1MB)
            $x.proc[$k].page_faults_s = [int]$pp.PageFaultsPersec
            $x.proc[$k].threads = [int]$pp.ThreadCount
            $x.proc[$k].handles = [int]$pp.HandleCount
            $x.proc[$k].io_kb_s = [int]($pp.IODataBytesPersec / 1KB)
        }
    } catch { }
    return $x
}

$Recent = New-Object System.Collections.ArrayList   # the last beats: sent along with an exit, to see the minutes before it
$LastLoop = $null
$Known = @{}                                         # name -> @{ pid; start; path; cpu; mem; cpuTime; cpuAt }
$StartedAt = Get-Date
Write-AgentLog ('agent started on ' + $env:COMPUTERNAME)

while ($true) {
    $now = Get-Date
    if ($LastLoop) {
        # the loop sleeps $Interval s: a much longer gap means the whole VM was frozen (the host starved it)
        $gap = ($now - $LastLoop).TotalSeconds
        if ($gap -gt 2 * $Interval + 10) {
            [void]$Queue.Add(@{ id = ('stall-' + (Get-UnixTime)); ts = (Get-UnixTime); kind = 'stall'; proc = ''; gap_s = [int]$gap })
            Save-Queue
            Write-AgentLog ('VM stalled: ' + [int]$gap + ' s between two agent loops')
        }
    }
    $LastLoop = $now

    $procs = @{}
    foreach ($w in $Watch) {
        $p = Get-Process -Name $w.name -ErrorAction SilentlyContinue | Sort-Object StartTime | Select-Object -First 1
        if ($p) { $procs[$w.name] = $p }
    }

    # exits and starts
    foreach ($w in $Watch) {
        $name = $w.name
        $was = $Known[$name]
        $p = $procs[$name]
        if ($was -and (-not $p -or $p.Id -ne $was.pid)) {
            $ranFor = [int]($now - $was.start).TotalSeconds
            $ev = @{ id = ('exit-' + $name + '-' + $was.pid + '-' + (Get-UnixTime)); ts = (Get-UnixTime); kind = 'exit'; proc = $name
                     pid = $was.pid; ran_seconds = $ranFor; last_cpu = $was.cpu; last_mem_mb = $was.mem
                     crash = @(Get-CrashReports $name ($now.AddMinutes(-3)))
                     system_errors = @(Get-SystemErrors ($now.AddMinutes(-3)))
                     recent = @($Recent) }
            if ($w.log_glob) {
                $last = Get-ChildItem $w.log_glob -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
                $n = if ($w.log_lines) { [int]$w.log_lines } else { 100 }
                if ($last) { $ev.log_file = $last.Name; $ev.log_tail = Get-TailText $last.FullName $n }
            }
            [void]$Queue.Add($ev); Save-Queue
            Write-AgentLog ($name + ' exited (pid ' + $was.pid + ', ran ' + $ranFor + ' s, crash reports: ' + $ev.crash.Count + ')')
            $Known.Remove($name)
        }
        if ($p -and (-not $Known[$name])) {
            $path = $null; try { $path = $p.MainModule.FileName } catch { try { $path = $p.Path } catch { } }
            $Known[$name] = @{ pid = $p.Id; start = $p.StartTime; path = $path; cpu = 0; mem = 0; cpuTime = $p.TotalProcessorTime.TotalSeconds; cpuAt = $now }
            [void]$Queue.Add(@{ id = ('start-' + $name + '-' + $p.Id); ts = (Get-UnixTime); kind = 'start'; proc = $name; pid = $p.Id; path = $path })
            Save-Queue
            Write-AgentLog ($name + ' running (pid ' + $p.Id + ')')
        }
    }

    # per-process CPU (% of the whole VM) and memory
    $procBeat = @{}
    foreach ($w in $Watch) {
        $name = $w.name
        $p = $procs[$name]; $k = $Known[$name]
        if ($p -and $k) {
            $t = $p.TotalProcessorTime.TotalSeconds
            $dt = ($now - $k.cpuAt).TotalSeconds
            if ($dt -gt 0) { $k.cpu = [Math]::Round(100.0 * ($t - $k.cpuTime) / $dt / $Cores, 1) }
            $k.cpuTime = $t; $k.cpuAt = $now
            $k.mem = [int]($p.WorkingSet64 / 1MB)
            $procBeat[$name] = @{ pid = $p.Id; up_s = [int]($now - $k.start).TotalSeconds; cpu = $k.cpu; mem_mb = $k.mem; responding = $p.Responding }
        }
    }

    $sys = @{}
    try {
        $os = Get-CimInstance Win32_OperatingSystem
        $sys.uptime_s = [int]($now - $os.LastBootUpTime).TotalSeconds
        $sys.mem_free_mb = [int]($os.FreePhysicalMemory / 1024)
        $sys.mem_total_mb = [int]($os.TotalVisibleMemorySize / 1024)
    } catch { }
    try { $sys.cpu = [int](Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average } catch { }

    $ext = Get-ExtStats @($procs.Values | ForEach-Object { $_.Id })
    foreach ($kv in $ext.sys.GetEnumerator()) { $sys[$kv.Key] = $kv.Value }
    foreach ($name in @($procBeat.Keys)) {
        $more = $ext.proc[[string]$procBeat[$name].pid]
        if ($more) { foreach ($kv in $more.GetEnumerator()) { $procBeat[$name][$kv.Key] = $kv.Value } }
    }
    $beat = @{ ts = (Get-UnixTime); agent_up_s = [int]($now - $StartedAt).TotalSeconds; sys = $sys; procs = $procBeat; queue = $Queue.Count }
    [void]$Recent.Add($beat)
    while ($Recent.Count -gt 30) { $Recent.RemoveAt(0) }
    [void](Send-Beat $beat)
    if ($Once) { break }
    Start-Sleep -Seconds $Interval
}
