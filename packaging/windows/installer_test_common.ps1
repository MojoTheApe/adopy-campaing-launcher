# ACL-3090: shared helpers of the Windows installer test.
#
# Every external program the installer test starts goes through Invoke-BoundedProcess:
# it waits a fixed time, and on a timeout it prints a diagnostic snapshot, kills the
# whole process tree and throws "TIMEOUT: <Label> did not finish within <N> s". The
# diagnostics never throw and stay inside a time budget (60 s), the tree kill waits
# at most 10 s, so they cannot hide the timeout or eat the step limit. Loops and REST
# calls of the test clamp their waits with Get-BoundedTimeoutSeconds too. Dot-source this file:
#   . (Join-Path $PSScriptRoot "installer_test_common.ps1")
#
# The snapshot lists processes (id, parent, name, start time, command line), disks,
# memory, CPU, Defender state and log tails. It never prints environment variables.

function Get-InstallerTestLogDirectory {
    if ($env:ACL_INSTALLER_TEST_LOGS) { return $env:ACL_INSTALLER_TEST_LOGS }
    return (Join-Path $PSScriptRoot ".artifacts/installer-test-logs")
}

function ConvertTo-ProcessArgument([string]$Value) {
    # Start-Process joins an argument array with spaces; quote what would split.
    if ($Value -eq "") { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    $Escaped = $Value -replace '(\\*)"', '$1$1\"'
    $Escaped = $Escaped -replace '(\\+)$', '$1$1'
    return '"' + $Escaped + '"'
}

function Stop-ProcessTree {
    # Never throws: it runs while another error is already on its way. It waits at most
    # WaitSeconds for taskkill, which the step limits count (tests/test_acl_ci_workflows.py).
    param([Parameter(Mandatory = $true)][int]$ProcessId, [int]$WaitSeconds = 10)
    try {
        $Kill = Start-Process -FilePath "taskkill.exe" -ArgumentList @("/PID", "$ProcessId", "/T", "/F") `
            -NoNewWindow -PassThru
        $null = $Kill.Handle
        if (-not $Kill.WaitForExit($WaitSeconds * 1000)) {
            Write-Host "taskkill for process $ProcessId did not finish within $WaitSeconds s."
            try { $Kill.Kill() } catch { }
        }
        elseif ($Kill.ExitCode -ne 0) {
            Write-Host "taskkill for process $ProcessId returned $($Kill.ExitCode) (it may have exited already)."
        }
    }
    catch {
        Write-Host "Could not stop process tree $($ProcessId): $($_.Exception.Message)"
    }
}

# A section that hangs costs its timeout plus this much to kill it (5 s Kill wait and
# Stop-ProcessTree's 10 s), so a section only starts when all of that fits the budget.
$SectionKillSeconds = 15

function Invoke-DiagnosticSection {
    # Runs one diagnostic section in its own pwsh, so a hung WMI query or disk read
    # can be abandoned. Returns the section text or a one-line reason it is missing.
    param([string]$Script, [int]$TimeoutSeconds)
    $Out = [System.IO.Path]::GetTempFileName()
    $Err = [System.IO.Path]::GetTempFileName()
    try {
        $Prelude = '$ErrorActionPreference = "Stop"; $ProgressPreference = "SilentlyContinue"; ' +
            '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); '
        $Encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($Prelude + $Script))
        $Section = Start-Process -FilePath (Get-Process -Id $PID).Path -NoNewWindow -PassThru `
            -ArgumentList @("-NoProfile", "-NonInteractive", "-EncodedCommand", $Encoded) `
            -RedirectStandardOutput $Out -RedirectStandardError $Err
        $null = $Section.Handle
        if (-not $Section.WaitForExit($TimeoutSeconds * 1000)) {
            # An abandoned section must not live on: it may hold the step's output open.
            # At most $SectionKillSeconds: 5 s for Kill, then Stop-ProcessTree's own wait.
            $Killed = $false
            try { $Section.Kill($true); $Killed = $Section.WaitForExit(5000) } catch { }
            if (-not $Killed) { Stop-ProcessTree -ProcessId $Section.Id }
            return "(section did not finish within $TimeoutSeconds s)"
        }
        $Text = (Get-Content -Raw -Encoding utf8 $Out) + ""
        $Errors = (Get-Content -Raw -Encoding utf8 $Err) + ""
        # A cmdlet's progress record (Get-MpComputerStatus writes one) reaches the
        # redirected stderr as CLIXML; it is not an error.
        if ($Errors -match '^\s*#< CLIXML' -and $Errors -notmatch 'S="(Error|warning)"') { $Errors = "" }
        if ($Section.ExitCode -ne 0 -or $Errors.Trim()) {
            $Text = $Text.TrimEnd() + "`n(section failed with exit code $($Section.ExitCode): $($Errors.Trim()))"
        }
        return $Text.TrimEnd()
    }
    catch {
        return "(section could not run: $($_.Exception.Message))"
    }
    finally {
        Remove-Item $Out, $Err -Force -ErrorAction SilentlyContinue
    }
}

function ConvertTo-SingleQuoted([string]$Value) {
    return "'" + ($Value -replace "'", "''") + "'"
}

function Write-InstallerDiagnostics {
    param(
        [Parameter(Mandatory = $true)][string]$Reason,
        [string[]]$LogPaths = @(),
        [int]$BudgetSeconds = 60
    )
    # Never throws, and stops starting sections when the budget is used.
    try {
        $Clock = [System.Diagnostics.Stopwatch]::StartNew()
        $LogDirectory = Get-InstallerTestLogDirectory
        $Report = Join-Path $LogDirectory "diagnostics.txt"
        try { New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null } catch { }
        # Application logs of %LOCALAPPDATA%\ACL\logs go into the kept file only in the PR
        # installer workflow; a release run prints them to the masked job log only.
        $KeepMachineLogs = $env:ACL_EVIDENCE_COPY_MACHINE_LOGS -eq "1"

        $Emit = {
            param([string]$Text, [bool]$HostOnly = $false)
            Write-Host $Text
            if (-not $HostOnly) {
                try { Add-Content -Path $Report -Value $Text -Encoding utf8 } catch { }
            }
        }
        & $Emit "=== ACL DIAGNOSTICS: $Reason ==="
        & $Emit "time: $((Get-Date).ToUniversalTime().ToString('o'))"

        $ProgramRoot = Join-Path $env:LOCALAPPDATA "Programs\ACL"
        $Sections = [System.Collections.Generic.List[object]]::new()
        # Parentheses matter: "," binds tighter than "+" in an array literal.
        $Sections.Add(@("process tree", $false,
            ('Get-CimInstance Win32_Process -OperationTimeoutSec 15 | Sort-Object ParentProcessId, ProcessId | ' +
            'Format-List ProcessId, ParentProcessId, Name, CreationDate, CommandLine | Out-String -Width 4096')))
        $Sections.Add(@("ACL processes", $false,
            ('$Root = ' + (ConvertTo-SingleQuoted $ProgramRoot) + '; ' +
            '$Found = @(Get-CimInstance Win32_Process -OperationTimeoutSec 15 | Where-Object { ' +
            '$_.ExecutablePath -and $_.ExecutablePath.StartsWith($Root, [System.StringComparison]::OrdinalIgnoreCase) }); ' +
            'if ($Found.Count -eq 0) { "none under $Root" } else { $Found | ' +
            'Format-Table ProcessId, ParentProcessId, Name, ExecutablePath -AutoSize | Out-String -Width 4096 }')))
        $Sections.Add(@("disk", $false,
            ('Get-PSDrive -PSProvider FileSystem | Format-Table Name, Root, ' +
            '@{ n = "UsedGB"; e = { [math]::Round($_.Used / 1GB, 1) } }, ' +
            '@{ n = "FreeGB"; e = { [math]::Round($_.Free / 1GB, 1) } } -AutoSize | Out-String -Width 512')))
        $Sections.Add(@("memory and cpu", $false,
            ('$Os = Get-CimInstance Win32_OperatingSystem -OperationTimeoutSec 15; ' +
            '"free memory MB: {0} of {1}" -f [int]($Os.FreePhysicalMemory / 1KB), [int]($Os.TotalVisibleMemorySize / 1KB); ' +
            '"logical processors: {0}" -f [Environment]::ProcessorCount; ' +
            '$Columns = @("Id", "ProcessName", @{ n = "CPU"; e = { [math]::Round($_.CPU, 1) } }, ' +
            '@{ n = "WorkingSetMB"; e = { [int]($_.WorkingSet64 / 1MB) } }); ' +
            '"top by CPU:"; Get-Process | Sort-Object CPU -Descending | Select-Object -First 10 $Columns | ' +
            'Format-Table -AutoSize | Out-String -Width 512; ' +
            '"top by working set:"; Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 10 $Columns | ' +
            'Format-Table -AutoSize | Out-String -Width 512')))
        $Sections.Add(@("defender", $false,
            ('if (Get-Command Get-MpComputerStatus -ErrorAction SilentlyContinue) { Get-MpComputerStatus | ' +
            'Format-List RealTimeProtectionEnabled, BehaviorMonitorEnabled, OnAccessProtectionEnabled, AntivirusEnabled | ' +
            'Out-String -Width 512 } else { "Get-MpComputerStatus is not available" }')))

        $Tails = [System.Collections.Generic.List[object]]::new()
        foreach ($Path in $LogPaths) { if ($Path) { $Tails.Add(@($Path, 60, $false)) } }
        try {
            foreach ($Watchdog in @(Get-ChildItem -Path $LogDirectory -Filter "watchdog-*.log" -File -ErrorAction SilentlyContinue)) {
                $Tails.Add(@($Watchdog.FullName, 20, $false))
            }
            $MachineLogs = Join-Path $env:LOCALAPPDATA "ACL\logs"
            foreach ($Log in @(Get-ChildItem -Path $MachineLogs -Filter "*.log" -File -ErrorAction SilentlyContinue)) {
                $Tails.Add(@($Log.FullName, 60, -not $KeepMachineLogs))
            }
        }
        catch {
            & $Emit "(log list failed: $($_.Exception.Message))"
        }
        foreach ($Tail in $Tails) {
            $Sections.Add(@("log tail: $($Tail[0])", $Tail[2],
                ('$Path = ' + (ConvertTo-SingleQuoted $Tail[0]) + '; ' +
                'if (Test-Path -LiteralPath $Path -PathType Leaf) { Get-Content -LiteralPath $Path -Tail ' + $Tail[1] +
                ' | Out-String -Width 4096 } else { "(no such file)" }')))
        }

        foreach ($Section in $Sections) {
            # A hung section must still end, killed, inside the budget.
            $Left = [int][Math]::Floor($BudgetSeconds - $Clock.Elapsed.TotalSeconds) - $SectionKillSeconds
            if ($Left -lt 3) {
                & $Emit "--- skipped: diagnostics budget used ---"
                break
            }
            & $Emit "--- $($Section[0]) ---" $Section[1]
            & $Emit (Invoke-DiagnosticSection -Script $Section[2] -TimeoutSeconds ([int][Math]::Min(15, $Left))) $Section[1]
        }
        & $Emit "=== END ACL DIAGNOSTICS ($([int]$Clock.Elapsed.TotalSeconds) s) ==="
    }
    catch {
        Write-Host "Diagnostics stopped early: $($_.Exception.Message)"
    }
}

function Set-InstallerTestDeadline {
    # The time left for the current workflow step, minus room for a timeout report.
    # Invoke-BoundedProcess never waits past it, so its own TIMEOUT error and
    # diagnostics come before GitHub kills the step. 0 clears it.
    param([int]$Seconds)
    if ($Seconds -le 0) {
        Remove-Item Env:ACL_INSTALLER_TEST_DEADLINE -ErrorAction SilentlyContinue
        return
    }
    $env:ACL_INSTALLER_TEST_DEADLINE = (Get-Date).ToUniversalTime().AddSeconds($Seconds).ToString("o")
}

function Test-LocalPortListening([int]$Port) {
    # True unless 127.0.0.1:$Port refuses the connection: a connect that hangs or fails
    # some other way counts as taken, never as free. (Windows needs about 2 s to refuse.)
    $Client = [System.Net.Sockets.TcpClient]::new()
    try {
        $Connect = $Client.ConnectAsync("127.0.0.1", $Port)
        try {
            # Connected, or still trying after 5 s: either way not free.
            $null = $Connect.Wait(5000)
            return $true
        }
        catch {
            $Socket = $_.Exception.GetBaseException()
            $Refused = $Socket -is [System.Net.Sockets.SocketException] -and
                $Socket.SocketErrorCode -eq [System.Net.Sockets.SocketError]::ConnectionRefused
            return (-not $Refused)
        }
    }
    finally {
        $Client.Dispose()
    }
}

function Get-BoundedTimeoutSeconds([int]$TimeoutSeconds) {
    if (-not $env:ACL_INSTALLER_TEST_DEADLINE) { return $TimeoutSeconds }
    $Deadline = [DateTime]::Parse($env:ACL_INSTALLER_TEST_DEADLINE, [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::RoundtripKind)
    $Left = [int][Math]::Floor(($Deadline - (Get-Date).ToUniversalTime()).TotalSeconds)
    return [int][Math]::Max(1, [Math]::Min($TimeoutSeconds, $Left))
}

function Invoke-BoundedProcess {
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [Parameter(Mandatory = $true)][int]$TimeoutSeconds,
        [Parameter(Mandatory = $true)][string]$Label,
        [string]$OutputPath = "",
        [string[]]$LogPaths = @(),
        [switch]$NoNewWindow
    )
    # Before the start: a bad deadline value must fail here, not leave a process unbounded.
    $Wait = Get-BoundedTimeoutSeconds $TimeoutSeconds
    $Start = @{ FilePath = $FilePath; PassThru = $true }
    $Quoted = @($ArgumentList | ForEach-Object { ConvertTo-ProcessArgument $_ })
    if ($Quoted.Count -gt 0) { $Start.ArgumentList = $Quoted }
    if ($NoNewWindow) { $Start.NoNewWindow = $true }
    if ($OutputPath) {
        $Start.RedirectStandardOutput = $OutputPath
        $Start.RedirectStandardError = "$OutputPath.err"
    }
    try {
        $Process = Start-Process @Start
    }
    catch {
        throw "$Label could not start ($FilePath): $($_.Exception.Message)"
    }
    # Read the handle now: without it ExitCode can be empty after WaitForExit(ms).
    $null = $Process.Handle
    if (-not $Process.WaitForExit($Wait * 1000)) {
        Write-InstallerDiagnostics -Reason "$Label timeout" -LogPaths $LogPaths
        Stop-ProcessTree -ProcessId $Process.Id
        $Why = ""
        if ($Wait -lt $TimeoutSeconds) { $Why = " (the step's time budget ran out; its own limit is $TimeoutSeconds s)" }
        throw "TIMEOUT: $Label did not finish within $Wait s$Why"
    }
    if ($OutputPath) {
        foreach ($Path in @($OutputPath, "$OutputPath.err")) {
            if (Test-Path -LiteralPath $Path) {
                $Text = Get-Content -Raw -LiteralPath $Path
                if ($Text) { Write-Host $Text.TrimEnd() }
            }
        }
    }
    $Code = $Process.ExitCode
    if ($null -eq $Code) { throw "$Label finished, but its exit code could not be read." }
    return [int]$Code
}

function Start-InstallerWatchdog {
    # A separate pwsh that appends a heartbeat and the top processes by CPU to
    # watchdog-<Label>.log every IntervalSeconds, and exits by itself after MaxSeconds.
    # It writes to a file, not to the runner's pipe, so it never holds the step open.
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [int]$IntervalSeconds = 30,
        [int]$MaxSeconds = 300
    )
    try {
        $LogDirectory = Get-InstallerTestLogDirectory
        New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
        $Log = Join-Path $LogDirectory "watchdog-$Label.log"
        $Script = '$ErrorActionPreference = "Continue"; $Log = ' + (ConvertTo-SingleQuoted $Log) + '; ' +
            '$Deadline = (Get-Date).AddSeconds(' + $MaxSeconds + '); ' +
            'while ((Get-Date) -lt $Deadline) { ' +
            '$Top = Get-Process | Sort-Object CPU -Descending | Select-Object -First 5 Id, ProcessName, ' +
            '@{ n = "CPU"; e = { [math]::Round($_.CPU, 1) } }, @{ n = "WorkingSetMB"; e = { [int]($_.WorkingSet64 / 1MB) } } | ' +
            'Format-Table -AutoSize | Out-String -Width 512; ' +
            '[System.IO.File]::AppendAllText($Log, "[watchdog ' + $Label + ' $((Get-Date).ToUniversalTime().ToString(''o''))]`n$Top"); ' +
            'Start-Sleep -Seconds ' + $IntervalSeconds + ' }'
        $Encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($Script))
        $Temp = [System.IO.Path]::GetTempPath()
        $Process = Start-Process -FilePath (Get-Process -Id $PID).Path -NoNewWindow -PassThru `
            -ArgumentList @("-NoProfile", "-NonInteractive", "-EncodedCommand", $Encoded) `
            -RedirectStandardOutput (Join-Path $Temp "acl-watchdog-$Label-$PID.out") `
            -RedirectStandardError (Join-Path $Temp "acl-watchdog-$Label-$PID.err")
        $null = $Process.Handle
        return $Process
    }
    catch {
        Write-Host "Watchdog for $Label did not start: $($_.Exception.Message)"
        return $null
    }
}

function Stop-InstallerWatchdog {
    param([System.Diagnostics.Process]$Process)
    if (-not $Process) { return }
    try {
        if (-not $Process.HasExited) {
            $Process.Kill($true)
            [void]$Process.WaitForExit(5000)
        }
    }
    catch {
        Write-Host "Watchdog could not be stopped: $($_.Exception.Message)"
    }
}
